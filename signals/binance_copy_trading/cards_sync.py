# coding=utf-8
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

from signals.binance_copy_trading.parse import (
    format_copy_trade_blurb,
    record_content_id_candidates,
)
from signals.binance_copy_trading.store import enrich_copy_lead_meta, record_publish_dt
from signals.fetch_source import FETCH_CDP, fetch_source_for_item
from signals.labels import is_trade_signal

ProgressCb = Optional[Callable[[str], None]]
COPY_LIST_ROOT = "binance:copy"
logger = logging.getLogger(__name__)


_ESTIMATED_PX_KINDS = frozenset({"derived_notional_qty", "market_kline_1m"})


def _has_fill_entry(sig: Dict[str, Any]) -> bool:
    try:
        return float(str(sig.get("entry") or "").strip() or 0) > 0
    except (TypeError, ValueError):
        return bool(str(sig.get("entry") or "").strip())


def _kept_old_real_entry(sig_old: Dict[str, Any], sig_new: Dict[str, Any]) -> bool:
    """旧卡是成交均价、新记录只是补的信号时刻价 → 保留旧价。"""
    return (
        _has_fill_entry(sig_old)
        and _has_fill_entry(sig_new)
        and str(sig_old.get("entry_px_kind") or "") not in _ESTIMATED_PX_KINDS
        and str(sig_new.get("entry_px_kind") or "") in _ESTIMATED_PX_KINDS
    )


def _merge_copy_signals(sig_old: Dict[str, Any], sig_new: Dict[str, Any]) -> Dict[str, Any]:
    sig = {**sig_old, **sig_new}
    # 旧卡已有成交均价时，不用新记录补的「信号时刻价」覆盖
    if _has_fill_entry(sig_old) and (
        not _has_fill_entry(sig_new) or _kept_old_real_entry(sig_old, sig_new)
    ):
        sig["entry"] = sig_old.get("entry")
        if sig_old.get("entries"):
            sig["entries"] = sig_old["entries"]
        if sig_old.get("entry_px_kind"):
            sig["entry_px_kind"] = sig_old["entry_px_kind"]
        if sig_old.get("fill_avg_px") is not None:
            sig["fill_avg_px"] = sig_old["fill_avg_px"]
    elif not sig_old.get("entries") and sig_new.get("entries"):
        sig["entries"] = sig_new["entries"]
    for key in ("copy_settlement", "round_trip", "copy_path", "path_summary"):
        if sig_old.get(key) is not None and sig_new.get(key) is None:
            sig[key] = sig_old[key]
    return sig


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        cb(msg)


def record_to_card(record: Dict[str, Any]) -> Dict[str, Any]:
    lead_id = str(record.get("lead_id") or "").strip()
    name = str(record.get("kol_name") or lead_id or "带单").strip()
    cid = str(record.get("content_id") or "").strip()
    raw_body = str(record.get("raw_body") or record.get("body") or "").strip()
    action = str(record.get("action_type") or "").strip()
    blurb = str(record.get("display_blurb") or "").strip() or format_copy_trade_blurb(record)
    text = blurb
    raw_text = f"{action} {raw_body}".strip() if action else raw_body
    url = str(record.get("url") or "").strip()
    time_label = str(record.get("time_label") or "").strip()
    dt = record_publish_dt(record)
    created = (
        dt.astimezone().isoformat(timespec="seconds")
        if dt
        else str(record.get("published_iso") or "")
    )
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    slug = f"copy-{lead_id}" if lead_id else "copy"
    card = {
        "id": f"bct_{cid}" if cid else f"bct_{uuid4().hex[:10]}",
        "list_id": f"binance:copy:{lead_id}" if lead_id else COPY_LIST_ROOT,
        "user_handle": slug,
        "tweet_id": cid,
        "url": url,
        "author": name,
        "text": text,
        "created_at": created,
        "time_label": time_label,
        "display_time": time_label or (created[:19] if created else ""),
        "images": [],
        "signal": record.get("signal") if isinstance(record.get("signal"), dict) else {},
        "raw_text": raw_text,
        "parsed_at": now,
        "source_mode": "binance_copy_trading",
        "source_modes": ["binance_copy_trading", "binance_copy_backfill"],
        "channel": {"channelName": name},
        "fetch_source": FETCH_CDP,
    }
    fs = fetch_source_for_item(record, FETCH_CDP)
    if fs:
        card["fetch_source"] = fs
    if dt is not None:
        card["_created_at_ts"] = int(dt.timestamp())
    card["copy_lead_id"] = lead_id
    card["lead_id"] = lead_id
    card["copy_lead_name"] = name
    card["favorite"] = bool(record.get("favorite"))
    card["autotrade"] = bool(record.get("autotrade"))
    return enrich_copy_lead_meta(card)


def sync_records_to_cards(
    records: List[Dict[str, Any]],
    *,
    progress: ProgressCb = None,
) -> Dict[str, Any]:
    from signals.card_db import db_get_card_by_tweet_id
    from signals.store import upsert_card

    synced = 0
    skipped = 0
    cards: List[Dict[str, Any]] = []
    for row in records:
        if not isinstance(row, dict):
            continue
        card = record_to_card(row)
        cid = str(card.get("tweet_id") or "").strip()
        if cid:
            existing = None
            for alt in record_content_id_candidates(
                str(row.get("lead_id") or ""), row
            ):
                existing = db_get_card_by_tweet_id(alt)
                if existing:
                    break
            if existing:
                merged = dict(existing)
                sig_old = merged.get("signal") if isinstance(merged.get("signal"), dict) else {}
                sig_new = card.get("signal") if isinstance(card.get("signal"), dict) else {}
                sig = _merge_copy_signals(sig_old, sig_new)
                for key in ("copy_settlement", "round_trip", "copy_path", "path_summary"):
                    if sig_new.get(key) is not None:
                        sig[key] = sig_new[key]
                merged["signal"] = sig
                kept_old_entry = (
                    _kept_old_real_entry(sig_old, sig_new)
                    and str(sig.get("entry") or "") == str(sig_old.get("entry") or "")
                )
                if kept_old_entry and "入场：" in str(existing.get("text") or ""):
                    pass  # 保留旧卡已带成交均价的展示文案
                elif card.get("text"):
                    merged["text"] = card["text"]
                if card.get("raw_text"):
                    merged["raw_text"] = card["raw_text"]
                for key in (
                    "copy_lead_id",
                    "lead_id",
                    "copy_lead_name",
                    "favorite",
                    "autotrade",
                ):
                    if key in card:
                        merged[key] = card[key]
                ch_new = card.get("channel") if isinstance(card.get("channel"), dict) else {}
                if ch_new:
                    ch_old = merged.get("channel") if isinstance(merged.get("channel"), dict) else {}
                    merged["channel"] = {**ch_old, **ch_new}
                upsert_card(merged)
                skipped += 1
                if is_trade_signal(sig):
                    cards.append(merged)
                continue
        upsert_card(card)
        synced += 1
        if is_trade_signal(card.get("signal") or {}):
            cards.append(card)
    _log(progress, f"带单卡片入库 {synced} 条（跳过已有 {skipped}）")
    if cards:
        try:
            from signals.taskos_live_feed import push_operate_cards

            push_operate_cards(cards)
        except Exception:
            logger.warning(
                "taskos live-feed 推送启动失败（入库不受影响，%d 张交易卡）",
                len(cards),
                exc_info=True,
            )
    return {"synced": synced, "skipped": skipped, "trade_cards": cards}