# coding=utf-8
"""币安带单回合汇总：开平仓配对后的胜率 / 盈亏。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def summarize_round_trips(
    trips: List[Dict[str, Any]],
    *,
    margin_u: float = 5.0,
) -> Dict[str, Any]:
    rows = [t for t in (trips or []) if isinstance(t, dict)]
    if not rows:
        return {
            "trip_count": 0,
            "wins": 0,
            "losses": 0,
            "breakeven": 0,
            "win_rate_pct": 0.0,
            "sum_actual_r": 0.0,
            "sum_net_u": 0.0,
            "avg_actual_r": 0.0,
        }
    wins = losses = breakeven = 0
    sum_r = 0.0
    sum_u = 0.0
    for t in rows:
        ps = t.get("path_stats") if isinstance(t.get("path_stats"), dict) else {}
        r = ps.get("actual_r")
        if r is None and t.get("actual_r") is not None:
            try:
                r = float(t.get("actual_r"))
            except (TypeError, ValueError):
                r = None
        if r is None:
            try:
                r = float(t.get("actual_pnl_pct") or 0) / 1.0
            except (TypeError, ValueError):
                r = 0.0
        else:
            r = float(r)
        sum_r += r
        nu = ps.get("net_u_5margin")
        if nu is None:
            for key in ("net_u_5", "net_u_5margin"):
                if t.get(key) is not None:
                    try:
                        nu = float(t.get(key))
                        break
                    except (TypeError, ValueError):
                        pass
        if nu is None:
            nu = round(r * margin_u - 0.35, 2)
        else:
            nu = float(nu)
        sum_u += nu
        if r > 0.01:
            wins += 1
        elif r < -0.01:
            losses += 1
        else:
            breakeven += 1
    n = len(rows)
    return {
        "trip_count": n,
        "wins": wins,
        "losses": losses,
        "breakeven": breakeven,
        "win_rate_pct": round(100.0 * wins / n, 2) if n else 0.0,
        "sum_actual_r": round(sum_r, 4),
        "sum_net_u": round(sum_u, 2),
        "avg_actual_r": round(sum_r / n, 4) if n else 0.0,
    }


def summary_from_state(state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    st = state if isinstance(state, dict) else {}
    blob = st.get("backfill_round_trips") if isinstance(st.get("backfill_round_trips"), dict) else {}
    by_lead = blob.get("by_lead") if isinstance(blob.get("by_lead"), dict) else {}
    all_trips: List[Dict[str, Any]] = []
    by_kol: Dict[str, Any] = {}
    for lid, trips in by_lead.items():
        if not isinstance(trips, list):
            continue
        all_trips.extend(trips)
        by_kol[str(lid)] = summarize_round_trips(trips)
    overall = summarize_round_trips(all_trips)
    return {
        "range": blob.get("range") or "",
        "updated_at": blob.get("updated_at") or "",
        "overall": overall,
        "by_lead": by_kol,
    }