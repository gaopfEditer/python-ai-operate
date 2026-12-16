# coding=utf-8
"""平仓操作卡：附加币安 lead 持仓均价（avgCost），供 live-feed / 气泡价涨跌幅展示。"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from signals.binance_copy_trading.round_trips import _CLOSE, _symbol

logger = logging.getLogger(__name__)
ProgressCb = Optional[Callable[[str], None]]


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        try:
            cb(msg)
            return
        except Exception:
            pass
    logger.debug(msg)


def _positive_float(raw: Any) -> Optional[float]:
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _close_without_round_legs(rec: Dict[str, Any]) -> bool:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    act = str(rec.get("action_type") or sig.get("raw_action") or "")
    if act not in _CLOSE and "平" not in act:
        return False
    legs = sig.get("copy_round_legs") if isinstance(sig.get("copy_round_legs"), dict) else {}
    if legs.get("open_entry_px") is not None:
        return False
    st = sig.get("copy_settlement") if isinstance(sig.get("copy_settlement"), dict) else {}
    if st.get("status") == "settled":
        return False
    return True


def _position_side_token(rec: Dict[str, Any]) -> str:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    side = str(sig.get("direction") or "").strip().lower()
    if "空" in side or side == "short":
        return "SHORT"
    if "多" in side or side == "long":
        return "LONG"
    act = str(rec.get("action_type") or sig.get("raw_action") or "")
    if "空" in act:
        return "SHORT"
    if "多" in act:
        return "LONG"
    return ""


def _match_position_avg(
    positions: List[Dict[str, Any]],
    symbol: str,
    side: str,
) -> Optional[float]:
    sym = str(symbol or "").strip().upper()
    ps = str(side or "").strip().upper()
    if not sym:
        return None
    best: Optional[Tuple[int, float]] = None
    for row in positions:
        if not isinstance(row, dict):
            continue
        rsym = str(row.get("symbol") or row.get("contractSymbol") or "").strip().upper()
        if rsym and rsym != sym:
            continue
        rps = str(
            row.get("positionSide") or row.get("side") or row.get("holdSide") or ""
        ).strip().upper()
        if ps and rps and rps not in (ps, ps[:1]):
            if ps == "SHORT" and rps not in ("SHORT", "SELL"):
                continue
            if ps == "LONG" and rps not in ("LONG", "BUY"):
                continue
        avg = _positive_float(
            row.get("avgCost")
            or row.get("avg_cost")
            or row.get("entryPrice")
            or row.get("avgEntryPrice")
            or row.get("avgPrice")
        )
        if avg is None:
            continue
        try:
            updated = int(row.get("updateTime") or row.get("updatedAt") or row.get("ut") or 0)
        except (TypeError, ValueError):
            updated = 0
        if best is None or updated >= best[0]:
            best = (updated, avg)
    return best[1] if best else None


def attach_position_avg_to_close_records(
    lead: Dict[str, Any],
    records: List[Dict[str, Any]],
    *,
    progress: ProgressCb = None,
    fetch_positions: Any = None,
) -> int:
    """就地写入 signal.position_avg_entry_px；返回附加条数。"""
    if not records:
        return 0
    from signals.binance_copy_trading.bapi import (
        _lead_portfolio_id,
        _lead_referer,
        fetch_lead_position_rows,
    )

    pid = _lead_portfolio_id(lead)
    if not pid:
        return 0
    fetcher = fetch_positions or fetch_lead_position_rows
    try:
        positions = fetcher(pid, referer=_lead_referer(lead))
    except Exception as exc:
        _log(progress, f"  持仓均价跳过（{lead.get('name') or pid}）: {exc}")
        return 0
    if not positions:
        return 0
    touched = 0
    for rec in records:
        if not isinstance(rec, dict) or not _close_without_round_legs(rec):
            continue
        if str(rec.get("lead_id") or "") and str(rec.get("lead_id")) != str(lead.get("id") or ""):
            continue
        sym = _symbol(rec)
        side = _position_side_token(rec)
        avg = _match_position_avg(positions, sym, side)
        if avg is None:
            continue
        sig = dict(rec.get("signal") or {})
        if sig.get("position_avg_entry_px") is not None:
            continue
        sig["position_avg_entry_px"] = avg
        sig["position_avg_px_kind"] = "lead_position_avg_cost"
        rec["signal"] = sig
        touched += 1
    return touched


def attach_position_avg_for_leads(
    leads: List[Dict[str, Any]],
    records: List[Dict[str, Any]],
    *,
    progress: ProgressCb = None,
    fetch_positions: Any = None,
) -> int:
    total = 0
    for lead in leads:
        if not isinstance(lead, dict) or lead.get("virtual"):
            continue
        lid = str(lead.get("id") or "")
        bucket = [
            r
            for r in records
            if isinstance(r, dict) and str(r.get("lead_id") or "") in ("", lid)
        ]
        total += attach_position_avg_to_close_records(
            lead, bucket, progress=progress, fetch_positions=fetch_positions
        )
    return total