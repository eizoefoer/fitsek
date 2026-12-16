#!/usr/bin/env python3
"""Durable Fitsek email outbox, signed Stripe intake and SMTP worker."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = Path(__file__).with_name("email_templates")
PRODUCT_DIR = ROOT / "products" / "paid-recomp-system"
PRODUCT_FILES = (
    "12-week-recomp-system.md",
    "tracker-template.xlsx",
    "tracker-template.csv",
    "meal-template-pack.md",
    "notion-template-link.txt",
    "README-delivery.md",
)
SEQUENCE = ((0, "reset"), (1, "day-1"), (3, "day-3"), (7, "day-7"), (14, "day-14"))
STRIPE_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
DAY = 86400
MAX_ATTEMPTS = 8


def enabled():
    return os.environ.get("FITSEK_EMAIL_ENABLED") == "1"


def valid_email(value):
    return isinstance(value, str) and len(value) <= 254 and EMAIL_RE.fullmatch(value) is not None


def connect(data_dir):
    path = data_dir / "email-outbox.sqlite"
    # Keep recipients and unsubscribe tokens readable only by the service user.
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS subscribers (
            email TEXT PRIMARY KEY,
            token TEXT NOT NULL UNIQUE,
            unsubscribed INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS outbox (
            id TEXT PRIMARY KEY,
            recipient TEXT NOT NULL,
            template TEXT NOT NULL,
            due INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS outbox_due ON outbox (done, due);
    """)
    return db


def queue_signup(data_dir, email):
    now = int(time.time())
    with closing(connect(data_dir)) as db, db:
        added = db.execute(
            "INSERT OR IGNORE INTO subscribers (email, token) VALUES (?, ?)",
            (email, secrets.token_urlsafe(32)),
        )
        if added.rowcount:
            db.executemany(
                "INSERT INTO outbox (id, recipient, template, due) VALUES (?, ?, ?, ?)",
                ((f"{email}:{template}", email, template, now + days * DAY)
                 for days, template in SEQUENCE),
            )


def unsubscribe(data_dir, token):
    with closing(connect(data_dir)) as db, db:
        return db.execute(
            "UPDATE subscribers SET unsubscribed = 1 WHERE token = ?", (token,)
        ).rowcount > 0


def stripe_signature_valid(raw, header, secret):
    parts = [piece.strip().partition("=") for piece in header.split(",")]
    timestamps = [value for key, _, value in parts if key == "t"]
    try:
        timestamp, = timestamps
        if not timestamp.isascii() or not timestamp.isdecimal() or abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    signed = timestamp.encode("ascii") + b"." + raw
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(key == "v1" and value.isascii() and hmac.compare_digest(value, expected)
               for key, _, value in parts)


def accept_stripe(data_dir, raw, signature):
    secret = os.environ.get("FITSEK_STRIPE_WEBHOOK_SECRET")
    link_id = os.environ.get("FITSEK_STRIPE_PAYMENT_LINK_ID")
    if not enabled() or not secret or not link_id:
        return 503
    if not stripe_signature_valid(raw, signature, secret):
        return 400
    try:
        event = json.loads(raw)
        if event["type"] not in STRIPE_EVENTS:
            return 204
        session = event["data"]["object"]
        live = os.environ.get("FITSEK_STRIPE_LIVE") == "1"
        if (event["livemode"] is not live or session["payment_link"] != link_id
                or session["mode"] != "payment" or session["payment_status"] != "paid"):
            return 204
        if session["currency"] != "aud" or session["amount_total"] != 4900:
            return 422
        email = session["customer_details"]["email"]
        session_id = session["id"]
        if not valid_email(email) or not re.fullmatch(r"cs_[A-Za-z0-9_]+", session_id):
            return 422
    except (TypeError, KeyError, ValueError):
        return 400
    with closing(connect(data_dir)) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO outbox (id, recipient, template, due) VALUES (?, ?, ?, ?)",
            (session_id, email, "product", int(time.time())),
        )
    return 204


def bundle():
    archive = io.BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as z:
        for filename in PRODUCT_FILES:
            z.write(PRODUCT_DIR / filename, filename)
    return archive.getvalue()


def message(job, sender):
    template = job["template"]
    subject, body = (TEMPLATES / f"{template}.txt").read_text(encoding="utf-8").split("\n", 1)
    mail = EmailMessage()
    mail["Subject"] = subject
    mail["From"] = sender
    mail["To"] = job["recipient"]
    mail["Reply-To"] = "hello@fitsek.com"
    digest = hashlib.sha256(job["id"].encode()).hexdigest()
    mail["Message-ID"] = f"<{digest}@fitsek.com>"
    if template not in {"reset", "product"}:
        unsubscribe_url = "https://leads.fitsek.com/unsubscribe/" + job["token"]
        body = body.rstrip() + f"\n\nUnsubscribe from Fitsek updates: {unsubscribe_url}\n"
        mail["List-Unsubscribe"] = f"<{unsubscribe_url}>"
    mail.set_content(body.strip() + "\n")
    if template == "product":
        mail.add_attachment(bundle(), maintype="application", subtype="zip",
                            filename="fitsek-12-week-recomp-system.zip")
    return mail


def smtp_send(mail):
    host = os.environ["FITSEK_SMTP_HOST"]
    port = int(os.environ.get("FITSEK_SMTP_PORT", "587"))
    user = os.environ["FITSEK_SMTP_USER"]
    password = os.environ["FITSEK_SMTP_PASSWORD"]
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as smtp:
            smtp.login(user, password)
            smtp.send_message(mail)
    else:
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            smtp.starttls(context=context)
            smtp.login(user, password)
            smtp.send_message(mail)


def drain(data_dir, send=smtp_send, now=None, sender="Fitsek <hello@fitsek.com>"):
    now = int(time.time()) if now is None else now
    # One sender at a time across timers and manual runs on this VM.
    fd = os.open(data_dir / "email-worker.lock", os.O_CREAT | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        with closing(connect(data_dir)) as db:
            jobs = db.execute(
                """SELECT job.id FROM outbox job
                   WHERE job.done = 0 AND job.due <= ? AND job.attempts < ?
                     AND (job.template IN ('reset', 'product') OR EXISTS (
                         SELECT 1 FROM outbox reset
                         WHERE reset.id = job.recipient || ':reset' AND reset.done = 1
                     ))
                   ORDER BY CASE WHEN job.template IN ('reset', 'product') THEN 0 ELSE 1 END, job.due
                   LIMIT 25""", (now, MAX_ATTEMPTS),
            ).fetchall()
            failures = 0
            for item in jobs:
                job = db.execute(
                    """SELECT o.*, s.token, s.unsubscribed FROM outbox o
                       LEFT JOIN subscribers s ON s.email = o.recipient WHERE o.id = ?""",
                    (item["id"],),
                ).fetchone()
                if job["template"] in {"reset", "product"} or job["unsubscribed"] == 0:
                    try:
                        send(message(job, sender))
                    except (OSError, ValueError, smtplib.SMTPException) as exc:
                        failures += 1
                        delay = min(60 * 2 ** job["attempts"], 3600)
                        with db:
                            db.execute("UPDATE outbox SET attempts = attempts + 1, due = ? WHERE id = ?",
                                       (now + delay, job["id"]))
                        print(f"Fitsek {job['template']} send failed ({type(exc).__name__}), "
                              f"attempt {job['attempts'] + 1}/{MAX_ATTEMPTS}", flush=True)
                        continue
                with db:
                    db.execute("UPDATE outbox SET done = 1 WHERE id = ?", (job["id"],))
    return failures


def main():
    if not enabled():
        return 0
    required = ("FITSEK_SMTP_HOST", "FITSEK_SMTP_USER", "FITSEK_SMTP_PASSWORD")
    if not all(os.environ.get(key) for key in required):
        print("Fitsek SMTP configuration is incomplete", flush=True)
        return 1
    data_dir = Path(os.environ.get("FITSEK_DATA_DIR", "/var/lib/fitsek"))
    sender = os.environ.get("FITSEK_EMAIL_FROM", "Fitsek <hello@fitsek.com>")
    return int(drain(data_dir, sender=sender) > 0)


if __name__ == "__main__":
    raise SystemExit(main())
