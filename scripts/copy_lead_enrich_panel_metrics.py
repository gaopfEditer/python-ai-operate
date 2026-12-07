#!/usr/bin/env python3
# coding=utf-8
"""为指定带单员：K 线路径波动 + 写回 cards.db（供 show/rank 明细 MFE/MAE/捕获/倍数）。"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_NOTIONAL_RE = re.compile(
    r"(?:总价值为|开单价值[：:])\s*([\d.,]+)\s*USDT", re.I
)


def _parse_notional_usdt(text: str) -> float | None:
    m = _NOTIONAL_RE.search(text or "")
    if not m:
        return None
    try:
        n = float(m.group(1).replace(",", ""))
        return n if n > 0 else None
    except ValueError:
        return None


def _ms_range(from_dt: str, to_dt: str) -> tuple[int, int]:
    sh = timezone(timedelta(hours=8))
    a = datetime.strptime(from_dt.strip(), "%Y-%m-%d").replace(tzinfo=sh)
    b = datetime.strptime(to_dt.strip(), "%Y-%m-%d").replace(tzinfo=sh)
    return int(a.timestamp() * 1000), int(b.timestamp() * 1000) + 86_400_000 - 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lead", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--from", dest="from_dt", default="")
    ap.add_argument("--to", dest="to_dt", default="")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument(
        "--force",
        action="store_true",
        help="已有 ok excursion 的回合也重算",
    )
    args = ap.parse_args()

    lid = str(args.lead).strip()
    from_ms = to_ms = 0
    if args.from_dt and args.to_dt:
        from_ms, to_ms = _ms_range(args.from_dt, args.to_dt)
    else:
        sh = timezone(timedelta(hours=8))
        end = datetime.now(sh)
        start = end - timedelta(days=max(1, args.days))
        from_ms = int(start.timestamp() * 1000)
        to_ms = int(end.timestamp() * 1000)

    from signals.binance_copy_trading.round_trips import pair_round_trips
    from signals.binance_copy_trading.settlement import (
        _is_copy_card,
        card_to_pair_record,
        enrich_copy_cards_with_settlement,
    )
    from signals.binance_copy_trading.trip_path_excursion import attach_excursion_to_trips
    from signals.card_db import db_get_card_by_tweet_id, db_list_cards, db_upsert_card

    list_id = f"binance:copy:{lid}"
    pool = db_list_cards(
        list_id=list_id,
        limit=8000,
        exact_list_id=True,
        source_mode="binance_copy_trading",
    )
    if not pool:
        print(f"无卡片 {list_id}", file=sys.stderr)
        return 1

    enriched_pool = enrich_copy_cards_with_settlement(pool, pairing_pool=pool)
    for c in enriched_pool:
        db_upsert_card(c)

    records = [card_to_pair_record(c) for c in enriched_pool if _is_copy_card(c)]
    for r in records:
        r["lead_id"] = lid
    trips = pair_round_trips(records)
    windowed = [
        t
        for t in trips
        if from_ms <= int(t.get("exit_ms") or 0) <= to_ms
    ]
    print(f"lead {lid} · 卡 {len(pool)} · 回合 {len(trips)} · 窗口 {len(windowed)}")

    # 跳过已有 ok excursion，减少重复打点与限流
    need: list = []
    skipped = 0
    for t in windowed:
        close_id = str(t.get("close_content_id") or "")
        close_c = db_get_card_by_tweet_id(close_id) if close_id else None
        existing = None
        if isinstance(close_c, dict):
            sig0 = close_c.get("signal") if isinstance(close_c.get("signal"), dict) else {}
            path0 = sig0.get("copy_path") if isinstance(sig0.get("copy_path"), dict) else {}
            existing = path0.get("excursion") if isinstance(path0.get("excursion"), dict) else None
            if not (existing and existing.get("ok")):
                alt = sig0.get("path_excursion") if isinstance(sig0.get("path_excursion"), dict) else None
                if alt and alt.get("ok"):
                    existing = alt
        if (not args.force) and existing and existing.get("ok") and existing.get("mfe_pct") is not None:
            skipped += 1
            t = dict(t)
            t["path_excursion"] = existing
            need.append(("keep", t, close_c))
        else:
            need.append(("calc", t, close_c))

    to_calc = [t for kind, t, _ in need if kind == "calc"]
    print(f"需重算路径 {len(to_calc)} · 已有可跳过 {skipped}")
    calc_done = attach_excursion_to_trips(to_calc, progress=lambda m: print(m)) if to_calc else []
    calc_iter = iter(calc_done)

    updated = 0
    exc_ok = 0
    exc_fail = 0
    fail_reasons: dict[str, int] = {}
    for kind, t0, close_c0 in need:
        if kind == "calc":
            t = next(calc_iter)
        else:
            t = t0
        ex = t.get("path_excursion") if isinstance(t.get("path_excursion"), dict) else {}
        if ex.get("ok"):
            exc_ok += 1
        else:
            exc_fail += 1
            reason = str(ex.get("reason") or "unknown")
            fail_reasons[reason] = fail_reasons.get(reason, 0) + 1
        close_id = str(t.get("close_content_id") or "")
        open_id = str(t.get("open_content_id") or "")
        open_c = db_get_card_by_tweet_id(open_id) if open_id else None
        close_c = close_c0 if isinstance(close_c0, dict) else (
            db_get_card_by_tweet_id(close_id) if close_id else None
        )
        if not isinstance(close_c, dict):
            continue
        card = dict(close_c)
        sig = dict(card.get("signal") or {})
        path = dict(sig.get("copy_path") or {}) if isinstance(sig.get("copy_path"), dict) else {}
        if ex.get("ok"):
            path["ok"] = True
            path["excursion"] = ex
            sig["copy_path"] = path
            sig["path_excursion"] = ex
        legs = dict(sig.get("copy_round_legs") or {}) if isinstance(sig.get("copy_round_legs"), dict) else {}
        notional = None
        if isinstance(open_c, dict):
            txt = "\n".join(
                str(open_c.get(k) or "") for k in ("text", "raw_text")
            )
            notional = _parse_notional_usdt(txt)
            if notional:
                osig = open_c.get("signal") if isinstance(open_c.get("signal"), dict) else {}
                if not osig.get("notional_usdt"):
                    oc = dict(open_c)
                    osig2 = dict(osig)
                    osig2["notional_usdt"] = notional
                    oc["signal"] = osig2
                    db_upsert_card(oc)
        if notional:
            legs["open_notional_usdt"] = notional
        if legs:
            sig["copy_round_legs"] = legs
        card["signal"] = sig
        db_upsert_card(card)
        updated += 1

    print(
        f"写回 {updated} 张平仓卡 · 路径成功 {exc_ok} · 失败 {exc_fail}"
        + (f" · 失败原因 {fail_reasons}" if fail_reasons else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())