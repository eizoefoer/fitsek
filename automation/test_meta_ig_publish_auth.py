"""No-network checks for the Instagram publish-due command's auth boundary."""
import contextlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meta_ig_publisher as publisher


class PublishDueAuthTests(unittest.TestCase):
    def invoke(self, *, when, confirm, token_available=False):
        plan = {"posts": [{"day": 1, "title": "Synthetic post", "status": "scheduled",
                          "scheduled_publish_time_utc": when}]}
        events = []

        def forbid(*args, **kwargs):
            raise AssertionError("External effect forbidden in this test")

        def discover():
            events.append("discover")
            return "fixture-instagram-id"

        def authenticate():
            events.append("token")
            if not token_available:
                raise RuntimeError("fixture credentials unavailable")
            return "fixture-token"

        def publish(post, ig_user_id, token, *, container_timeout):
            self.assertTrue(confirm and token_available)
            self.assertIs(post, plan["posts"][0])
            self.assertEqual((ig_user_id, token, container_timeout), ("fixture-instagram-id", "fixture-token", 120))
            events.append("publish")
            post["status"] = "published"
            return {"published_media_id": "fixture-media-id"}

        def save(saved):
            self.assertIs(saved, plan)
            self.assertEqual(saved["posts"][0]["status"], "published")
            events.append("save")

        args = ["meta_ig_publisher.py", "publish-due"] + (["--confirm"] if confirm else [])
        output = io.StringIO()
        try:
            with (
                patch.object(sys, "argv", args),
                patch.multiple(
                    publisher, load_plan=lambda: plan, discover_ig_user_id=discover,
                    publish_token=authenticate, publish_post=publish, save_plan=save,
                    graph=forbid, time=SimpleNamespace(time=lambda: 100, sleep=forbid),
                ),
                patch("socket.socket", side_effect=forbid),
                contextlib.redirect_stdout(output),
            ):
                result = publisher.main()
        except RuntimeError as error:
            result = str(error)
        return result, events, output.getvalue()

    def test_future_only_is_credentialless_with_or_without_confirmation(self):
        for confirm in (False, True):
            with self.subTest(confirm=confirm):
                self.assertEqual(self.invoke(when=101, confirm=confirm), (0, [], ""))

    def test_due_dry_run_is_credentialless(self):
        result, events, output = self.invoke(when=99, confirm=False)
        self.assertEqual((result, events), (0, []))
        self.assertEqual(json.loads(output), {"dry_run_due": [{"day": 1, "title": "Synthetic post"}]})

    def test_confirmed_due_without_credentials_fails_before_publish(self):
        self.assertEqual(
            self.invoke(when=99, confirm=True),
            ("fixture credentials unavailable", ["discover", "token"], ""),
        )

    def test_confirmed_due_with_credentials_preserves_publish_then_save(self):
        result, events, output = self.invoke(when=99, confirm=True, token_available=True)
        self.assertEqual((result, events), (0, ["discover", "token", "publish", "save"]))
        self.assertEqual(json.loads(output)["published"], [{"published_media_id": "fixture-media-id"}])


if __name__ == "__main__":
    unittest.main()
