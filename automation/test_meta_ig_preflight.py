"""Offline tests for the opt-in Instagram queue report."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meta_ig_publisher as publisher


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets = self.root / "site/assets/social"
        self.assets.mkdir(parents=True)
        (self.assets / "photo.jpg").write_bytes(b"synthetic metadata fixture")
        (self.assets / "empty.mp4").touch()
        (self.assets / "linked.jpg").symlink_to(self.assets / "photo.jpg")
        (self.assets / "linked-dir").symlink_to(self.assets, target_is_directory=True)
        self.ledger = self.root / "var" / "schedule.json"
        self.ledger.parent.mkdir()

    def post(self, utc, **fields):
        return {"scheduled_publish_time_utc": int(dt.datetime.fromisoformat(utc).timestamp()),
                "asset_url": "https://example.test/photo.jpg", "asset_path": "site/assets/social/photo.jpg",
                "media_type": "IMAGE", "status": "scheduled", **fields}

    def report(self, rows, days=3):
        before = json.dumps({"posts": rows}).encode()
        self.ledger.write_bytes(before)
        with patch.multiple(publisher, ROOT=self.root, SCHEDULE_PATH=self.ledger), patch("socket.socket", side_effect=AssertionError("network forbidden")):
            output = publisher.schedule_preflight(days, dt.datetime.fromisoformat("2026-12-14T14:05:00+00:00"))
        self.assertEqual(self.ledger.read_bytes(), before)
        return output

    def test_review_matches_publisher_types_and_keeps_content_local(self):
        now = dt.datetime.fromisoformat("2026-12-14T14:05:00+00:00")
        rows = [
            self.post("2026-12-14T23:00:00+00:00", caption="Exact 🚀\nTwo lines",
                      asset_url="https://example.test/?secret=do-not-display"),
            self.post("2026-12-15T00:00:00+00:00", media_type="reels", caption="A Reel",
                      asset_path="site/assets/social/missing.mp4"),
            self.post("2026-12-15T08:00:00+00:00", media_type="STORY", status="manual_scheduled",
                      publication_mode="business_suite_manual", story_brief="An image Story"),
            self.post("2026-12-15T00:00:00+00:00", status="published", caption="Already published"),
            self.post("2026-12-14T14:00:00+00:00", caption="In the past"),
        ]
        del rows[0]["media_type"]
        before = json.dumps({"posts": rows}).encode()
        self.ledger.write_bytes(before)
        with (patch.multiple(publisher, ROOT=self.root, SCHEDULE_PATH=self.ledger),
              patch.object(publisher, "load_env", side_effect=AssertionError("credential access")),
              patch("socket.socket", side_effect=AssertionError("network forbidden"))):
            out, status = publisher.schedule_review(1, now)
        self.assertEqual((status, out["status"]), (1, "attention"))
        image, reel, story = out["upcoming"]
        self.assertEqual([x["media_type"] for x in (image, reel, story)], ["IMAGE", "REELS", "STORY"])
        self.assertEqual(image["caption"], rows[0]["caption"])
        self.assertEqual(story["story_brief"], rows[2]["story_brief"])
        self.assertEqual(story["asset_check"], "local_present")
        self.assertIn({"row": 2, "issue": "missing_local_asset"}, out["issues"])
        self.assertNotIn("do-not-display", json.dumps(out))
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_brisbane_rollover_interior_gap_and_manual_story(self):
        report, code = self.report([
            self.post("2026-12-14T13:00:00+00:00"),
            self.post("2026-12-14T14:30:00+00:00"),
            self.post("2026-12-15T16:00:00+00:00", publication_mode="business_suite_manual", media_type="STORY"),
            self.post("2026-12-16T15:00:00+00:00", media_type="REELS", asset_path=None),
        ])
        self.assertEqual(code, 1)
        self.assertEqual((report["from"], report["through"]), ("2026-12-15", "2026-12-17"))
        self.assertEqual(report["uncovered_dates"], ["2026-12-16"])
        self.assertEqual(report["manual_rows_in_window"], 1)
        self.assertEqual([x["asset_check"] for x in report["upcoming"]], ["local_present", "remote_unchecked"])

    def test_invalid_media_metadata_and_reference_are_reported_without_values(self):
        when = "2026-12-14T15:00:00+00:00"
        report, code = self.report([
            self.post(when, asset_path="site/assets/social/missing.jpg"),
            self.post(when, asset_path="site/assets/social/empty.mp4", media_type="REELS"),
            self.post(when, asset_path="site/assets/social/linked.jpg"),
            self.post(when, asset_path="site/assets/social/linked-dir/photo.jpg"),
            self.post(when, asset_path="site/assets/social/../../../photo.jpg"),
            self.post(when, asset_path="site/assets/social/photo.jpg", media_type="REELS"),
            self.post(when, asset_url="https://fixture-user:fixture-secret@example.test/a.jpg"),
            self.post(when, asset_url="https://example.test:99999/a.jpg"),
            self.post(when, asset_url="https://example.test/a b.jpg"),
            self.post(when, asset_url="https://example.test/a\tb.jpg"),
            self.post(when, media_type="private-invalid-value"),
        ], 1)
        self.assertEqual(code, 1)
        self.assertEqual(report["uncovered_dates"], ["2026-12-15"])
        self.assertEqual([x["issue"] for x in report["issues"]], [
            "missing_local_asset", "empty_local_asset", "invalid_asset_path",
            "invalid_or_unreadable_asset_path", "invalid_asset_path", "invalid_asset_extension", "invalid_asset_url",
            "invalid_asset_url", "invalid_asset_url", "invalid_asset_url", "unsupported_media_type",
        ])
        self.assertNotIn("fixture-secret", json.dumps(report))
        self.assertNotIn("private-invalid-value", json.dumps(report))
        self.assertNotIn(str(self.root), json.dumps(report))

    def test_overdue_scheduled_row_does_not_cover_today(self):
        overdue = self.post("2026-12-14T14:00:00+00:00")
        report, code = self.report([overdue], 1)
        self.assertEqual((code, report["status"]), (1, "attention"))
        self.assertEqual(report["upcoming"], [])
        self.assertEqual(report["uncovered_dates"], ["2026-12-15"])
        self.assertEqual(report["issues"], [{"row": 1, "issue": "overdue_scheduled"}])

    def test_published_post_covers_day_without_media_lookup(self):
        report, code = self.report([self.post("2026-12-14T16:00:00+00:00", status="published",
                                              asset_path="/not/a/local/file")], 1)
        self.assertEqual((code, report["status"], report["uncovered_dates"]), (0, "ok", []))

    def test_cli_missing_schedule_does_not_load_or_create_plan(self):
        buf = io.StringIO()
        with (patch.object(sys, "argv", ["meta_ig_publisher.py", "status", "--preflight-days", "1"]),
              patch.multiple(publisher, ROOT=self.root, SCHEDULE_PATH=self.ledger),
              patch.object(publisher, "load_plan", side_effect=AssertionError("must not bootstrap")),
              patch.object(publisher, "load_env", side_effect=AssertionError("must not read credentials")),
              contextlib.redirect_stdout(buf)):
            self.assertEqual(publisher.main(), 2)
        self.assertEqual(json.loads(buf.getvalue())["status"], "missing_schedule")
        self.assertFalse(self.ledger.exists())

    def check_invalid_cli(self):
        buf = io.StringIO()
        with (patch.object(sys, "argv", ["meta_ig_publisher.py", "status", "--preflight-days", "1"]),
              patch.multiple(publisher, ROOT=self.root, SCHEDULE_PATH=self.ledger),
              patch.object(publisher, "load_plan", side_effect=AssertionError("must not bootstrap")),
              patch.object(publisher, "load_env", side_effect=AssertionError("must not read credentials")),
              patch("socket.socket", side_effect=AssertionError("network forbidden")),
              contextlib.redirect_stdout(buf)):
            self.assertEqual(publisher.main(), 2)
        self.assertEqual(json.loads(buf.getvalue())["status"], "invalid_schedule")
        self.assertNotIn(str(self.root), buf.getvalue())

    def test_cli_rejects_final_and_intermediate_ledger_symlinks(self):
        target = self.root / "target"
        target.mkdir()
        (target / self.ledger.name).write_text('{"posts":[]}')
        self.ledger.symlink_to(target / self.ledger.name)
        self.check_invalid_cli()
        self.ledger.unlink()
        self.ledger.parent.rmdir()
        self.ledger.parent.symlink_to(target, target_is_directory=True)
        self.check_invalid_cli()

    def test_cli_rejects_fifo_oversize_bad_json_and_excess_rows(self):
        os.mkfifo(self.ledger)
        self.check_invalid_cli()
        self.ledger.unlink()
        with self.ledger.open("wb") as out:
            out.truncate(publisher.PREFLIGHT_MAX_LEDGER_BYTES + 1)
        self.check_invalid_cli()
        self.ledger.write_bytes(b"[" * 5000)
        self.check_invalid_cli()
        self.ledger.write_text(json.dumps({"posts": [None] * (publisher.PREFLIGHT_MAX_LEDGER_ROWS + 1)}))
        self.check_invalid_cli()

    def test_cli_bounds(self):
        for value in ("0", "32", "bad"):
            with (self.subTest(value=value),
                  patch.object(sys, "argv", ["meta_ig_publisher.py", "status", "--preflight-days", value]),
                  contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error):
                publisher.main()
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
