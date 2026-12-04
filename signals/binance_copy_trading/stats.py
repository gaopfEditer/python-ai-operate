# coding=utf-8
"""币安带单回合汇总：开平仓配对后的胜率 / 盈亏。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from signals.backfill_range import resolve_backfill_since

_SUMMARY_RANGES = frozenset({"last_7d", "last_30d", "last_90d", "last_180d"})
_DEFAULT_SUMMARY_RANGE = "last_30d"


def normalize_summary_range(raw: object) -> str:
    key = str(raw or "").strip().lower()
    if key in _SUMMARY_RANGES:
        return key
    return _DEFAULT_SUMMARY_RANGE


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


def _shanghai_now(now: Optional[datetime] = None) -> datetime:
    from signals.tweet_log import BEIJING_TZ

    if now is None:
        return datetime.now(BEIJING_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=BEIJING_TZ)
    return now.astimezone(BEIJING_TZ)


def trip_close_dt(trip: Dict[str, Any], *, now: Optional[datetime] = None) -> Optional[datetime]:
    """用于时间窗筛选：优先真实时间戳，否则平仓标签，否则开仓标签。"""
    for key in ("exit_ms", "close_ms", "close_time_ts", "close_ts"):
        raw = trip.get(key)
        if raw is None or str(raw).strip() in ("", "0"):
            continue
        try:
            ms = int(raw)
        except (TypeError, ValueError):
            continue
        if ms > 0:
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    for key in ("close_time_iso", "close_time"):
        iso = str(trip.get(key) or "").strip()
        if not iso:
            continue
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except (TypeError, ValueError):
            pass
    from signals.binance_copy_trading.parse import parse_time_label

    ref = _shanghai_now(now)
    label = str(trip.get("close_time_label") or "").strip()
    if not label:
        label = str(trip.get("open_time_label") or "").strip()
    if not label:
        return None
    return parse_time_label(label, now=ref)


def filter_trips_in_range(
    trips: List[Dict[str, Any]],
    since: datetime,
    *,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    rows = [t for t in (trips or []) if isinstance(t, dict)]
    out: List[Dict[str, Any]] = []
    for t in rows:
        dt = trip_close_dt(t, now=now)
        if dt is None:
            continue
        if dt >= since:
            out.append(t)
    return out


def summary_from_state(
    state: Optional[Dict[str, Any]],
    *,
    range_key: str = _DEFAULT_SUMMARY_RANGE,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    st = state if isinstance(state, dict) else {}
    blob = st.get("backfill_round_trips") if isinstance(st.get("backfill_round_trips"), dict) else {}
    by_lead = blob.get("by_lead") if isinstance(blob.get("by_lead"), dict) else {}
    rk = normalize_summary_range(range_key)
    ref = _shanghai_now(now)
    since, _ = resolve_backfill_since(rk, now=ref)
    all_trips: List[Dict[str, Any]] = []
    by_kol: Dict[str, Any] = {}
    for lid, trips in by_lead.items():
        if not isinstance(trips, list):
            continue
        filtered = filter_trips_in_range(trips, since, now=ref)
        all_trips.extend(filtered)
        by_kol[str(lid)] = summarize_round_trips(filtered)
    overall = summarize_round_trips(all_trips)
    return {
        "range": rk,
        "updated_at": blob.get("updated_at") or "",
        "overall": overall,
        "by_lead": by_kol,
    }