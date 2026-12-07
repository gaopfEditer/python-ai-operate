# coding=utf-8
"""币安带单：按币种配对开/平仓，生成回合统计。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from signals.binance_copy_trading.parse import symbol_usdt
from signals.binance_copy_trading.store import record_publish_dt

_OPEN = frozenset({"开多", "开空", "买入"})
_CLOSE = frozenset({"平多", "平空", "卖出"})


def _symbol(rec: Dict[str, Any]) -> str:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    coins = sig.get("coins") or []
    sym = str(sig.get("symbol_pair") or symbol_usdt(coins)).strip()
    if not sym and coins:
        sym = symbol_usdt(coins)
    return sym.upper()


def _side_from_open(action: str) -> str:
    a = str(action or "")
    if a == "买入" or "买入开" in a or a == "开多":
        return "long"
    if "空" in a:
        return "short"
    if "多" in a:
        return "long"
    return "unknown"


def _entry_px(rec: Dict[str, Any]) -> float:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    try:
        v = float(sig.get("entry") or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v <= 0 and sig.get("fill_avg_px") is not None:
        try:
            v = float(sig.get("fill_avg_px") or 0)
        except (TypeError, ValueError):
            v = 0.0
    if v <= 0:
        raw = rec.get("bapi_avg_price")
        try:
            v = float(raw or 0)
        except (TypeError, ValueError):
            v = 0.0
    return v if v > 0 else 0.0


def _order_ms(rec: Dict[str, Any]) -> int:
    raw = rec.get("bapi_order_time")
    try:
        n = int(raw)
        if n < 10_000_000_000:
            n *= 1000
        return n
    except (TypeError, ValueError):
        pass
    dt = record_publish_dt(rec)
    if dt is not None:
        return int(dt.timestamp() * 1000)
    return 0


def pair_round_trips(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    按 lead_id + symbol 用栈配对开/平。返回回合列表（每条对应一次完整开平）。
    """
    by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        act = str(rec.get("action_type") or "")
        sym = _symbol(rec)
        if not sym:
            continue
        lid = str(rec.get("lead_id") or "")
        key = (lid, sym)
        by_key.setdefault(key, []).append(rec)

    trips: List[Dict[str, Any]] = []
    for (lid, sym), rows in by_key.items():
        rows_sorted = sorted(rows, key=lambda r: (_order_ms(r), str(r.get("content_id") or "")))
        stack: List[Dict[str, Any]] = []
        for rec in rows_sorted:
            act = str(rec.get("action_type") or "")
            if act in _OPEN or ("开" in act and act not in _CLOSE):
                stack.append(rec)
                continue
            if act not in _CLOSE and "平" not in act:
                continue
            if not stack:
                continue
            op = stack.pop()
            open_side = _side_from_open(str(op.get("action_type") or ""))
            entry = _entry_px(op)
            exit_px = _entry_px(rec)
            entry_ms = _order_ms(op)
            exit_ms = _order_ms(rec)
            if entry <= 0 or exit_px <= 0 or not entry_ms or not exit_ms:
                continue
            if open_side == "long":
                pnl_pct = (exit_px - entry) / entry * 100.0
            elif open_side == "short":
                pnl_pct = (entry - exit_px) / entry * 100.0
            else:
                pnl_pct = 0.0
            try:
                pnl_usdt = float((rec.get("signal") or {}).get("notional_usdt") or 0) * (
                    pnl_pct / 100.0
                )
            except (TypeError, ValueError):
                pnl_usdt = 0.0
            trips.append(
                {
                    "lead_id": lid,
                    "kol_name": str(op.get("kol_name") or rec.get("kol_name") or ""),
                    "symbol": sym,
                    "side": open_side,
                    "entry_px": entry,
                    "exit_px": exit_px,
                    "entry_ms": entry_ms,
                    "exit_ms": exit_ms,
                    "actual_pnl_pct": round(pnl_pct, 4),
                    "actual_pnl_usdt_est": round(pnl_usdt, 4),
                    "open_content_id": str(op.get("content_id") or ""),
                    "close_content_id": str(rec.get("content_id") or ""),
                    "open_time_label": str(op.get("time_label") or ""),
                    "close_time_label": str(rec.get("time_label") or ""),
                    "open_record": op,
                    "close_record": rec,
                }
            )
    trips.sort(key=lambda t: int(t.get("exit_ms") or 0), reverse=True)
    return trips