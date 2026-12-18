# coding=utf-8
"""List pipeline 配置与去重契约（无网络）。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PIPELINE_SRC = (ROOT / "signals" / "pipeline.py").read_text(encoding="utf-8")


class TestListPipelineContract(unittest.TestCase):
    def test_do_push_reads_push_enabled(self):
        self.assertIn('do_push = bool(cfg.get("push_enabled", False))', PIPELINE_SRC)

    def test_filter_uses_stored_tweet_not_seen_only(self):
        self.assertIn("is_stored_tweet(tid)", PIPELINE_SRC)
        self.assertNotIn("is_seen(tid)", PIPELINE_SRC)


class TestIsStoredTweet(unittest.TestCase):
    def test_falls_back_to_card_db(self):
        from signals import store

        with mock.patch.object(store, "is_seen", return_value=False):
            with mock.patch(
                "signals.card_db.db_get_card_by_tweet_id", return_value={"tweet_id": "1"}
            ):
                self.assertTrue(store.is_stored_tweet("1"))


if __name__ == "__main__":
    unittest.main()
