# coding=utf-8
import unittest

from signals.binance_copy_trading.parse import record_to_signal
from signals.binance_copy_trading.round_trips import pair_round_trips


def _rec(
    *,
    lead_id: str,
    content_id: str,
    action_type: str,
    body: str,
    order_ms: int,
    time_label: str = "",
) -> dict:
    sig = record_to_signal({"action_type": action_type, "body": body})
    return {
        "lead_id": lead_id,
        "content_id": content_id,
        "action_type": action_type,
        "body": body,
        "time_label": time_label,
        "bapi_order_time": order_ms,
        "signal": sig,
    }


class TestBinanceCopyRoundTrips(unittest.TestCase):
    def test_buy_sell_pairs_like_azhe(self):
        lid = "5256864043517141504"
        rows = [
            _rec(
                lead_id=lid,
                content_id="open1",
                action_type="买入",
                body="以均价为100USDT 买入BTCUSDT永续合约 ，成交数量为 1BTC，总价值为 100USDT 。",
                order_ms=1_700_000_000_000,
                time_label="11-01, 10:00:00",
            ),
            _rec(
                lead_id=lid,
                content_id="close1",
                action_type="卖出",
                body="以均价为110USDT 卖出BTCUSDT永续合约 ，成交数量为 1BTC，总价值为 110USDT 。",
                order_ms=1_700_000_360_000,
                time_label="11-01, 11:00:00",
            ),
        ]
        trips = pair_round_trips(rows)
        self.assertEqual(len(trips), 1)
        t = trips[0]
        self.assertEqual(t["lead_id"], lid)
        self.assertEqual(t["symbol"], "BTCUSDT")
        self.assertEqual(t["side"], "long")
        self.assertAlmostEqual(t["actual_pnl_pct"], 10.0, places=2)
        self.assertEqual(t["open_content_id"], "open1")
        self.assertEqual(t["close_content_id"], "close1")

    def test_buy_sell_direction_not_unknown(self):
        sig_buy = record_to_signal(
            {
                "action_type": "买入",
                "body": "以均价为1USDT 买入ETHUSDT永续合约",
            }
        )
        sig_sell = record_to_signal(
            {
                "action_type": "卖出",
                "body": "以均价为1.1USDT 卖出ETHUSDT永续合约",
            }
        )
        self.assertEqual(sig_buy["direction"], "long")
        self.assertEqual(sig_sell["direction"], "long")
        self.assertGreaterEqual(sig_buy["confidence"], 0.85)

    def test_ping_duo_ping_kong_still_pairs(self):
        lid = "5075281354358777856"
        rows = [
            _rec(
                lead_id=lid,
                content_id="o",
                action_type="开多",
                body="以均价为50USDT 买入开多BTCUSDT永续合约 ，成交数量为 1BTC，总价值为 50USDT 。",
                order_ms=1_700_000_000_000,
            ),
            _rec(
                lead_id=lid,
                content_id="c",
                action_type="平多",
                body="以均价为55USDT 卖出平多BTCUSDT永续合约 ，成交数量为 1BTC，总价值为 55USDT 。",
                order_ms=1_700_001_000_000,
            ),
        ]
        trips = pair_round_trips(rows)
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["side"], "long")
        self.assertAlmostEqual(trips[0]["actual_pnl_pct"], 10.0, places=2)

    def test_open_short_close_ping_kong(self):
        lid = "x"
        rows = [
            _rec(
                lead_id=lid,
                content_id="o",
                action_type="开空",
                body="以均价为200USDT 卖出开空ETHUSDT永续合约 ，成交数量为 1ETH，总价值为 200USDT 。",
                order_ms=1,
            ),
            _rec(
                lead_id=lid,
                content_id="c",
                action_type="平空",
                body="以均价为190USDT 买入平空ETHUSDT永续合约 ，成交数量为 1ETH，总价值为 190USDT 。",
                order_ms=2,
            ),
        ]
        trips = pair_round_trips(rows)
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["side"], "short")
        self.assertAlmostEqual(trips[0]["actual_pnl_pct"], 5.0, places=2)


if __name__ == "__main__":
    unittest.main()