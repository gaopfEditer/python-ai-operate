# coding=utf-8
"""带单回合：开仓→平仓区间内 K 线最大有利/不利波动与平仓准确度（不含合成止盈止损）。"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from signals.binance_copy_trading.path_pnl import fetch_klines

FetchKlines = Callable[[str, int, int], List]


def _is_long(side: str) -> bool:
    return str(side or "").strip().lower() == "long"


def pnl_pct_from_entry(*, side: str, entry: float, px: float) -> float:
    if entry <= 0 or px <= 0:
        return 0.0
    if _is_long(side):
        return (px - entry) / entry * 100.0
    return (entry - px) / entry * 100.0


def excursion_from_klines(
    trip: Dict[str, Any],
    kl: List,
    *,
    entry_ms: int,
    exit_ms: int,
) -> Dict[str, Any]:
    side = str(trip.get("side") or "long")
    entry = float(trip.get("entry_px") or 0)
    exit_px = float(trip.get("exit_px") or 0)
    sym = str(trip.get("symbol") or "")
    if entry <= 0 or exit_px <= 0 or not kl:
        return {"ok": False, "reason": "no_data"}

    mfe_pct = float("-inf")
    mae_pct = float("inf")
    peak_px = entry
    trough_px = entry
    bars_used = 0

    for bar in kl:
        ts = int(bar[0])
        if ts < entry_ms:
            continue
        if ts > exit_ms:
            break
        bars_used += 1
        hi, lo = float(bar[2]), float(bar[3])
        if hi > peak_px:
            peak_px = hi
        if lo < trough_px:
            trough_px = lo
        for px in (hi, lo):
            p = pnl_pct_from_entry(side=side, entry=entry, px=px)
            if p > mfe_pct:
                mfe_pct = p
            if p < mae_pct:
                mae_pct = p

    if bars_used < 1:
        return {"ok": False, "reason": "no_bars_in_window"}

    if mfe_pct == float("-inf"):
        mfe_pct = 0.0
    if mae_pct == float("inf"):
        mae_pct = 0.0

    exit_pct = pnl_pct_from_entry(side=side, entry=entry, px=exit_px)
    planned = trip.get("actual_pnl_pct")
    try:
        planned_f = float(planned) if planned is not None else None
    except (TypeError, ValueError):
        planned_f = None
    if planned_f is not None:
        exit_pct = planned_f

    giveback_pct = round(max(0.0, mfe_pct - exit_pct), 4) if mfe_pct > exit_pct else 0.0
    capture = None
    if mfe_pct > 0.05:
        capture = round(min(1.5, max(-1.0, exit_pct / mfe_pct)), 4)

    peak_dev = pnl_pct_from_entry(side=side, entry=entry, px=peak_px)
    trough_dev = pnl_pct_from_entry(side=side, entry=entry, px=trough_px)

    exit_vs_peak = round(exit_pct - peak_dev, 4)
    exit_vs_trough = round(exit_pct - trough_dev, 4)

    # 准确度：盈利单看捕获比；亏损单看是否在最差前就砍仓
    accurate = None
    if exit_pct > 0.1:
        accurate = capture is not None and capture >= 0.55 and mae_pct > -3.0
    elif exit_pct < -0.1:
        accurate = mae_pct <= exit_pct + 0.5  # 未比路径最差更差太多
    else:
        accurate = abs(mae_pct) < 1.0 and abs(mfe_pct) < 1.0

    return {
        "ok": True,
        "symbol": sym,
        "side": side,
        "entry_px": entry,
        "exit_px": exit_px,
        "entry_ms": entry_ms,
        "exit_ms": exit_ms,
        "bars_5m": bars_used,
        "mfe_pct": round(mfe_pct, 4),
        "mae_pct": round(mae_pct, 4),
        "exit_pnl_pct": round(exit_pct, 4),
        "giveback_pct": giveback_pct,
        "capture_ratio": capture,
        "peak_px": round(peak_px, 8),
        "trough_px": round(trough_px, 8),
        "peak_pnl_pct": round(peak_dev, 4),
        "trough_pnl_pct": round(trough_dev, 4),
        "exit_vs_peak_pct": exit_vs_peak,
        "exit_vs_trough_pct": exit_vs_trough,
        "accurate_exit_heuristic": accurate,
    }


def excursion_for_trip(
    trip: Dict[str, Any],
    *,
    fetch: FetchKlines = fetch_klines,
) -> Dict[str, Any]:
    entry = float(trip.get("entry_px") or 0)
    exit_px = float(trip.get("exit_px") or 0)
    entry_ms = int(trip.get("entry_ms") or 0)
    exit_ms = int(trip.get("exit_ms") or 0)
    sym = str(trip.get("symbol") or "BTCUSDT")
    if entry <= 0 or exit_px <= 0 or not entry_ms or not exit_ms:
        return {"ok": False, "reason": "bad_trip_times"}
    try:
        kl = fetch(sym, entry_ms - 120_000, exit_ms + 300_000)
    except Exception as e:
        return {"ok": False, "reason": f"kline_fail:{e}"}
    return excursion_from_klines(trip, kl, entry_ms=entry_ms, exit_ms=exit_ms)


def attach_excursion_to_trips(
    trips: List[Dict[str, Any]],
    *,
    progress=None,
    fetch: FetchKlines = fetch_klines,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i, trip in enumerate(trips, 1):
        if progress and i % 5 == 0:
            progress(f"路径波动 {i}/{len(trips)}…")
        ex = excursion_for_trip(trip, fetch=fetch)
        merged = dict(trip)
        merged["path_excursion"] = ex
        ps = merged.get("path_stats")
        if isinstance(ps, dict):
            ps = dict(ps)
        else:
            ps = {}
        if ex.get("ok"):
            ps["excursion"] = ex
        merged["path_stats"] = ps
        out.append(merged)
    return out


def summarize_excursion_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [r for r in rows if isinstance(r, dict) and r.get("ok")]
    if not ok:
        return {"count": 0}
    wins = [r for r in ok if float(r.get("exit_pnl_pct") or 0) > 0.1]
    losses = [r for r in ok if float(r.get("exit_pnl_pct") or 0) < -0.1]
    acc = [r for r in ok if r.get("accurate_exit_heuristic") is True]

    def _avg(key: str, subset: List[Dict[str, Any]]) -> Optional[float]:
        vals = [float(r[key]) for r in subset if r.get(key) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    return {
        "count": len(ok),
        "wins": len(wins),
        "losses": len(losses),
        "accuracy_heuristic_rate": round(len(acc) / len(ok) * 100, 2) if ok else None,
        "avg_mfe_pct": _avg("mfe_pct", ok),
        "avg_mae_pct": _avg("mae_pct", ok),
        "avg_exit_pnl_pct": _avg("exit_pnl_pct", ok),
        "avg_giveback_pct": _avg("giveback_pct", wins),
        "avg_capture_ratio": _avg("capture_ratio", wins),
    }


def build_lead_excursion_report(
    trips: List[Dict[str, Any]],
    *,
    from_exit_ms: Optional[int] = None,
    to_exit_ms: Optional[int] = None,
    lead_id: str = "",
    fetch: FetchKlines = fetch_klines,
) -> Dict[str, Any]:
    filtered: List[Dict[str, Any]] = []
    for t in trips:
        if not isinstance(t, dict):
            continue
        if lead_id and str(t.get("lead_id") or "") != lead_id:
            continue
        ex_ms = int(t.get("exit_ms") or 0)
        if from_exit_ms and ex_ms < from_exit_ms:
            continue
        if to_exit_ms and ex_ms > to_exit_ms:
            continue
        filtered.append(t)

    enriched = attach_excursion_to_trips(filtered, fetch=fetch)
    rows = [t.get("path_excursion") for t in enriched if isinstance(t.get("path_excursion"), dict)]
    summary = summarize_excursion_rows(rows)
    detail: List[Dict[str, Any]] = []
    for t in enriched:
        ex = t.get("path_excursion") if isinstance(t.get("path_excursion"), dict) else {}
        if not ex.get("ok"):
            continue
        detail.append(
            {
                "symbol": t.get("symbol"),
                "side": t.get("side"),
                "open_time_label": t.get("open_time_label"),
                "close_time_label": t.get("close_time_label"),
                "open_content_id": t.get("open_content_id"),
                "close_content_id": t.get("close_content_id"),
                **{k: ex.get(k) for k in (
                    "mfe_pct",
                    "mae_pct",
                    "exit_pnl_pct",
                    "giveback_pct",
                    "capture_ratio",
                    "peak_pnl_pct",
                    "trough_pnl_pct",
                    "exit_vs_peak_pct",
                    "exit_vs_trough_pct",
                    "accurate_exit_heuristic",
                )},
            }
        )
    return {
        "lead_id": lead_id,
        "trip_count": len(filtered),
        "ok_count": summary.get("count", 0),
        "summary": summary,
        "trips": detail,
    }