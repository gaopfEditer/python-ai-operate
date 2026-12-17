# coding=utf-8
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from signals.backfill_range import BACKFILL_RANGE_LABELS, resolve_backfill_since
from signals.binance_copy_trading.parse import lead_id_from_url, parse_time_label
from utils.thread_locks import LockTimeoutError, lock_timeout

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config" / "binance_copy_trading_signals.yaml"
STATE_PATH = PROJECT_ROOT / "output" / "signals" / "binance_copy_trading_state.json"
_LOCK = threading.RLock()
DEFAULT_LOCK_WAIT_SEC = float(os.environ.get("BCT_STORE_LOCK_TIMEOUT_SEC", "3") or 3)


class StoreBusyError(LockTimeoutError):
    """带单配置/状态文件锁等待超时。"""


def lead_bool_flag(value: Any) -> bool:
    """YAML / API 布尔：缺省为 False。"""
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return bool(value)


def normalize_lead_entry(lead: Dict[str, Any]) -> Dict[str, Any]:
    virtual = lead_bool_flag(lead.get("virtual"))
    lid = str(lead.get("id") or lead_id_from_url(str(lead.get("url") or ""))).strip()
    url = str(lead.get("url") or "").strip()
    if not lid and url:
        lid = lead_id_from_url(url)
    if not virtual and not url and lid:
        url = f"https://www.binance.com/zh-CN/copy-trading/lead-details/{lid}"
    name = str(lead.get("name") or lead.get("kolName") or lid).strip()
    favorite = lead_bool_flag(lead.get("favorite"))
    autotrade = lead_bool_flag(lead.get("autotrade"))
    out: Dict[str, Any] = {
        "id": lid,
        "name": name,
        "tip1": str(lead.get("tip1") or "").strip(),
        "url": url,
        "enabled": bool(lead.get("enabled", True)),
        "favorite": favorite,
        "autotrade": autotrade,
    }
    if virtual:
        out["virtual"] = True
    tg = str(lead.get("telegram_chat_id") or "").strip()
    if tg:
        out["telegram_chat_id"] = tg
    return out


def find_lead_by_id(cfg: Dict[str, Any], lead_id: str) -> Optional[Dict[str, Any]]:
    want = str(lead_id or "").strip()
    if not want:
        return None
    for lead in cfg.get("leads") or []:
        if not isinstance(lead, dict):
            continue
        if str(lead.get("id") or "").strip() == want:
            return lead
    return None


def enrich_copy_lead_meta(
    card: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """给带单卡片附上 lead 元数据（id / name / favorite / autotrade）。"""
    sm = str(card.get("source_mode") or "")
    modes = [str(x or "") for x in (card.get("source_modes") or [])]
    lid = str(card.get("list_id") or "")
    if sm != "binance_copy_trading" and "binance_copy_trading" not in modes:
        if not lid.startswith("binance:copy:"):
            return card
    out = dict(card)
    lead_id = str(out.get("copy_lead_id") or out.get("lead_id") or "").strip()
    if not lead_id and lid.startswith("binance:copy:"):
        lead_id = lid.split(":", 2)[-1].strip()
    if not lead_id:
        uh = str(out.get("user_handle") or "").strip()
        if uh.startswith("copy-"):
            lead_id = uh[5:].strip()
    cfg = cfg or load_config()
    lead = find_lead_by_id(cfg, lead_id) if lead_id else None
    favorite = lead_bool_flag(lead.get("favorite")) if lead else lead_bool_flag(out.get("favorite"))
    autotrade = lead_bool_flag(lead.get("autotrade")) if lead else lead_bool_flag(out.get("autotrade"))
    if lead_id:
        out["copy_lead_id"] = lead_id
        out["lead_id"] = lead_id
    if lead:
        name = str(lead.get("name") or lead_id or "").strip()
        if name:
            out["copy_lead_name"] = name
    out["favorite"] = favorite
    out["autotrade"] = autotrade
    ch = out.get("channel") if isinstance(out.get("channel"), dict) else {}
    ch = dict(ch)
    ch["favorite"] = favorite
    ch["autotrade"] = autotrade
    if lead_id:
        ch["copyLeadId"] = lead_id
    out["channel"] = ch
    return out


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


def _read_config_file() -> Any:
    if not CONFIG_PATH.is_file():
        return None
    try:
        return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        return None


def _normalize_config(raw: Any) -> Dict[str, Any]:
    cfg = default_config()
    if isinstance(raw, dict):
        cfg.update({k: raw[k] for k in cfg if k in raw})
        for extra in ("cycle_enabled", "last_crawl_at", "leads"):
            if extra in raw:
                cfg[extra] = raw[extra]
    norm_leads: List[Dict[str, Any]] = []
    for lead in cfg.get("leads") or []:
        if not isinstance(lead, dict):
            continue
        lid = str(lead.get("id") or lead_id_from_url(str(lead.get("url") or ""))).strip()
        if not lid:
            continue
        norm_leads.append({**lead, **normalize_lead_entry(lead)})
    cfg["leads"] = norm_leads
    return cfg


def load_config(*, lock_timeout_sec: Optional[float] = None) -> Dict[str, Any]:
    timeout = DEFAULT_LOCK_WAIT_SEC if lock_timeout_sec is None else float(lock_timeout_sec)
    if timeout <= 0:
        with _LOCK:
            raw = _read_config_file()
    else:
        try:
            with lock_timeout(_LOCK, timeout, name="binance_copy_trading.store"):
                raw = _read_config_file()
        except LockTimeoutError as e:
            raise StoreBusyError(str(e)) from e
    if raw is None:
        return default_config()
    return _normalize_config(raw)


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    payload = default_config()
    payload.update(cfg or {})
    yaml_leads: List[Dict[str, Any]] = []
    full_leads: List[Dict[str, Any]] = []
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
        entry = normalize_lead_entry({**lead, "id": lid, "url": url})
        row: Dict[str, Any] = {
            "id": entry["id"],
            "name": entry["name"],
            "tip1": entry["tip1"],
            "url": entry["url"],
            "enabled": entry["enabled"],
        }
        if entry["favorite"]:
            row["favorite"] = True
        if entry["autotrade"]:
            row["autotrade"] = True
        yaml_leads.append(row)
        full_leads.append(entry)
    payload["leads"] = full_leads
    sink = dict(payload)
    sink["leads"] = yaml_leads
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(sink, allow_unicode=True, sort_keys=False)
    with _LOCK:
        CONFIG_PATH.write_text(body, encoding="utf-8")
    return payload


def _empty_state() -> Dict[str, Any]:
    return {
        "seen_content_ids": [],
        "last_records": [],
        "last_run_at": "",
        "updated_at": "",
    }


def load_state(*, lock_timeout_sec: Optional[float] = None) -> Dict[str, Any]:
    timeout = DEFAULT_LOCK_WAIT_SEC if lock_timeout_sec is None else float(lock_timeout_sec)
    raw: Any = {}
    if timeout <= 0:
        with _LOCK:
            if not STATE_PATH.is_file():
                return _empty_state()
            try:
                raw = json.loads(STATE_PATH.read_text(encoding="utf-8")) or {}
            except Exception:
                return _empty_state()
    else:
        try:
            with lock_timeout(_LOCK, timeout, name="binance_copy_trading.state"):
                if not STATE_PATH.is_file():
                    return _empty_state()
                try:
                    raw = json.loads(STATE_PATH.read_text(encoding="utf-8")) or {}
                except Exception:
                    return _empty_state()
        except LockTimeoutError as e:
            raise StoreBusyError(str(e)) from e
    if not isinstance(raw, dict):
        return _empty_state()
    return raw


def save_state(st: Dict[str, Any]) -> None:
    payload = dict(st or {})
    payload["updated_at"] = _now_iso()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    with _LOCK:
        STATE_PATH.write_text(body, encoding="utf-8")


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