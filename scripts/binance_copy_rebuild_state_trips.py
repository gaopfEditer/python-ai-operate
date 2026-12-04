#!/usr/bin/env python3
# coding=utf-8
"""从 cards.db 全量配对带单回合，写入 copy_trading state（供 Console round_trip_summary）。"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_DB = ROOT / "output" / "signals" / "cards.db"


def _load_copy_cards(db_path: Path) -> List[Dict[str, Any]]:
    from signals.card_db import _row_to_card, connect, init_db

    if not db_path.is_file():
        return []
    init_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM signal_cards
            WHERE list_id LIKE 'binance:copy:%'
            ORDER BY created_at_ts ASC
            """
        ).fetchall()
    return [_row_to_card(r) for r in rows if r]


def main() -> int:
    from signals.binance_copy_trading.settlement import trips_for_state_summary
    from signals.binance_copy_trading.store import load_state, save_state

    cards = _load_copy_cards(DEFAULT_DB)
    if not cards:
        print("cards.db 无带单卡", file=sys.stderr)
        return 1
    trips = trips_for_state_summary(cards)
    by_lead: Dict[str, List[Dict[str, Any]]] = {}
    for trip in trips:
        lid = str(trip.get("lead_id") or "")
        if not lid:
            continue
        slim = {
            k: trip.get(k)
            for k in (
                "lead_id",
                "kol_name",
                "symbol",
                "side",
                "entry_px",
                "exit_px",
                "actual_pnl_pct",
                "open_time_label",
                "close_time_label",
                "path_stats",
                "close_content_id",
            )
        }
        by_lead.setdefault(lid, []).append(slim)
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    st = load_state()
    st["backfill_round_trips"] = {
        "range": "last_180d",
        "trip_count": len(trips),
        "by_lead": by_lead,
        "updated_at": now,
        "source": "cards.db",
    }
    save_state(st)
    print(f"回合 {len(trips)} · {len(by_lead)} 位带单员 · 卡 {len(cards)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())