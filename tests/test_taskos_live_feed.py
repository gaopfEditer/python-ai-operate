# coding=utf-8
import json
import unittest
from io import BytesIO
from unittest import mock

from signals.taskos_live_feed import push_operate_cards


class TestTaskosLiveFeed(unittest.TestCase):
    def test_empty_cards_is_noop(self):
        out = push_operate_cards([], background=False)
        self.assertTrue(out.get("skipped"))
        self.assertEqual(out.get("reason"), "empty")

    def test_sync_push_posts_cards_json(self):
        card = {"id": "bct_1", "text": "test", "signal": {"direction": "long"}}
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["headers"] = dict(req.header_items())
            return BytesIO(b'{"ok":true}')

        with mock.patch.dict(
            "os.environ",
            {"TASKOS_LIVE_FEED_URL": "http://127.0.0.1:3999", "TASKOS_LIVE_FEED_TOKEN": "sek"},
            clear=False,
        ), mock.patch("signals.taskos_live_feed.urllib.request.urlopen", side_effect=fake_urlopen):
            out = push_operate_cards([card], background=False)

        self.assertTrue(out.get("ok"))
        self.assertEqual(captured["url"], "http://127.0.0.1:3999/queue/priority/push")
        self.assertEqual(captured["body"], {"cards": [card]})
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer sek")
        self.assertEqual(captured["headers"].get("X-relay-secret"), "sek")

    def test_background_push_logs_http_failure(self):
        card = {"id": "bct_2", "signal": {"direction": "short"}}

        def fake_urlopen(req, timeout=None):
            raise OSError("connection refused")

        with mock.patch("signals.taskos_live_feed.urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
            "signals.taskos_live_feed.logger"
        ) as log:
            out = push_operate_cards([card], background=False)
            self.assertFalse(out.get("ok"))
            self.assertIn("refused", str(out.get("error", "")))

        with mock.patch("signals.taskos_live_feed._post_sync", return_value={"ok": False, "error": "HTTP 503"}), mock.patch(
            "signals.taskos_live_feed.logger"
        ) as log:
            push_operate_cards([card], background=True)
            deadline = __import__("time").time() + 2.0
            while not log.warning.called and __import__("time").time() < deadline:
                __import__("time").sleep(0.02)
            self.assertTrue(log.warning.called)


if __name__ == "__main__":
    unittest.main()