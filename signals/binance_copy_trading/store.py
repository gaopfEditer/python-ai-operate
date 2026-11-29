# coding=utf-8
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from signals.backfill_range import BACKFILL_RANGE_LABELS, resolve_backfill_since
from signals.binance_copy_trading.parse import lead_id_from_url, parse_time_label

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config" / "binance_copy_trading_signals.yaml"
STATE_PATH = PROJECT_ROOT / "output" / "signals" / "binance_copy_trading_state.json"
_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_config() -> Dict[str, Any]:
    return {
        "debugger_url": "127.0.0.1:9223",
        "backfill_range": "last_7d",
        "cutoff_hours": 24,
        "max_records_per_lead": 50,
        "scroll_rounds": 12,
        "cycle_enabled": True,
        "cycle_min_minutes": 5,
        "cycle_max_minutes": 15,
        "first_crawl_hours": 24,
        "cycle_cutoff_hours": 24,
        "persist_cards": False,
        "push_enabled": False,
        "use_order_api": True,
        "backfill_max_records_per_lead": 400,
        "last_crawl_at": "",
        "leads": [],
    }


def load_config() -> Dict[str, Any]:
    with _LOCK:
        if not CONFIG_PATH.is_file():
            return default_config()
        try:
            raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            return default_config()
    cfg = default_config()
    if isinstance(raw, dict):
        cfg.update({k: raw[k] for k in cfg if k in raw})
        for extra in ("cycle_enabled", "last_crawl_at", "leads"):
            if extra in raw:
                cfg[extra] = raw[extra]
    return cfg


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    payload = default_config()
    payload.update(cfg or {})
    norm: List[Dict[str, Any]] = []
    for lead in payload.get("leads") or []:
        if not isinstance(lead, dict):
            continue
        lid = str(lead.get("id") or lead_id_from_url(str(lead.get("url") or ""))).strip()
        url = str(lead.get("url") or "").strip()
        if not lid and url:
            lid = lead_id_from_url(url)
        if not url and lid:
            url = f"https://www.binance.com/zh-CN/copy-trading/lead-details/{lid}"
        if not lid:
            continue
        name = str(lead.get("name") or lead.get("kolName") or lid).strip()
        norm.append(
            {
                "id": lid,
                "name": name,
                "tip1": str(lead.get("tip1") or "").strip(),
                "url": url,
                "enabled": bool(lead.get("enabled", True)),
            }
        )
    payload["leads"] = norm
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return payload


def _empty_state() -> Dict[str, Any]:
    return {
        "seen_content_ids": [],
        "last_records": [],
        "last_run_at": "",
        "updated_at": "",
    }


def load_state() -> Dict[str, Any]:
    with _LOCK:
        if not STATE_PATH.is_file():
            return _empty_state()
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            return _empty_state()
    if not isinstance(raw, dict):
        return _empty_state()
    return raw


def save_state(st: Dict[str, Any]) -> None:
    payload = dict(st or {})
    payload["updated_at"] = _now_iso()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def enabled_leads(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    cfg = cfg or load_config()
    out: List[Dict[str, Any]] = []
    for lead in cfg.get("leads") or []:
        if isinstance(lead, dict) and lead.get("enabled") is not False:
            out.append(dict(lead))
    return out


def record_publish_dt(record: Dict[str, Any]) -> Optional[datetime]:
    iso = str(record.get("published_iso") or "").strip()
    if iso:
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            pass
    return parse_time_label(str(record.get("time_label") or ""))


def filter_records_by_hours(
    records: List[Dict[str, Any]], hours: float
) -> List[Dict[str, Any]]:
    floor = datetime.now(timezone.utc) - timedelta(hours=float(hours))
    out: List[Dict[str, Any]] = []
    for row in records:
        dt = record_publish_dt(row)
        if dt is None or dt >= floor:
            out.append(row)
    return out


def filter_records_by_range(
    records: List[Dict[str, Any]], backfill_range: str
) -> List[Dict[str, Any]]:
    since, _ = resolve_backfill_since(str(backfill_range or "last_7d"))
    if since is None:
        return list(records)
    out: List[Dict[str, Any]] = []
    for row in records:
        dt = record_publish_dt(row)
        if dt is None or dt >= since:
            out.append(row)
    return out


def range_label(backfill_range: str) -> str:
    return BACKFILL_RANGE_LABELS.get(backfill_range, backfill_range)