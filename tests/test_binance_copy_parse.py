# coding=utf-8
import unittest

from signals.binance_copy_trading.parse import (
    enrich_record,
    extract_coins,
    format_copy_trade_blurb,
    record_to_signal,
)
from signals.binance_copy_trading.timeline_js import CLICK_LATEST_OPS_TAB_JS


class TestBinanceCopyParse(unittest.TestCase):
    def test_velvet_short_signal(self):
        body = (
            "以均价为0.11303USDT 卖出开空VELVETUSDT永续合约 ，成交数量为 2,432VELVET"
            "，总价值为 274.88896USDT 。"
        )
        sig = record_to_signal({"action_type": "开空", "body": body})
        self.assertEqual(sig["direction"], "short")
        self.assertIn("VELVET", sig["coins"])
        self.assertEqual(sig.get("notional_usdt"), "274.88896")
        blurb = format_copy_trade_blurb({"action_type": "开空", "body": body, "signal": sig})
        self.assertIn("📉 VELVETUSDT 做空", blurb)
        self.assertIn("入场：0.11303 USDT", blurb)
        self.assertIn("开单价值：274.88896 USDT", blurb)

    def test_enrich_record_content_id_stable(self):
        lead = {
            "id": "5075281354358777856",
            "name": "熬鹰资本",
            "url": "https://www.binance.com/zh-CN/copy-trading/lead-details/5075281354358777856",
        }
        raw = {
            "time_label": "11-28, 07:56:49",
            "action_type": "开空",
            "body": "卖出开空BTCUSDT永续合约",
        }
        r1 = enrich_record(lead, raw)
        r2 = enrich_record(lead, raw)
        self.assertEqual(r1["content_id"], r2["content_id"])
        self.assertTrue(r1["published_iso"])

    def test_extract_coins(self):
        self.assertEqual(extract_coins("ETHUSDT永续合约"), ["ETH"])


    def test_click_js_uses_exact_tab_label(self):
        self.assertIn("最新操作记录", CLICK_LATEST_OPS_TAB_JS)
        self.assertNotIn("indexOf('操作记录')", CLICK_LATEST_OPS_TAB_JS)


if __name__ == "__main__":
    unittest.main()