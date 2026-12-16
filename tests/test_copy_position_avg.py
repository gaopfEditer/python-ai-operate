# coding=utf-8
from __future__ import annotations

from datetime import datetime, timezone

from signals.binance_copy_trading.position_avg import (
    _match_position_avg,
    attach_position_avg_to_close_records,
)


def test_match_position_avg_uses_close_time_window_not_latest_row():
    close_ms = int(datetime(2025, 12, 15, 23, 31, 51, tzinfo=timezone.utc).timestamp() * 1000)
    opened_sui = int(datetime(2025, 10, 8, 13, 13, tzinfo=timezone.utc).timestamp() * 1000)
    opened_later = int(datetime(2025, 12, 20, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    rows = [
        {
            "symbol": "SUIUSDT",
            "side": "Short",
            "avgCost": 1.0285349,
            "opened": opened_sui,
            "closed": None,
        },
        {
            "symbol": "SUIUSDT",
            "side": "Short",
            "avgCost": 2.5,
            "opened": opened_later,
            "closed": None,
            "updateTime": 999,
        },
    ]
    avg = _match_position_avg(rows, "SUIUSDT", "SHORT", close_ms)
    assert avg == 1.0285349


def test_attach_position_avg_skips_settled_round():
    lead = {"id": "4532994172262753536", "name": "Sky"}
    rec = {
        "lead_id": "4532994172262753536",
        "action_type": "平空",
        "signal": {
            "direction": "short",
            "copy_settlement": {"status": "settled", "role": "close"},
        },
    }
    n = attach_position_avg_to_close_records(
        lead,
        [rec],
        fetch_positions=lambda _pid, referer="", max_pages=40: [
            {"symbol": "SUIUSDT", "positionSide": "SHORT", "avgCost": 1.03, "opened": 1, "closed": None}
        ],
    )
    assert n == 0
    assert "position_avg_entry_px" not in rec["signal"]


def test_attach_position_avg_on_plain_close():
    lead = {"id": "4532994172262753536", "name": "Sky"}
    close_ms = int(datetime(2025, 12, 15, 23, 31, 51, tzinfo=timezone.utc).timestamp() * 1000)
    opened_ms = int(datetime(2025, 10, 8, 13, 13, tzinfo=timezone.utc).timestamp() * 1000)
    rec = {
        "lead_id": "4532994172262753536",
        "action_type": "平空",
        "published_iso": "2025-12-15T23:31:51+00:00",
        "signal": {"direction": "short", "coins": ["SUIUSDT"]},
    }
    n = attach_position_avg_to_close_records(
        lead,
        [rec],
        fetch_positions=lambda _pid, referer="", max_pages=40: [
            {
                "symbol": "SUIUSDT",
                "positionSide": "SHORT",
                "avgCost": 1.0285349,
                "opened": opened_ms,
                "closed": None,
            }
        ],
    )
    assert n == 1
    assert rec["signal"]["position_avg_entry_px"] == 1.0285349