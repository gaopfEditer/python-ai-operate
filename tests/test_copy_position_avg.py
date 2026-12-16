# coding=utf-8
from __future__ import annotations

from signals.binance_copy_trading.position_avg import (
    _match_position_avg,
    attach_position_avg_to_close_records,
)


def test_match_position_avg_prefers_latest_update():
    rows = [
        {"symbol": "SUIUSDT", "side": "SHORT", "avgCost": 1.0, "updateTime": 1},
        {"symbol": "SUIUSDT", "side": "SHORT", "avgCost": 1.0285349, "updateTime": 99},
    ]
    assert _match_position_avg(rows, "SUIUSDT", "SHORT") == 1.0285349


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
        fetch_positions=lambda _pid, referer="": [
            {"symbol": "SUIUSDT", "positionSide": "SHORT", "avgCost": 1.03}
        ],
    )
    assert n == 0
    assert "position_avg_entry_px" not in rec["signal"]


def test_attach_position_avg_on_plain_close():
    lead = {"id": "4532994172262753536", "name": "Sky"}
    rec = {
        "lead_id": "4532994172262753536",
        "action_type": "平空",
        "signal": {"direction": "short", "coins": ["SUIUSDT"]},
    }
    n = attach_position_avg_to_close_records(
        lead,
        [rec],
        fetch_positions=lambda _pid, referer="": [
            {"symbol": "SUIUSDT", "positionSide": "SHORT", "avgCost": 1.0285349, "updateTime": 10}
        ],
    )
    assert n == 1
    assert rec["signal"]["position_avg_entry_px"] == 1.0285349