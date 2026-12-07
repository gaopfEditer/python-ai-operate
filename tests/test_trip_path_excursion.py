# coding=utf-8
import unittest

from signals.binance_copy_trading.trip_path_excursion import (
    excursion_from_klines,
    pnl_pct_from_entry,
    summarize_excursion_rows,
)


class TripPathExcursionTests(unittest.TestCase):
    def test_pnl_pct_short(self):
        self.assertAlmostEqual(
            pnl_pct_from_entry(side="short", entry=100.0, px=90.0), 10.0, places=4
        )
        self.assertAlmostEqual(
            pnl_pct_from_entry(side="short", entry=100.0, px=105.0), -5.0, places=4
        )

    def test_excursion_short_win(self):
        # 开空 100，盘中最低 90（+10%），最高 102（-2%），平 95（+5%）
        kl = [
            [1_000_000, "99", "102", "90", "95", "0", 0, 0, 0, 0, 0, 0],
        ]
        trip = {
            "side": "short",
            "entry_px": 100.0,
            "exit_px": 95.0,
            "symbol": "TESTUSDT",
            "actual_pnl_pct": 5.0,
        }
        ex = excursion_from_klines(trip, kl, entry_ms=1_000_000, exit_ms=1_000_000)
        self.assertTrue(ex.get("ok"))
        self.assertAlmostEqual(ex["mfe_pct"], 10.0, places=2)
        self.assertAlmostEqual(ex["mae_pct"], -2.0, places=2)
        self.assertAlmostEqual(ex["exit_pnl_pct"], 5.0, places=2)
        self.assertAlmostEqual(ex["giveback_pct"], 5.0, places=2)
        self.assertAlmostEqual(ex["capture_ratio"], 0.5, places=2)

    def test_summarize(self):
        s = summarize_excursion_rows(
            [
                {"ok": True, "exit_pnl_pct": 5.0, "mfe_pct": 8.0, "mae_pct": -1.0, "giveback_pct": 3.0, "capture_ratio": 0.62, "accurate_exit_heuristic": True},
                {"ok": True, "exit_pnl_pct": -2.0, "mfe_pct": 1.0, "mae_pct": -4.0, "giveback_pct": 0.0, "capture_ratio": None, "accurate_exit_heuristic": True},
            ]
        )
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["wins"], 1)
        self.assertEqual(s["losses"], 1)


if __name__ == "__main__":
    unittest.main()