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


def record_content_id(lead_id: str, record: Dict[str, Any]) -> str:
    raw = "|".join(
        [
            str(lead_id),
            str(record.get("time_label") or ""),
            str(record.get("action_type") or ""),
            str(record.get("body") or "")[:160],
        ]
    )
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:20]


def _normalize_notional(raw: str) -> str:
    text = str(raw or "").replace(",", "").strip()
    return text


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
    avg_m = _AVG_PRICE_RE.search(body)
    entry = avg_m.group(1) if avg_m else ""
    notional_m = _NOTIONAL_RE.search(body)
    notional = _normalize_notional(notional_m.group(1) if notional_m else "")
    sym = symbol_usdt(coins)
    return {
        "coins": coins,
        "direction": direction,
        "entry": entry,
        "entries": [entry] if entry else [],
        "notional_usdt": notional,
        "symbol_pair": sym,
        "provider": "heuristic",
        "confidence": 0.85 if coins and direction in ("long", "short") else 0.3,
        "raw_action": action,
        "summary": "",
    }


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
    row["signal"] = record_to_signal(row)
    blurb = format_copy_trade_blurb(row)
    row["display_blurb"] = blurb
    if isinstance(row.get("signal"), dict):
        row["signal"]["summary"] = blurb
    dt = parse_time_label(str(row.get("time_label") or ""))
    if dt is not None:
        row["published_iso"] = dt.astimezone().isoformat(timespec="seconds")
    return row