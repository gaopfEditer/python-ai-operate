# coding=utf-8
"""Cards API post_card 重试策略（纯单元，不走网络）。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signals.push import _cards_api_retry_count, _cards_api_should_retry


class TestCardsApiRetry(unittest.TestCase):
    def test_retry_count_defaults_and_caps(self):
        self.assertEqual(_cards_api_retry_count({}), 2)
        self.assertEqual(_cards_api_retry_count({"max_retries": 9}), 5)
        self.assertEqual(_cards_api_retry_count({"max_retries": 0}), 0)
        self.assertEqual(_cards_api_retry_count({"max_retries": "bad"}), 2)

    def test_should_retry_transient_only(self):
        self.assertTrue(_cards_api_should_retry(0))
        self.assertTrue(_cards_api_should_retry(503))
        self.assertTrue(_cards_api_should_retry(429))
        self.assertFalse(_cards_api_should_retry(400))
        self.assertFalse(_cards_api_should_retry(404))


if __name__ == "__main__":
    unittest.main()
