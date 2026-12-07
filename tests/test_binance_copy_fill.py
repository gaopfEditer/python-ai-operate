# coding=utf-8
import unittest

from signals.binance_copy_trading.bapi import ms_to_time_label, order_row_to_raw_record
from signals.binance_copy_trading.cards_sync import _merge_copy_signals
from signals.binance_copy_trading.fill_backfill import apply_bapi_fills_to_records
from signals.binance_copy_trading.parse import (
    enrich_record,
    record_to_signal,
    structured_fill_from_record,
)
from signals.binance_copy_trading.round_trips import pair_round_trips

LEAD = {
    "id": "5075281354358777856",
    "name": "test",
    "url": "https://www.binance.com/zh-CN/copy-trading/lead-details/5075281354358777856",
}


class TestBinanceCopyFill(unittest.TestCase):
    def test_body_without_avg_has_no_entry(self):
        body = "卖出开空ETHUSDT永续合约"
        sig = record_to_signal({"action_type": "开空", "body": body})
        self.assertEqual(sig.get("entry"), "")
        self.assertEqual(sig.get("entries"), [])
        self.assertNotIn("entry_px_kind", sig)

    def test_bapi_avg_zero_not_entry(self):
        raw = order_row_to_raw_record(
            {
                "symbol": "ETHUSDT",
                "baseAsset": "ETH",
                "side": "SELL",
                "positionSide": "SHORT",
                "executedQty": 10,
                "avgPrice": 0,
                "orderTime": 1733558279000,
            }
        )
        self.assertEqual(raw.get("bapi_avg_price"), 0.0)
        fill = structured_fill_from_record(raw)
        self.assertEqual(fill.get("entry"), "")
        sig = record_to_signal(raw)
        self.assertEqual(sig.get("entry"), "")

    def test_bapi_positive_structured_fill(self):
        raw = order_row_to_raw_record(
            {
                "symbol": "ETHUSDT",
                "baseAsset": "ETH",
                "side": "SELL",
                "positionSide": "SHORT",
                "executedQty": 2,
                "avgPrice": 3912.5,
                "orderTime": 1733558279000,
            }
        )
        sig = record_to_signal(raw)
        self.assertEqual(sig.get("entry_px_kind"), "fill_avg")
        self.assertIn("3912.5", sig.get("entry") or "")
        self.assertTrue(sig.get("entries"))

    def test_content_id_stable_when_body_gains_avg(self):
        ts = 1733558279000
        tl = ms_to_time_label(ts)
        raw_dom = {
            "time_label": tl,
            "action_type": "开空",
            "body": "卖出开空ETHUSDT永续合约",
            "bapi_order_time": ts,
            "bapi_symbol": "ETHUSDT",
        }
        raw_fill = {
            **raw_dom,
            "body": (
                "以均价为3912USDT 卖出开空ETHUSDT永续合约 ，"
                "成交数量为 2ETH，总价值为 7824USDT 。"
            ),
            "bapi_avg_price": 3912.0,
            "bapi_executed_qty": 2.0,
        }
        r1 = enrich_record(LEAD, raw_dom)
        r2 = enrich_record(LEAD, raw_fill)
        self.assertEqual(r1["content_id"], r2["content_id"])

    def test_merge_does_not_clobber_fill_entry(self):
        old = {"entry": "100", "entries": ["100"], "entry_px_kind": "fill_avg"}
        new = {"entry": "", "entries": [], "direction": "long"}
        merged = _merge_copy_signals(old, new)
        self.assertEqual(merged["entry"], "100")
        self.assertEqual(merged["entries"], ["100"])
        self.assertEqual(merged["entry_px_kind"], "fill_avg")
        self.assertEqual(merged["direction"], "long")

    def test_apply_bapi_fills_cdp_open(self):
        ts = 1733558279000
        tl = ms_to_time_label(ts)
        tgt = enrich_record(
            LEAD,
            {
                "time_label": tl,
                "action_type": "开空",
                "body": "卖出开空ETHUSDT永续合约",
                "bapi_order_time": ts,
                "bapi_symbol": "ETHUSDT",
            },
        )
        src = enrich_record(
            LEAD,
            order_row_to_raw_record(
                {
                    "symbol": "ETHUSDT",
                    "baseAsset": "ETH",
                    "side": "SELL",
                    "positionSide": "SHORT",
                    "executedQty": 1,
                    "avgPrice": 4000,
                    "orderTime": ts,
                }
            ),
        )
        self.assertFalse(tgt["signal"].get("entry"))
        n = apply_bapi_fills_to_records([tgt], [src])
        self.assertEqual(n, 1)
        self.assertTrue(float(tgt["signal"]["entry"]) > 0)
        self.assertEqual(tgt["signal"].get("entry_px_kind"), "fill_avg")

    def test_round_trip_skips_when_open_has_no_fill(self):
        lid = "x"
        body_close = "以均价为110USDT 卖出平多BTCUSDT永续合约 ，成交数量为 1BTC，总价值为 110USDT 。"
        rows = [
            {
                "lead_id": lid,
                "content_id": "open",
                "action_type": "开多",
                "body": "买入开多BTCUSDT永续合约",
                "bapi_order_time": 1,
                "signal": record_to_signal({"action_type": "开多", "body": "买入开多BTCUSDT永续合约"}),
            },
            {
                "lead_id": lid,
                "content_id": "close",
                "action_type": "平多",
                "body": body_close,
                "bapi_order_time": 2,
                "signal": record_to_signal({"action_type": "平多", "body": body_close}),
            },
        ]
        self.assertEqual(pair_round_trips(rows), [])


if __name__ == "__main__":
    unittest.main()