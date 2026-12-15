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
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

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


def load_plan() -> dict:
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


def preflight_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        days = 0
    if not 1 <= days <= 31:
        raise argparse.ArgumentTypeError("preflight days must be between 1 and 31")
    return days


def local_media_check(path: object, media_type: str) -> str:
    """Check metadata only; never open an asset or follow a symlink."""
    if path is None or path == "":
        return "remote_unchecked"
    if not isinstance(path, str) or "\\" in path or chr(0) in path:
        return "invalid_asset_path"
    parts = PurePosixPath(path).parts
    if len(parts) <= 3 or parts[:3] != ("site", "assets", "social") or ".." in parts:
        return "invalid_asset_path"
    image_extensions = {".jpg", ".jpeg", ".png"}
    video_extensions = {".mp4", ".mov"}
    allowed = {"IMAGE": image_extensions, "STORY": image_extensions | video_extensions}.get(
        media_type, video_extensions
    )
    if PurePosixPath(path).suffix.lower() not in allowed:
        return "invalid_asset_extension"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, flags)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            return "invalid_asset_path"
        return "local_present" if info.st_size else "empty_local_asset"
    except FileNotFoundError:
        return "missing_local_asset"
    except OSError:
        return "invalid_or_unreadable_asset_path"
    finally:
        os.close(fd)


PREFLIGHT_MAX_LEDGER_BYTES = 2 * 1024 * 1024
PREFLIGHT_MAX_LEDGER_ROWS = 4096


def read_preflight_ledger() -> bytes:
    """Read only a bounded regular project file without following symlinks."""
    parts = SCHEDULE_PATH.relative_to(ROOT).parts
    if not parts or ".." in parts:
        raise ValueError
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, dir_flags)
    try:
        for part in parts[:-1]:
            child_fd = os.open(part, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = child_fd
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], file_flags, dir_fd=fd), "rb") as ledger:
            info = os.fstat(ledger.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > PREFLIGHT_MAX_LEDGER_BYTES:
                raise ValueError
            raw = ledger.read(PREFLIGHT_MAX_LEDGER_BYTES + 1)
            if len(raw) > PREFLIGHT_MAX_LEDGER_BYTES:
                raise ValueError
            return raw
    finally:
        os.close(fd)


def read_preflight_posts() -> list:
    """Reuse the bounded ledger reader for local read-only commands."""
    plan = json.loads(read_preflight_ledger().decode("utf-8"))
    posts = plan.get("posts") if isinstance(plan, dict) else None
    if not isinstance(posts, list) or len(posts) > PREFLIGHT_MAX_LEDGER_ROWS:
        raise ValueError
    return posts


def schedule_preflight(days: int, now: dt.datetime | None = None) -> tuple[dict, int]:
    """Read the existing queue only and report usable feed dates in AEST."""
    local_now = (now or dt.datetime.now(AEST)).astimezone(AEST)
    today = local_now.date()
    dates = [today + dt.timedelta(days=offset) for offset in range(days)]
    dates_set = set(dates)
    report = {"timezone": "Australia/Brisbane", "from": dates[0].isoformat(),
              "through": dates[-1].isoformat(), "upcoming": [],
              "uncovered_dates": [], "issues": [], "manual_rows_in_window": 0}
    try:
        posts = read_preflight_posts()
    except FileNotFoundError:
        return {**report, "status": "missing_schedule"}, 2
    except (OSError, ValueError, RecursionError):
        return {**report, "status": "invalid_schedule"}, 2

    covered = set()
    for index, post in enumerate(posts, start=1):
        if not isinstance(post, dict):
            report["issues"].append({"row": index, "issue": "invalid_row"})
            continue
        manual = post.get("publication_mode", "instagram_graph_api") != "instagram_graph_api"
        status = post.get("status")
        if not manual and status not in ("scheduled", "published"):
            continue
        try:
            raw_time = post["scheduled_publish_time_utc"]
            if type(raw_time) not in (int, str):
                raise ValueError
            timestamp = int(raw_time)
            local = dt.datetime.fromtimestamp(timestamp, tz=AEST)
        except (KeyError, OSError, OverflowError, ValueError):
            if not manual:
                report["issues"].append({"row": index, "issue": "invalid_publish_time"})
            continue
        if local.date() not in dates_set:
            continue
        if manual:
            report["manual_rows_in_window"] += 1
            continue
        media_type = str(post.get("media_type") or "IMAGE").upper()
        issue = None
        if media_type not in ("IMAGE", "REELS"):
            media_type = "unsupported"
            issue = "unsupported_media_type"
        elif status == "published":
            covered.add(local.date())
            continue
        elif local < local_now:
            report["issues"].append({"row": index, "issue": "overdue_scheduled"})
            continue
        else:
            url = post.get("asset_url")
            try:
                clean = isinstance(url, str) and not any(
                    ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url
                )
                parsed = urllib.parse.urlsplit(url) if clean else None
                if (not parsed or parsed.scheme != "https" or not parsed.hostname
                        or parsed.username or parsed.password or parsed.port == 0):
                    issue = "invalid_asset_url"
            except ValueError:
                issue = "invalid_asset_url"
        check = issue or local_media_check(post.get("asset_path"), media_type)
        report["upcoming"].append({"row": index, "media_type": media_type,
                                   "scheduled_at_aest": local.isoformat(), "asset_check": check})
        if check in ("local_present", "remote_unchecked"):
            covered.add(local.date())
        else:
            report["issues"].append({"row": index, "issue": check})
    report["upcoming"].sort(key=lambda row: row["scheduled_at_aest"])
    report["uncovered_dates"] = [date.isoformat() for date in dates if date not in covered]
    needs_attention = bool(report["issues"] or report["uncovered_dates"])
    report["status"] = "attention" if needs_attention else "ok"
    return report, int(needs_attention)


def schedule_review(days: int, now: dt.datetime | None = None) -> tuple[dict, int]:
    """Show exact content for local review, without recording approval or publishing."""
    local_now = (now or dt.datetime.now(AEST)).astimezone(AEST)
    through = local_now.date() + dt.timedelta(days=days - 1)
    report = {"timezone": "Australia/Brisbane", "through": through.isoformat(),
              "upcoming": [], "issues": []}
    try:
        posts = read_preflight_posts()
    except FileNotFoundError:
        return {**report, "status": "missing_schedule"}, 2
    except (OSError, ValueError, RecursionError):
        return {**report, "status": "invalid_schedule"}, 2

    for index, post in enumerate(posts, start=1):
        if not isinstance(post, dict):
            report["issues"].append({"row": index, "issue": "invalid_row"})
            continue
        mode = post.get("publication_mode", "instagram_graph_api")
        media_type = str(post.get("media_type") or "IMAGE").upper()
        status = post.get("status")
        if mode == "business_suite_manual" and media_type == "STORY" and status == "manual_scheduled":
            field = "story_brief"
        elif mode == "instagram_graph_api" and status == "scheduled":
            field = "caption"
        else:
            continue
        try:
            raw_time = post["scheduled_publish_time_utc"]
            if type(raw_time) not in (int, str):
                raise ValueError
            local = dt.datetime.fromtimestamp(int(raw_time), tz=AEST)
        except (KeyError, OSError, OverflowError, ValueError):
            report["issues"].append({"row": index, "issue": "invalid_publish_time"})
            continue
        if local < local_now or local.date() > through:
            continue

        if media_type not in ("IMAGE", "REELS") and field == "caption":
            report["issues"].append({"row": index, "issue": "unsupported_media_type"})
            continue
        row = {"row": index, "media_type": media_type, "publication_mode": mode,
               "scheduled_at_aest": local.isoformat()}
        content = post.get(field)
        if isinstance(content, str) and content.strip():
            row[field] = content
        else:
            report["issues"].append({"row": index, "issue": "missing_" + field})

        asset = post.get("asset_path")
        if isinstance(asset, str) and any(ord(ch) < 32 or ord(ch) == 127 for ch in asset):
            check = "invalid_asset_path"
        else:
            try:
                check = local_media_check(asset, media_type)
            except OSError:
                check = "invalid_or_unreadable_asset_path"
        row["asset_check"] = check
        if check not in ("local_present", "remote_unchecked"):
            report["issues"].append({"row": index, "issue": check})
        if check in ("local_present", "empty_local_asset", "missing_local_asset"):
            row["asset_path"] = asset
        report["upcoming"].append(row)

    report["upcoming"].sort(key=lambda row: row["scheduled_at_aest"])
    report["status"] = "attention" if report["issues"] else "ok"
    return report, int(bool(report["issues"]))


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
    plan = load_plan()
    ig_user_id = str(plan.get("ig_user_id") or discover_ig_user_id())
    token = publish_token()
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
    p = sub.add_parser("status")
    p.add_argument("--preflight-days", type=preflight_days, metavar="N",
                   help="read-only AEST feed/Reel coverage and local media metadata check (1–31 days)")
    p = sub.add_parser("review", help="privately view upcoming captions and manual Story briefs; no changes")
    p.add_argument("--days", type=preflight_days, default=7, metavar="N",
                   help="Brisbane calendar days starting today (1–31)")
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
        if args.preflight_days is not None:
            report, status = schedule_preflight(args.preflight_days)
            print(json.dumps(report, indent=2))
            return status
        print(json.dumps(summarize(load_plan()), indent=2))
        return 0
    if args.cmd == "review":
        report, status = schedule_review(args.days)
        print(json.dumps(report, indent=2))
        return status
    if args.cmd == "publish-due":
        return publish_due(args.confirm, args.wait_seconds, args.container_timeout, args.verbose)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
