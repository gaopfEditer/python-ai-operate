# coding=utf-8
import unittest
from datetime import datetime

from signals.binance_copy_trading.stats import (
    normalize_summary_range,
    summary_from_state,
    trip_close_dt,
)
from signals.tweet_log import BEIJING_TZ


ETH_LID = "5221328836951983617"
FROZEN_NOW = datetime(2026, 12, 1, 0, 23, 0, tzinfo=BEIJING_TZ)


def _trip(close_label: str, *, pnl: float = 1.0) -> dict:
    return {
        "lead_id": ETH_LID,
        "actual_pnl_pct": pnl,
        "close_time_label": close_label,
        "open_time_label": "11-01, 10:00:00",
    }


def _eth_fixture_state() -> dict:
    """2026-12-01 00:23 上海：近 7 天 6 笔（11-24/26/27/29），近 30 天共 36 笔。"""
    trips_7d = [
        _trip("11-24, 18:00:00"),
        _trip("11-26, 12:00:00"),
        _trip("11-27, 08:00:00"),
        _trip("11-29, 18:26:39"),
        _trip("11-29, 20:00:00"),
        _trip("11-29, 22:00:00"),
    ]
    trips_older = [
        _trip(f"11-{day:02d}, {(i % 24):02d}:00:00")
        for day in range(2, 12)
        for i in range(3)
    ]
    return {
        "backfill_round_trips": {
            "range": "last_30d",
            "updated_at": "2026-11-30T12:00:00",
            "by_lead": {ETH_LID: trips_7d + trips_older},
        }
    }


class TestBinanceCopyStatsRange(unittest.TestCase):
    def test_normalize_summary_range_defaults(self):
        self.assertEqual(normalize_summary_range(""), "last_30d")
        self.assertEqual(normalize_summary_range(None), "last_30d")
        self.assertEqual(normalize_summary_range("last_7d"), "last_7d")
        self.assertEqual(normalize_summary_range("LAST_90D"), "last_90d")
        self.assertEqual(normalize_summary_range("last_14d"), "last_30d")

    def test_trip_close_dt_prefers_exit_ms(self):
        trip = {"exit_ms": 1_763_000_000_000, "close_time_label": "01-01, 00:00:00"}
        dt = trip_close_dt(trip, now=FROZEN_NOW)
        self.assertIsNotNone(dt)
        self.assertEqual(int(dt.timestamp() * 1000), 1_763_000_000_000)

    def test_eth_counts_differ_last_7d_vs_last_30d(self):
        st = _eth_fixture_state()
        s7 = summary_from_state(st, range_key="last_7d", now=FROZEN_NOW)
        s30 = summary_from_state(st, range_key="last_30d", now=FROZEN_NOW)
        self.assertEqual(s7["range"], "last_7d")
        self.assertEqual(s30["range"], "last_30d")
        eth7 = s7["by_lead"][ETH_LID]["trip_count"]
        eth30 = s30["by_lead"][ETH_LID]["trip_count"]
        self.assertEqual(eth7, 6)
        self.assertEqual(eth30, 36)
        self.assertNotEqual(eth7, eth30)

    def test_11_12_not_in_last_7d_window(self):
        st = {
            "backfill_round_trips": {
                "by_lead": {ETH_LID: [_trip("11-12, 15:00:00"), _trip("11-29, 18:26:39")]},
            }
        }
        s7 = summary_from_state(st, range_key="last_7d", now=FROZEN_NOW)
        s30 = summary_from_state(st, range_key="last_30d", now=FROZEN_NOW)
        self.assertEqual(s7["by_lead"][ETH_LID]["trip_count"], 1)
        self.assertEqual(s30["by_lead"][ETH_LID]["trip_count"], 2)


if __name__ == "__main__":
    unittest.main()