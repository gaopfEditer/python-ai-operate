#!/usr/bin/env python3
# coding=utf-8
"""某带单员在时间段内每笔回合：持仓最大盈亏、偏离峰谷、平仓捕获率。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_dt(s: str) -> int:
    s = (s or "").strip()
    sh = timezone(timedelta(hours=8))
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=sh)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    raise SystemExit(f"无法解析时间: {s!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description="带单员回合路径波动报告")
    ap.add_argument("--lead", required=True, help="带单员 id，如 5230099962881911809 或 tg_4301813730")
    ap.add_argument("--from", dest="from_dt", required=True, help="平仓起始（含），如 2025-11-27")
    ap.add_argument("--to", dest="to_dt", required=True, help="平仓结束（含），如 2025-12-05")
    ap.add_argument("-o", "--out", default="", help="写入 JSON 路径，默认 stdout")
    ap.add_argument("--no-fetch", action="store_true", help="跳过 K 线（仅列回合元数据）")
    args = ap.parse_args()

    from_ms = _parse_dt(args.from_dt)
    to_ms = _parse_dt(args.to_dt) + 86_400_000 - 1

    from signals.binance_copy_trading.round_trips import pair_round_trips
    from signals.binance_copy_trading.settlement import card_to_pair_record, _is_copy_card
    from signals.card_db import _row_to_card, connect, init_db
    from signals.binance_copy_trading.trip_path_excursion import build_lead_excursion_report

    lid = str(args.lead).strip()
    list_id = f"binance:copy:{lid}"
    init_db()
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM signal_cards WHERE list_id=? ORDER BY created_at_ts",
            (list_id,),
        ).fetchall()
    cards = [_row_to_card(r) for r in rows if _is_copy_card(_row_to_card(r))]
    records = [card_to_pair_record(c) for c in cards]
    for rec in records:
        rec["lead_id"] = lid
    trips = pair_round_trips(records)

    if args.no_fetch:

        def _no_fetch(_sym, _a, _b):
            return []

        report = build_lead_excursion_report(
            trips,
            lead_id=lid,
            from_exit_ms=from_ms,
            to_exit_ms=to_ms,
            fetch=_no_fetch,
        )
    else:
        report = build_lead_excursion_report(
            trips,
            lead_id=lid,
            from_exit_ms=from_ms,
            to_exit_ms=to_ms,
        )

    report["window"] = {
        "from": args.from_dt,
        "to": args.to_dt,
        "from_exit_ms": from_ms,
        "to_exit_ms": to_ms,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"written {args.out} · trips {report.get('trip_count')} · ok {report.get('ok_count')}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())