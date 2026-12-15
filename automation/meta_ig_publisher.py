#!/usr/bin/env python3
"""Approval-triggered Instagram publisher for Fitsek.

Instagram Graph API cannot create durable future scheduled drafts in Meta Business
Suite. This script stores an approved local schedule and publishes due posts at
their approved times via media container + media_publish.

Secrets are read from ~/.hermes/.env and never printed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import social_copy

ROOT = Path(__file__).resolve().parents[1]
AUTOMATION_DIR = ROOT / "automation"
ENV_PATH = Path.home() / ".hermes" / ".env"
SCHEDULE_PATH = ROOT / "var" / "meta_ig_schedule.json"
STATE_PATH = ROOT / "var" / "meta_state.json"
DEFAULT_GRAPH_VERSION = "v25.0"
AEST = dt.timezone(dt.timedelta(hours=10), name="AEST")


def load_env() -> None:
    if ENV_PATH.exists():
        for raw in ENV_PATH.read_text(errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def graph_version() -> str:
    raw = env("META_GRAPH_VERSION") or DEFAULT_GRAPH_VERSION
    raw = raw.strip().lstrip("/")
    return raw if raw.startswith("v") else f"v{raw}"


def graph_url(path: str) -> str:
    return f"https://graph.facebook.com/{graph_version()}/{path.lstrip('/')}"


def urlencode(values: dict[str, object]) -> str:
    clean = {k: str(v) for k, v in values.items() if v is not None}
    return urllib.parse.urlencode(clean)


def graph(method: str, path: str, token: str, params: dict | None = None, data: dict | None = None) -> dict:
    params = dict(params or {})
    data = dict(data or {})
    if method == "GET":
        params["access_token"] = token
        req = urllib.request.Request(f"{graph_url(path)}?{urlencode(params)}")
    else:
        data["access_token"] = token
        req = urllib.request.Request(graph_url(path), data=urlencode(data).encode(), method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"Meta API error {exc.code}: {body}") from exc


def load_outbox_posts(days: int, posts_per_day: int = 3) -> list[dict]:
    sys.path.insert(0, str(AUTOMATION_DIR))
    import meta_autopilot  # type: ignore

    meta_autopilot.load_env()
    # In this script, days means calendar days. Build one unique post per slot.
    return meta_autopilot.build_outbox(days * posts_per_day, posts_per_day=posts_per_day)


def discover_ig_user_id() -> str:
    if env("META_FITSEK_IG_USER_ID"):
        return env("META_FITSEK_IG_USER_ID")
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text())
        ig = state.get("ig_user") or (state.get("selected_page") or {}).get("instagram_business_account") or {}
        if ig.get("id"):
            return str(ig["id"])
    raise SystemExit("No META_FITSEK_IG_USER_ID found. Run: python3 automation/meta_autopilot.py refresh --write-env && python3 automation/meta_autopilot.py check")


def publish_token() -> str:
    # The connected Page token is the normal token for Instagram Graph publishing.
    token = env("META_FITSEK_PAGE_ACCESS_TOKEN") or env("META_FITSEK_LONG_USER_ACCESS_TOKEN")
    if not token:
        raise SystemExit("No Meta publish token found in ~/.hermes/.env")
    return token


def iso_utc(ts: int | float) -> str:
    return dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).isoformat()


def iso_aest(ts: int | float) -> str:
    return dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).astimezone(AEST).isoformat()


def instagram_asset_url(item: dict) -> str:
    """Return an IG-safe public asset URL.

    Instagram content publishing is stricter than Facebook about image media;
    prefer committed JPG siblings for generated PNG social images when present.
    """
    asset_url = str(item["asset_url"])
    asset_path = str(item.get("asset_path") or "")
    local_path = ROOT / asset_path if asset_path else None
    if asset_url.lower().endswith(".png") and local_path and local_path.suffix.lower() == ".png":
        jpg_path = local_path.with_suffix(".jpg")
        if jpg_path.exists():
            return asset_url[:-4] + ".jpg"
    return asset_url


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def make_plan(days: int, overwrite: bool = False, posts_per_day: int = 3) -> dict:
    load_env()
    ig_user_id = discover_ig_user_id()
    if SCHEDULE_PATH.exists() and not overwrite:
        return json.loads(SCHEDULE_PATH.read_text())
    posts = load_outbox_posts(days, posts_per_day=posts_per_day)
    plan = {
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": "ig_graph_scheduled_cron_publish",
        "graph_version": graph_version(),
        "ig_user_id": ig_user_id,
        "schedule_path": str(SCHEDULE_PATH),
        "calendar_days": days,
        "posts_per_day": posts_per_day,
        "copy_polished": True,
        "note": "Instagram Graph API has no durable future scheduled drafts; approved posts are published by Hermes cron at scheduled times.",
        "posts": [],
    }
    for item in posts:
        ts = int(item["suggested_scheduled_publish_time_utc"])
        day = int(item["day"])
        # Caption URLs are not reliably clickable on Instagram. Keep every post
        # aligned to the real first-party bio route and do not promise a comment
        # reply: current Meta permissions do not grant safe comment publishing.
        caption = str(item["instagram_caption"])
        if "fitsek.com/go" not in caption.lower():
            caption = f"{caption}\n\nLink in bio: fitsek.com/go"
        plan["posts"].append(
            {
                "day": day,
                "title": item.get("title"),
                "format": "feed_image",
                "media_type": "IMAGE",
                "publication_mode": "instagram_graph_api",
                "asset_url": instagram_asset_url(item),
                "source_asset_url": item["asset_url"],
                "asset_path": item.get("asset_path"),
                "caption": caption,
                "link_in_bio": social_copy.INSTAGRAM_BIO_URL,
                "scheduled_publish_time_utc": ts,
                "scheduled_publish_time_iso_utc": iso_utc(ts),
                "scheduled_publish_time_aest": iso_aest(ts),
                "status": "scheduled",
            }
        )
    write_json(SCHEDULE_PATH, plan)
    return plan


def make_mixed_plan(days: int, start_date: str | None = None, asset_base_url: str | None = None, overwrite: bool = False) -> dict:
    """Write the deliberate image/Reel/Story plan consumed by the publishing cron."""
    load_env()
    if SCHEDULE_PATH.exists() and not overwrite:
        return json.loads(SCHEDULE_PATH.read_text())
    import mixed_social_plan

    start = dt.date.fromisoformat(start_date) if start_date else dt.datetime.now(AEST).date() + dt.timedelta(days=1)
    plan = mixed_social_plan.build_plan(days, start, asset_base_url or mixed_social_plan.DEFAULT_ASSET_BASE)
    plan.update(
        {
            "ig_user_id": discover_ig_user_id(),
            "graph_version": graph_version(),
            "schedule_path": str(SCHEDULE_PATH),
            "copy_polished": True,
            "note": "IG image/Reel rows publish at their scheduled time. Story rows are Business Suite work because the Instagram Content Publishing API does not support Stories.",
        }
    )
    write_json(SCHEDULE_PATH, plan)
    return plan


def scheduled_date(post: dict) -> dt.date | None:
    raw = str(post.get("scheduled_publish_time_aest") or "")
    try:
        return dt.datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def replenish_mixed_plan(days: int = 14, minimum_future_days: int = 7) -> tuple[dict, bool]:
    """Extend the live mixed-format ledger before its feed horizon expires.

    Existing rows are preserved so published media IDs and manually scheduled
    Story work stay auditable. Only future capacity is appended.
    """
    load_env()
    today = dt.datetime.now(AEST).date()
    if not SCHEDULE_PATH.exists():
        return make_mixed_plan(days=days, start_date=today.isoformat(), overwrite=True), True
    plan = json.loads(SCHEDULE_PATH.read_text())
    if plan.get("mode") != "mixed_format_funnel_v1":
        raise RuntimeError("Refusing to replace a non-mixed live schedule; use plan-mixed --overwrite explicitly.")
    pending_feed_dates = [
        date
        for post in plan.get("posts", [])
        if post.get("status") == "scheduled"
        and post.get("publication_mode", "instagram_graph_api") == "instagram_graph_api"
        and (date := scheduled_date(post)) is not None
        and date >= today
    ]
    latest_feed_date = max(pending_feed_dates, default=today - dt.timedelta(days=1))
    future_days = max(0, (latest_feed_date - today).days + 1)
    if future_days > minimum_future_days:
        return plan, False
    import mixed_social_plan
    existing_dates = [date for post in plan.get("posts", []) if (date := scheduled_date(post)) is not None]
    start = max(existing_dates, default=today - dt.timedelta(days=1)) + dt.timedelta(days=1)
    extension = mixed_social_plan.build_plan(days, start)
    plan["posts"].extend(extension["posts"])
    plan["calendar_days"] = len(plan["posts"])
    plan["replenished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    plan["replenishment"] = {"days_added": days, "minimum_future_days": minimum_future_days, "future_feed_days_before": future_days, "extension_start_aest": start.isoformat()}
    save_plan(plan)
    return plan, True


def load_plan(*, existing_only: bool = False) -> dict:
    if existing_only:
        return json.loads(SCHEDULE_PATH.read_text())
    load_env()
    if not SCHEDULE_PATH.exists():
        return make_plan(days=7, overwrite=False)
    return json.loads(SCHEDULE_PATH.read_text())


def save_plan(plan: dict) -> None:
    plan["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    write_json(SCHEDULE_PATH, plan)


def summarize(plan: dict) -> dict:
    posts = plan.get("posts", [])
    counts: dict[str, int] = {}
    formats: dict[str, int] = {}
    modes: dict[str, int] = {}
    for post in posts:
        status = str(post.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
        format_name = str(post.get("format", post.get("media_type", "unknown")).lower())
        formats[format_name] = formats.get(format_name, 0) + 1
        mode = str(post.get("publication_mode", "instagram_graph_api"))
        modes[mode] = modes.get(mode, 0) + 1
    return {
        "mode": plan.get("mode"),
        "ig_user_id": plan.get("ig_user_id"),
        "schedule_path": str(SCHEDULE_PATH),
        "count": len(posts),
        "counts": counts,
        "formats": formats,
        "publication_modes": modes,
        "posts": [
            {
                "day": p.get("day"),
                "title": p.get("title"),
                "format": p.get("format", p.get("media_type", "IMAGE").lower()),
                "publication_mode": p.get("publication_mode", "instagram_graph_api"),
                "scheduled_publish_time_aest": p.get("scheduled_publish_time_aest"),
                "status": p.get("status"),
                "published_media_id": p.get("published_media_id"),
            }
            for p in posts
        ],
    }


def wait_for_container(container_id: str, token: str, timeout_seconds: int = 120) -> dict:
    deadline = time.time() + timeout_seconds
    last = {}
    while True:
        last = graph("GET", container_id, token, params={"fields": "id,status_code,status"})
        status_code = last.get("status_code")
        if status_code in {"FINISHED", "ERROR", "EXPIRED"}:
            return last
        if time.time() >= deadline:
            return last
        time.sleep(5)


def publish_post(post: dict, ig_user_id: str, token: str, container_timeout: int) -> dict:
    media_type = str(post.get("media_type") or "IMAGE").upper()
    if media_type == "REELS":
        payload = {
            "media_type": "REELS",
            "video_url": post["asset_url"],
            "caption": post["caption"],
            "share_to_feed": "true",
        }
    elif media_type == "IMAGE":
        payload = {"image_url": post["asset_url"], "caption": post["caption"]}
    else:
        raise ValueError(f"Unsupported Instagram media_type for day {post.get('day')}: {media_type}")
    container = graph(
        "POST",
        f"{ig_user_id}/media",
        token,
        data=payload,
    )
    container_id = container.get("id")
    if not container_id:
        raise RuntimeError(f"Meta did not return an Instagram media container id for day {post.get('day')}: {container}")
    post["container_id"] = container_id
    post["container_created_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    status = wait_for_container(container_id, token, timeout_seconds=container_timeout)
    post["container_status"] = status
    if status.get("status_code") not in {None, "FINISHED"}:
        raise RuntimeError(f"Instagram media container {container_id} not ready for day {post.get('day')}: {status}")
    published = graph("POST", f"{ig_user_id}/media_publish", token, data={"creation_id": container_id})
    media_id = published.get("id")
    if not media_id:
        raise RuntimeError(f"Meta did not return a published Instagram media id for day {post.get('day')}: {published}")
    post["published_media_id"] = media_id
    post["published_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    post["status"] = "published"
    return {
        "day": post.get("day"),
        "title": post.get("title"),
        "format": post.get("format", media_type.lower()),
        "container_id": container_id,
        "published_media_id": media_id,
    }


def publish_due(confirm: bool, wait_seconds: int, container_timeout: int, verbose: bool = False) -> int:
    try:
        plan = load_plan(existing_only=True)
    except FileNotFoundError:
        if not confirm:
            print("No Instagram schedule found. Create a plan explicitly before previewing due posts.", file=sys.stderr)
            return 2
        # Preserve the confirmed command's existing plan bootstrap.
        plan = load_plan()
    now = int(time.time())
    # Stories deliberately never enter the Graph API queue: Meta's documented
    # Content Publishing API does not support them. They remain visible to the
    # verifier as manual Business Suite work instead of becoming false failures.
    pending = [
        p for p in plan.get("posts", [])
        if p.get("status") == "scheduled" and p.get("publication_mode", "instagram_graph_api") == "instagram_graph_api"
    ]
    due = [p for p in pending if int(p["scheduled_publish_time_utc"]) <= now]
    if not due and wait_seconds > 0:
        future = sorted(pending, key=lambda p: int(p["scheduled_publish_time_utc"]))
        if future:
            seconds_until = int(future[0]["scheduled_publish_time_utc"]) - now
            if 0 < seconds_until <= wait_seconds:
                time.sleep(seconds_until)
                now = int(time.time())
                due = [p for p in pending if int(p["scheduled_publish_time_utc"]) <= now]
    if not due:
        if verbose:
            print(json.dumps({"published": [], "note": "No due Instagram posts."}, indent=2))
        return 0
    if not confirm:
        print(json.dumps({"dry_run_due": [{"day": p.get("day"), "title": p.get("title")} for p in due]}, indent=2))
        return 0
    load_env()
    ig_user_id = str(plan.get("ig_user_id") or discover_ig_user_id())
    token = publish_token()
    published = []
    errors = []
    for post in due:
        try:
            published.append(publish_post(post, ig_user_id, token, container_timeout=container_timeout))
            save_plan(plan)
        except Exception as exc:  # Save exact non-secret failure for resume.
            post["status"] = "error"
            post["last_error"] = str(exc)
            post["last_error_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            errors.append({"day": post.get("day"), "title": post.get("title"), "error": str(exc)})
            save_plan(plan)
            break
    result = {"published": published, "errors": errors, "schedule_path": str(SCHEDULE_PATH)}
    print(json.dumps(result, indent=2))
    return 1 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--days", type=int, default=7, help="Calendar days to schedule")
    p.add_argument("--posts-per-day", type=int, default=3)
    p.add_argument("--overwrite", action="store_true")
    p = sub.add_parser("plan-mixed", help="write one daily feed/Reel plus a Story companion")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--start-date", help="YYYY-MM-DD in AEST; defaults to tomorrow")
    p.add_argument("--asset-base-url", help="public base URL for Meta-fetchable media")
    p.add_argument("--overwrite", action="store_true")
    p = sub.add_parser("replenish-mixed", help="extend a mixed ledger when its future feed horizon is low")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--minimum-future-days", type=int, default=7)
    sub.add_parser("status")
    p = sub.add_parser("publish-due")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--wait-seconds", type=int, default=0)
    p.add_argument("--container-timeout", type=int, default=120)
    p.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.cmd == "plan":
        print(json.dumps(summarize(make_plan(args.days, overwrite=args.overwrite, posts_per_day=args.posts_per_day)), indent=2))
        return 0
    if args.cmd == "plan-mixed":
        print(json.dumps(summarize(make_mixed_plan(args.days, args.start_date, args.asset_base_url, args.overwrite)), indent=2))
        return 0
    if args.cmd == "replenish-mixed":
        plan, changed = replenish_mixed_plan(args.days, args.minimum_future_days)
        result = summarize(plan)
        result["replenished"] = changed
        print(json.dumps(result, indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(summarize(load_plan()), indent=2))
        return 0
    if args.cmd == "publish-due":
        return publish_due(args.confirm, args.wait_seconds, args.container_timeout, args.verbose)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
