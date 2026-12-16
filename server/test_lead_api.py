#!/usr/bin/env python3
"""Regression coverage for Fitsek first-party event capture."""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import smtplib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
# Avoid importing the production service with its privileged /var/lib default in
# an unprivileged CI runner. The test swaps DATA_DIR to its own temp directory
# before issuing requests.
os.environ.setdefault("FITSEK_DATA_DIR", str(ROOT / "var" / "test-lead-api-import"))
sys.path.insert(0, str(ROOT / "server"))
import lead_api
import email_automation


class EventCaptureTests(unittest.TestCase):
    def test_event_endpoint_persists_section_and_scroll_depth(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            previous_data_dir = lead_api.DATA_DIR
            lead_api.DATA_DIR = Path(temp_dir)
            server = lead_api.ThreadingHTTPServer(("127.0.0.1", 0), lead_api.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                payload = json.dumps(
                    {
                        "type": "section_view",
                        "path": "/",
                        "section": "faq",
                        "depth": 75,
                        "utm": {"utm_source": "instagram"},
                    }
                ).encode("utf-8")
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/event",
                    data=payload,
                    headers={"Content-Type": "application/json", "Origin": "https://fitsek.com"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    self.assertEqual(202, response.status)

                record = json.loads((Path(temp_dir) / "events.jsonl").read_text(encoding="utf-8"))
                self.assertEqual(
                    {"section": "faq", "depth": 75},
                    {"section": record.get("section"), "depth": record.get("depth")},
                )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
                lead_api.DATA_DIR = previous_data_dir


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="fitsek-delivery-test-"))
        self.data_dir = Path(directory)
        self.enterContext(patch.object(lead_api, "DATA_DIR", self.data_dir))
        self.enterContext(patch.dict(os.environ, {
            "FITSEK_EMAIL_ENABLED": "1",
            "FITSEK_STRIPE_WEBHOOK_SECRET": "mock-signing-secret",
            "FITSEK_STRIPE_PAYMENT_LINK_ID": "plink_fixture",
            "FITSEK_STRIPE_LIVE": "0",
        }))
        server = lead_api.ThreadingHTTPServer(("127.0.0.1", 0), lead_api.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def request(self, path, payload=None, headers=None):
        request = urllib.request.Request(self.url + path, data=payload, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as error:
            with error:
                return error.code

    def test_signup_schedule_retry_and_unsubscribe(self):
        signup = json.dumps({"email": "reader@example.com", "consent": True}).encode()
        headers = {"Origin": "https://fitsek.com"}
        self.assertEqual(403, self.request("/signup", signup))
        self.assertEqual(201, self.request("/signup", signup, headers))
        self.assertEqual(201, self.request("/signup", signup, headers))
        with closing(email_automation.connect(self.data_dir)) as db:
            jobs = db.execute("SELECT template, due FROM outbox ORDER BY due").fetchall()
            token = db.execute("SELECT token FROM subscribers").fetchone()["token"]
        baseline = jobs[0]["due"]
        self.assertEqual(list(email_automation.SEQUENCE), [
            ((job["due"] - baseline) // email_automation.DAY, job["template"]) for job in jobs
        ])

        def relay_unavailable(_):
            raise smtplib.SMTPDataError(451, b"temporary test failure")

        received = []
        self.assertEqual(1, email_automation.drain(self.data_dir, relay_unavailable, now=baseline))
        email_automation.drain(self.data_dir, received.append, now=baseline + 59)
        self.assertEqual([], received)
        email_automation.drain(self.data_dir, received.append, now=baseline + 60)
        self.assertIn("7-day-desk-worker-recomp-reset.pdf", received[0].get_content())
        self.assertEqual(200, self.request("/unsubscribe/" + token))
        email_automation.drain(self.data_dir, received.append, now=baseline + email_automation.DAY)
        self.assertEqual(2, len(received))
        self.assertIn("/unsubscribe/" + token, received[1].get_content())
        self.assertEqual(200, self.request("/unsubscribe/" + token, b""))
        email_automation.drain(self.data_dir, received.append, now=baseline + 14 * email_automation.DAY)
        self.assertEqual(2, len(received))

    def test_signed_paid_order_delivers_one_bundle(self):
        base_session = {
            "id": "cs_test_fixture", "payment_link": "plink_fixture", "mode": "payment",
            "payment_status": "paid", "currency": "aud", "amount_total": 4900,
            "customer_details": {"email": "buyer@example.com"},
        }

        def event(kind="checkout.session.completed", live=False, signed=True, age=0, **overrides):
            body = json.dumps({
                "type": kind, "livemode": live, "data": {"object": {**base_session, **overrides}},
            }).encode()
            stamp = int(time.time()) - age
            digest = hmac.new(b"mock-signing-secret", str(stamp).encode() + b"." + body, hashlib.sha256)
            header = f"t={stamp},v1={digest.hexdigest()}" if signed else ""
            return self.request("/stripe/webhook", body, {"Stripe-Signature": header})

        self.assertEqual(400, event(signed=False))
        self.assertEqual(400, event(age=301))
        self.assertEqual(204, event(payment_status="unpaid"))
        self.assertEqual(204, event(payment_link="plink_other"))
        self.assertEqual(204, event(live=True))
        self.assertEqual(422, event(amount_total=100))
        self.assertEqual(422, event(currency="usd"))
        received = []
        email_automation.drain(self.data_dir, received.append)
        self.assertEqual([], received)

        self.assertEqual(204, event(kind="checkout.session.async_payment_succeeded"))
        self.assertEqual(204, event())
        products = self.data_dir / "private-product-files"
        products.mkdir()
        for filename in email_automation.PRODUCT_FILES:
            (products / filename).write_text("Fixture for " + filename, encoding="utf-8")
        with patch.object(email_automation, "PRODUCT_DIR", products):
            email_automation.drain(self.data_dir, received.append)
            email_automation.drain(self.data_dir, received.append)
        self.assertEqual(1, len(received))
        self.assertEqual("buyer@example.com", received[0]["To"])
        attachment, = received[0].iter_attachments()
        with ZipFile(io.BytesIO(attachment.get_payload(decode=True))) as product:
            self.assertEqual(set(email_automation.PRODUCT_FILES), set(product.namelist()))


if __name__ == "__main__":
    unittest.main()
