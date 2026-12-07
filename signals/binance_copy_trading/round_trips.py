# coding=utf-8
"""币安带单：按币种配对开/平仓，生成回合统计。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from signals.binance_copy_trading.parse import symbol_usdt
from signals.binance_copy_trading.store import record_publish_dt

_OPEN = frozenset({"开多", "开空", "买入", "新开仓"})
_CLOSE = frozenset({"平多", "平空", "卖出", "减仓"})
_MONITOR_OPEN = frozenset({"加仓", "新开仓"})
_MONITOR_CLOSE = frozenset({"减仓"})


def _signal_dir(rec: Dict[str, Any]) -> str:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    return str(sig.get("direction") or "").strip().lower()


def normalize_pair_action(rec: Dict[str, Any]) -> str:
    """币安 bapi 开平 + Telegram 监控群「加仓/减仓」统一成可配对动作。"""
    act = str(rec.get("action_type") or "").strip()
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    if not act:
        act = str(sig.get("raw_action") or "").strip()
    if act in _MONITOR_OPEN:
        return "开空" if _signal_dir(rec) == "short" else "开多"
    if act in _MONITOR_CLOSE:
        return "平空" if _signal_dir(rec) == "short" else "平多"
    return act


def _is_open_action(act: str) -> bool:
    return act in _OPEN or ("开" in act and act not in _CLOSE)


def _is_close_action(act: str) -> bool:
    return act in _CLOSE or "平" in act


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
        return float(sig.get("entry") or 0)
    except (TypeError, ValueError):
        return 0.0


def _exit_px(rec: Dict[str, Any]) -> float:
    sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
    try:
        v = float(sig.get("exit") or 0)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    return _entry_px(rec)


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
        act = normalize_pair_action(rec)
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
            act = normalize_pair_action(rec)
            if _is_open_action(act):
                stack.append(rec)
                continue
            if not _is_close_action(act):
                continue
            if not stack:
                continue
            op = stack.pop()
            open_side = _side_from_open(normalize_pair_action(op))
            entry = _entry_px(op) or _entry_px(rec)
            exit_px = _exit_px(rec) or entry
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