# coding=utf-8
"""用 bapi order-history 为缺入场价的开仓记录回填成交均价。"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from signals.binance_copy_trading.parse import (
    is_open_copy_action,
    record_has_fill_entry,
    refresh_record_signal,
)

ProgressCb = Optional[Callable[[str], None]]


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _record_symbol(rec: Dict[str, Any]) -> str:
    sym = str(rec.get("bapi_symbol") or "").strip().upper()
    if sym:
        return sym
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    return str(sig.get("symbol_pair") or "").strip().upper()


def _order_match_keys(rec: Dict[str, Any]) -> List[Tuple]:
    lid = str(rec.get("lead_id") or "").strip()
    act = str(rec.get("action_type") or "").strip()
    sym = _record_symbol(rec)
    if not lid or not act or not sym:
        return []
    keys: List[Tuple] = []
    raw = rec.get("bapi_order_time")
    try:
        ms = int(raw)
        if ms < 10_000_000_000:
            ms *= 1000
        keys.append(("ms", lid, ms, act, sym))
    except (TypeError, ValueError):
        pass
    tl = str(rec.get("time_label") or "").strip()
    if tl:
        keys.append(("tl", lid, tl, act, sym))
    return keys


def apply_bapi_fills_to_records(
    targets: List[Dict[str, Any]],
    sources: List[Dict[str, Any]],
) -> int:
    """
    In-place: copy structured bapi fill fields from sources onto matching targets.
    Returns count patched.
    """
    index: Dict[Tuple, Dict[str, Any]] = {}
    for src in sources:
        if not isinstance(src, dict):
            continue
        avg = src.get("bapi_avg_price")
        try:
            if float(avg or 0) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        for key in _order_match_keys(src):
            index[key] = src

    patched = 0
    for tgt in targets:
        if not isinstance(tgt, dict):
            continue
        if record_has_fill_entry(tgt):
            continue
        if not is_open_copy_action(tgt):
            continue
        src = None
        for key in _order_match_keys(tgt):
            if key in index:
                src = index[key]
                break
        if not src:
            continue
        try:
            avg = float(src.get("bapi_avg_price") or 0)
        except (TypeError, ValueError):
            avg = 0.0
        if avg <= 0:
            continue
        tgt["bapi_avg_price"] = src.get("bapi_avg_price")
        tgt["bapi_executed_qty"] = src.get("bapi_executed_qty")
        if not tgt.get("bapi_symbol"):
            tgt["bapi_symbol"] = src.get("bapi_symbol")
        if not tgt.get("bapi_order_time") and src.get("bapi_order_time") is not None:
            tgt["bapi_order_time"] = src.get("bapi_order_time")
        refresh_record_signal(tgt)
        patched += 1
    return patched


def backfill_open_entries_from_bapi(
    records: List[Dict[str, Any]],
    leads: List[Dict[str, Any]],
    *,
    max_items: int = 80,
    debugger_url: str = "",
    progress: ProgressCb = None,
) -> int:
    """对仍缺 fill 的开仓记录按 lead 拉 bapi 并回填。"""
    by_lead: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if not is_open_copy_action(rec):
            continue
        if record_has_fill_entry(rec):
            continue
        lid = str(rec.get("lead_id") or "").strip()
        if lid:
            by_lead.setdefault(lid, []).append(rec)
    if not by_lead:
        return 0

    lead_by_id = {str(l.get("id") or "").strip(): l for l in leads if isinstance(l, dict)}
    from signals.binance_copy_trading.bapi import ensure_binance_session, fetch_lead_records_bapi

    if not ensure_binance_session(debugger_url=debugger_url, progress=progress):
        return 0

    total = 0
    for lid, rows in by_lead.items():
        lead = lead_by_id.get(lid)
        if not lead:
            continue
        _log(progress, f"  回填成交均价 · {lead.get('name') or lid}（缺价 {len(rows)} 条）…")
        try:
            bapi_rows = fetch_lead_records_bapi(
                lead,
                max_items=max(20, min(int(max_items), 200)),
                progress=progress,
            )
        except Exception as e:
            _log(progress, f"  回填 bapi 失败: {e}")
            continue
        n = apply_bapi_fills_to_records(rows, bapi_rows)
        if n:
            _log(progress, f"  已回填 {n} 条成交均价")
        total += n
    return total