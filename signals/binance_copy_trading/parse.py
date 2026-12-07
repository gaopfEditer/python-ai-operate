# coding=utf-8
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from signals.labels import normalize_direction

_TIME_RE = re.compile(
    r"^(\d{1,2})-(\d{1,2}),\s*(\d{1,2}):(\d{2}):(\d{2})$"
)
_COIN_USDT_RE = re.compile(
    r"([A-Z][A-Z0-9]{1,20})USDT(?:永续|perpetual)?",
    re.I,
)
_AVG_PRICE_RE = re.compile(r"均价[^\d]*([\d.]+)\s*USDT", re.I)
_NOTIONAL_RE = re.compile(r"总价值为\s*([\d.,]+)\s*USDT", re.I)


def lead_id_from_url(url: str) -> str:
    m = re.search(r"/lead-details/(\d+)", url or "")
    return m.group(1) if m else ""


def parse_time_label(label: str, *, now: Optional[datetime] = None) -> Optional[datetime]:
    text = str(label or "").strip()
    m = _TIME_RE.match(text)
    if not m:
        return None
    now = now or datetime.now(timezone.utc)
    local = now.astimezone()
    year = local.year
    month, day = int(m.group(1)), int(m.group(2))
    hour, minute, sec = int(m.group(3)), int(m.group(4)), int(m.group(5))
    try:
        dt = datetime(year, month, day, hour, minute, sec, tzinfo=local.tzinfo)
    except ValueError:
        return None
    if dt > local + timedelta(days=2):
        try:
            dt = datetime(year - 1, month, day, hour, minute, sec, tzinfo=local.tzinfo)
        except ValueError:
            return None
    return dt.astimezone(timezone.utc)


def action_to_direction(action: str) -> str:
    text = str(action or "").replace(" ", "")
    if "开多" in text or "买入开多" in text:
        return "long"
    if "开空" in text or "卖出开空" in text:
        return "short"
    if "平多" in text:
        return "long"
    if "平空" in text:
        return "short"
    if text == "买入":
        return "long"
    if text == "卖出":
        return "long"
    return "unknown"


def extract_coins(body: str) -> List[str]:
    coins: List[str] = []
    seen: set = set()
    for m in _COIN_USDT_RE.finditer(body or ""):
        sym = m.group(1).upper()
        if sym in seen:
            continue
        seen.add(sym)
        coins.append(sym)
    return coins


def _record_symbol_key(record: Dict[str, Any]) -> str:
    sym = str(record.get("bapi_symbol") or "").strip().upper()
    if sym:
        return sym
    body = str(record.get("body") or "")
    action = str(record.get("action_type") or "")
    coins = extract_coins(body + " " + action)
    return symbol_usdt(coins).upper()


def _bapi_order_ms(record: Dict[str, Any]) -> Optional[int]:
    raw = record.get("bapi_order_time")
    try:
        n = int(raw)
        if n < 10_000_000_000:
            n *= 1000
        return n
    except (TypeError, ValueError):
        return None


def _record_time_ms_for_id(record: Dict[str, Any]) -> Optional[int]:
    ms = _bapi_order_ms(record)
    if ms is not None:
        return ms
    dt = parse_time_label(str(record.get("time_label") or ""))
    if dt is not None:
        return int(dt.timestamp() * 1000)
    return None


def record_content_id(lead_id: str, record: Dict[str, Any]) -> str:
    """Stable id: lead + order time ms + action + symbol — not body text."""
    sym = _record_symbol_key(record)
    act = str(record.get("action_type") or "").strip()
    ms = _record_time_ms_for_id(record)
    if ms is not None:
        raw = f"{lead_id}|{ms}|{act}|{sym}"
    else:
        raw = "|".join(
            [
                str(lead_id),
                str(record.get("time_label") or "").strip(),
                act,
                sym,
            ]
        )
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:20]


def record_content_id_legacy(lead_id: str, record: Dict[str, Any]) -> str:
    """Pre-fix id (body prefix); used to merge into existing SQLite cards."""
    raw = "|".join(
        [
            str(lead_id),
            str(record.get("time_label") or ""),
            str(record.get("action_type") or ""),
            str(record.get("body") or "")[:160],
        ]
    )
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:20]


def record_content_id_candidates(lead_id: str, record: Dict[str, Any]) -> List[str]:
    primary = record_content_id(lead_id, record)
    legacy = record_content_id_legacy(lead_id, record)
    if legacy == primary:
        return [primary]
    return [primary, legacy]


def _normalize_notional(raw: str) -> str:
    text = str(raw or "").replace(",", "").strip()
    return text


def _positive_float(val: Any) -> Optional[float]:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n


def _format_entry_px(val: float) -> str:
    text = f"{val:.10g}"
    return text


def structured_fill_from_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """
    Real fill average/qty from BAPI fields or body 「均价」.
    Never treats 0 or missing as a fill.
    """
    body = str(record.get("body") or "")
    avg = _positive_float(record.get("bapi_avg_price"))
    qty_raw = record.get("bapi_executed_qty")
    qty: Optional[float] = None
    try:
        if qty_raw is not None and str(qty_raw).strip() != "":
            q = float(qty_raw)
            if q > 0:
                qty = q
    except (TypeError, ValueError):
        qty = None
    kind = ""
    if avg is None:
        m = _AVG_PRICE_RE.search(body)
        if m:
            avg = _positive_float(m.group(1))
    if avg is not None:
        kind = "fill_avg"
    entry = _format_entry_px(avg) if avg is not None else ""
    entries: List[str] = [entry] if entry else []
    notional = ""
    if avg is not None and qty is not None:
        notional = _normalize_notional(f"{avg * qty:.8g}")
    if not notional:
        notional_m = _NOTIONAL_RE.search(body)
        notional = _normalize_notional(notional_m.group(1) if notional_m else "")
    out: Dict[str, Any] = {
        "entry": entry,
        "entries": entries,
        "notional_usdt": notional,
    }
    if kind:
        out["entry_px_kind"] = kind
    if avg is not None:
        out["fill_avg_px"] = avg
    if qty is not None:
        out["fill_executed_qty"] = qty
    return out


def record_has_fill_entry(record: Dict[str, Any]) -> bool:
    sig = record.get("signal") if isinstance(record.get("signal"), dict) else {}
    if str(sig.get("entry") or "").strip():
        return True
    fill = structured_fill_from_record(record)
    return bool(str(fill.get("entry") or "").strip())


def is_open_copy_action(record: Dict[str, Any]) -> bool:
    act = str(record.get("action_type") or "").strip()
    if act in ("开多", "开空", "买入"):
        return True
    return "开" in act and act not in ("平多", "平空", "卖出")


def symbol_usdt(coins: List[str]) -> str:
    if not coins:
        return ""
    base = str(coins[0]).upper().strip()
    if base.endswith("USDT"):
        return base
    return f"{base}USDT"


def record_to_signal(record: Dict[str, Any]) -> Dict[str, Any]:
    body = str(record.get("body") or "")
    action = str(record.get("action_type") or "")
    direction = normalize_direction(action_to_direction(action))
    coins = extract_coins(body + " " + action)
    fill = structured_fill_from_record(record)
    entry = str(fill.get("entry") or "")
    notional = str(fill.get("notional_usdt") or "")
    sym = symbol_usdt(coins) or _record_symbol_key(record)
    sig: Dict[str, Any] = {
        "coins": coins,
        "direction": direction,
        "entry": entry,
        "entries": list(fill.get("entries") or ([] if not entry else [entry])),
        "notional_usdt": notional,
        "symbol_pair": sym,
        "provider": "heuristic",
        "confidence": 0.85 if coins and direction in ("long", "short") else 0.3,
        "raw_action": action,
        "summary": "",
    }
    if fill.get("entry_px_kind"):
        sig["entry_px_kind"] = fill["entry_px_kind"]
    if fill.get("fill_avg_px") is not None:
        sig["fill_avg_px"] = fill["fill_avg_px"]
    if fill.get("fill_executed_qty") is not None:
        sig["fill_executed_qty"] = fill["fill_executed_qty"]
    return sig


def refresh_record_signal(record: Dict[str, Any]) -> None:
    """Recompute signal + blurb after bapi fill backfill."""
    row = record
    row["signal"] = record_to_signal(row)
    blurb = format_copy_trade_blurb(row)
    row["display_blurb"] = blurb
    if isinstance(row.get("signal"), dict):
        row["signal"]["summary"] = blurb


def format_copy_trade_blurb(record: Dict[str, Any]) -> str:
    """控制台 / Cards API 展示：📈 COINUSDT 做多 + 入场 + 开单价值。"""
    from signals.labels import direction_cn

    sig = record.get("signal") if isinstance(record.get("signal"), dict) else None
    if not sig:
        sig = record_to_signal(record)
        record = {**record, "signal": sig}
    direction = direction_cn(str(sig.get("direction") or ""))
    sym = str(sig.get("symbol_pair") or symbol_usdt(sig.get("coins") or [])).strip() or "—"
    if direction == "做多":
        head = f"📈 {sym} {direction}"
    elif direction == "做空":
        head = f"📉 {sym} {direction}"
    else:
        head = f"📌 {sym} {direction or '未知'}"
    entry = str(sig.get("entry") or "").strip()
    if entry:
        entry_line = f"入场：{entry} USDT"
    else:
        entry_line = "入场：市价"
    notional = str(sig.get("notional_usdt") or "").strip()
    value_line = f"开单价值：{notional} USDT" if notional else "开单价值："
    blurb = "\n".join([head, entry_line, value_line])
    sig = dict(sig)
    sig["summary"] = blurb
    return blurb


def enrich_record(lead: Dict[str, Any], raw: Dict[str, Any]) -> Dict[str, Any]:
    lead_id = str(lead.get("id") or lead_id_from_url(str(lead.get("url") or ""))).strip()
    row = dict(raw or {})
    row["lead_id"] = lead_id
    row["kol_name"] = str(lead.get("name") or lead.get("kolName") or lead_id).strip()
    from signals.binance_copy_trading.store import lead_bool_flag

    row["favorite"] = lead_bool_flag(lead.get("favorite"))
    row["autotrade"] = lead_bool_flag(lead.get("autotrade"))
    row["tip1"] = str(lead.get("tip1") or "").strip()
    row["url"] = str(lead.get("url") or "").strip()
    row["raw_body"] = str(row.get("body") or "").strip()
    if row.get("bapi_order_time") is not None:
        row["bapi_order_time"] = row.get("bapi_order_time")
    row["content_id"] = record_content_id(lead_id, row)
    row["legacy_content_id"] = record_content_id_legacy(lead_id, row)
    row["signal"] = record_to_signal(row)
    blurb = format_copy_trade_blurb(row)
    row["display_blurb"] = blurb
    if isinstance(row.get("signal"), dict):
        row["signal"]["summary"] = blurb
    dt = parse_time_label(str(row.get("time_label") or ""))
    if dt is not None:
        row["published_iso"] = dt.astimezone().isoformat(timespec="seconds")
    return row