# coding=utf-8
import unittest

from signals.binance_copy_trading.bapi import action_labels, order_row_to_raw_record
from signals.binance_copy_trading.parse import enrich_record, record_to_signal


class TestBinanceCopyBapi(unittest.TestCase):
    def test_action_labels_open_short(self):
        self.assertEqual(action_labels("SELL", "SHORT"), ("开空", "卖出开空"))

    def test_action_labels_without_position_side(self):
        self.assertEqual(action_labels("BUY", ""), ("买入", "买入"))
        self.assertEqual(action_labels("BUY", "BOTH"), ("买入", "买入"))
        self.assertEqual(action_labels("SELL", ""), ("卖出", "卖出"))

    def test_order_row_to_raw_record(self):
        row = {
            "symbol": "VELVETUSDT",
            "baseAsset": "VELVET",
            "side": "SELL",
            "positionSide": "SHORT",
            "executedQty": 2432,
            "avgPrice": 0.11303,
            "orderTime": 1732771009000,
        }
        raw = order_row_to_raw_record(row)
        self.assertEqual(raw["action_type"], "开空")
        self.assertIn("VELVETUSDT", raw["body"])
        self.assertEqual(raw.get("fetch_source"), "cookie+api")
        lead = {
            "id": "5075281354358777856",
            "name": "熬鹰资本",
            "url": "https://www.binance.com/zh-CN/copy-trading/lead-details/5075281354358777856",
        }
        rec = enrich_record(lead, raw)
        sig = record_to_signal(rec)
        self.assertEqual(sig["direction"], "short")


if __name__ == "__main__":
    unittest.main()