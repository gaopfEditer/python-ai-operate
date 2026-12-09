# coding=utf-8
import unittest

from signals.binance_copy_trading.cards_sync import _merge_copy_signals
from signals.binance_copy_trading.market_entry import (
    _PRICE_CACHE,
    fill_missing_signal_prices,
)
from signals.binance_copy_trading.parse import enrich_record

LEAD = {
    "id": "5261429206216458753",
    "name": "爽翻翻",
    "url": "https://www.binance.com/zh-CN/copy-trading/lead-details/5261429206216458753",
}
# 2026-12-09 02:06:01 HKT
CLOSE_MS = 1796753161000
MINUTE = CLOSE_MS - (CLOSE_MS % 60_000)


def _fake_fetch(sym, start, end):
    assert sym == "BTCUSDT"
    return [[MINUTE - 60_000, "47187.70"], [MINUTE, "47344.80"], [MINUTE + 60_000, "47476.40"]]


def _fail_fetch(sym, start, end):
    raise RuntimeError("network down")


class TestMarketEntry(unittest.TestCase):
    def setUp(self):
        _PRICE_CACHE.clear()

    def test_close_without_avg_gets_signal_time_price(self):
        rec = enrich_record(
            LEAD,
            {
                "time_label": "12-09, 02:06:01",
                "action_type": "平多",
                "body": "卖出平多BTCUSDT永续合约 ，总价值为 5165.1USDT 。",
            },
        )
        self.assertIn("入场：市价", rec["display_blurb"])
        st = fill_missing_signal_prices([rec], fetch=_fake_fetch)
        self.assertEqual(st["kline"], 1)
        self.assertEqual(rec["signal"]["entry"], "47344.8")
        self.assertEqual(rec["signal"]["entry_px_kind"], "market_kline_1m")
        self.assertIn("入场：47344.8 USDT", rec["display_blurb"])
        self.assertNotIn("市价", rec["display_blurb"])
        self.assertIn("入场：47344.8 USDT", rec["signal"]["summary"])

    def test_open_without_avg_gets_signal_time_price(self):
        rec = enrich_record(
            LEAD,
            {
                "time_label": "12-09, 02:06:30",
                "action_type": "开空",
                "body": "卖出开空BTCUSDT永续合约 ，总价值为 1968.0USDT 。",
            },
        )
        st = fill_missing_signal_prices([rec], fetch=_fake_fetch)
        self.assertEqual(st["kline"], 1)
        self.assertEqual(rec["signal"]["entry"], "47344.8")

    def test_existing_fill_avg_untouched(self):
        rec = enrich_record(
            LEAD,
            {
                "time_label": "12-09, 11:00:00",
                "action_type": "开多",
                "body": "以均价为30.7USDT 买入开多SOXLUSDT永续合约 ，成交数量为 9.94SOXL，总价值为 305.16USDT 。",
            },
        )
        before = dict(rec["signal"])
        st = fill_missing_signal_prices([rec], fetch=_fail_fetch)
        self.assertEqual(st["missing"], 0)
        self.assertEqual(rec["signal"], before)

    def test_derived_from_notional_and_qty(self):
        rec = enrich_record(
            LEAD,
            {
                "time_label": "12-09, 03:00:00",
                "action_type": "平空",
                "body": "买入平空ETHUSDT永续合约 ，成交数量为 2ETH，总价值为 6000USDT 。",
            },
        )
        st = fill_missing_signal_prices([rec], fetch=_fail_fetch)
        self.assertEqual(st["derived"], 1)
        self.assertEqual(float(rec["signal"]["entry"]), 3000.0)

    def test_fetch_failure_leaves_market_label(self):
        rec = enrich_record(
            LEAD,
            {
                "time_label": "12-09, 02:06:01",
                "action_type": "平多",
                "body": "卖出平多BTCUSDT永续合约 ，总价值为 5165.1USDT 。",
            },
        )
        st = fill_missing_signal_prices([rec], fetch=_fail_fetch)
        self.assertEqual(st["unresolved"], 1)
        self.assertIn("入场：市价", rec["display_blurb"])

    def test_merge_keeps_old_fill_over_estimated(self):
        old = {"entry": "90000", "entries": ["90000"], "entry_px_kind": "fill_avg"}
        new = {"entry": "47344.8", "entries": ["47344.8"], "entry_px_kind": "market_kline_1m"}
        merged = _merge_copy_signals(old, new)
        self.assertEqual(merged["entry"], "90000")
        self.assertEqual(merged["entry_px_kind"], "fill_avg")

    def test_merge_fill_replaces_estimated(self):
        old = {"entry": "47344.8", "entries": ["47344.8"], "entry_px_kind": "market_kline_1m"}
        new = {"entry": "90000", "entries": ["90000"], "entry_px_kind": "fill_avg"}
        merged = _merge_copy_signals(old, new)
        self.assertEqual(merged["entry"], "90000")


if __name__ == "__main__":
    unittest.main()
