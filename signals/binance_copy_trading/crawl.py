# coding=utf-8
from __future__ import annotations

import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

from signals.backfill_range import resolve_backfill_since
from signals.binance_copy_trading.cards_sync import sync_records_to_cards
from signals.binance_copy_trading.parse import enrich_record
from signals.binance_copy_trading.store import (
    enabled_leads,
    filter_records_by_hours,
    filter_records_by_range,
    load_config,
    load_state,
    range_label,
    record_publish_dt,
    save_state,
)
from signals.binance_copy_trading.timeline_js import (
    CLICK_LATEST_OPS_TAB_JS,
    EXTRACT_TIMELINE_JS,
    SCROLL_TIMELINE_JS,
    TAB_PROBE_JS,
)
from signals.fetch_source import FETCH_CDP
from signals.incremental import build_copy_known_checker, filter_newest_until_known

if TYPE_CHECKING:
    from signals.control import RunControl

ProgressCb = Optional[Callable[[str], None]]


def _log_window_by_lead(
    progress: ProgressCb,
    all_rows: List[Dict[str, Any]],
    merged: List[Dict[str, Any]],
    *,
    hours: float,
) -> None:
    in_ids = {str(r.get("content_id") or "") for r in merged if isinstance(r, dict)}
    by_lead: Dict[str, Dict[str, int]] = defaultdict(lambda: {"total": 0, "in": 0})
    for row in all_rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("kol_name") or row.get("lead_id") or "—")
        by_lead[name]["total"] += 1
        cid = str(row.get("content_id") or "")
        if cid and cid in in_ids:
            by_lead[name]["in"] += 1
    for name in sorted(by_lead, key=lambda k: (-by_lead[k]["in"], k)):
        st = by_lead[name]
        _log(
            progress,
            f"  · {name}: 近 {hours:g}h 内 {st['in']}/{st['total']}",
        )


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        try:
            cb(msg)
            return
        except Exception:
            pass
    print(f"[copy-trade] {msg}", flush=True)


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _copy_api_primary(cfg: Dict[str, Any]) -> bool:
    if _env_flag("BINANCE_COPY_USE_CDP"):
        return False
    if _env_flag("BINANCE_COPY_API_ONLY"):
        return True
    if _env_flag("BINANCE_COPY_USE_API", True):
        return bool(cfg.get("use_order_api", True))
    return bool(cfg.get("use_order_api", True))


def _wait_control(control: Optional["RunControl"], progress: ProgressCb) -> str:
    if control is None:
        return "ok"
    if control.is_paused():
        _log(progress, "已暂停，等待继续…")
    return control.check()


def _fetch_lead_timeline(
    driver,
    lead: Dict[str, Any],
    *,
    max_items: int,
    scroll_rounds: int,
    progress: ProgressCb,
) -> List[Dict[str, Any]]:
    url = str(lead.get("url") or "").strip()
    name = str(lead.get("name") or lead.get("id") or "")
    if not url:
        return []
    driver.get(url)
    time.sleep(4.0)
    tab_ok = False
    for attempt in range(24):
        try:
            tab_ok = bool(driver.execute_script(CLICK_LATEST_OPS_TAB_JS))
        except Exception:
            tab_ok = False
        if tab_ok:
            break
        time.sleep(0.5)
    time.sleep(1.5 if tab_ok else 0.5)
    if not tab_ok:
        try:
            probe = driver.execute_script(TAB_PROBE_JS) or {}
            tabs = probe.get("tabs") if isinstance(probe, dict) else []
            names = [
                str(t.get("text") or "") for t in tabs if isinstance(t, dict)
            ]
            _log(
                progress,
                f"  未切换到「最新操作记录」Tab · {name}"
                + (f"（可见 Tab: {', '.join(names[:6])}）" if names else "（页面 Tab 未渲染）"),
            )
        except Exception:
            _log(progress, f"  未找到「最新操作记录」Tab · {name}")
    else:
        _log(progress, "  已切到「最新操作记录」")

    seen_keys: set = set()
    merged: List[Dict[str, Any]] = []
    rounds = max(1, int(scroll_rounds or 1))
    for r in range(rounds):
        try:
            chunk = driver.execute_script(EXTRACT_TIMELINE_JS) or []
        except Exception as e:
            _log(progress, f"  解析时间线失败: {e}")
            chunk = []
        if not isinstance(chunk, list):
            chunk = []
        for raw in chunk:
            if not isinstance(raw, dict):
                continue
            key = "|".join(
                [
                    str(raw.get("time_label") or ""),
                    str(raw.get("action_type") or ""),
                    str(raw.get("body") or "")[:80],
                ]
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)
            merged.append(enrich_record(lead, raw))
            if len(merged) >= max_items:
                break
        if len(merged) >= max_items:
            break
        try:
            driver.execute_script(SCROLL_TIMELINE_JS)
        except Exception:
            pass
        time.sleep(0.8 if r < 3 else 1.1)
    return merged[:max_items]


def _fetch_lead_via_bapi(
    lead: Dict[str, Any],
    *,
    max_items: int,
    debugger_url: str,
    progress: ProgressCb,
) -> List[Dict[str, Any]]:
    from signals.binance_copy_trading.bapi import ensure_binance_session, fetch_lead_records_bapi

    if not ensure_binance_session(debugger_url=debugger_url, progress=progress):
        raise RuntimeError("Binance Cookie 未就绪")
    return fetch_lead_records_bapi(lead, max_items=max_items, progress=progress)


def _fetch_lead_via_bapi_backfill(
    lead: Dict[str, Any],
    *,
    max_items: int,
    backfill_range: str,
    debugger_url: str,
    progress: ProgressCb,
) -> List[Dict[str, Any]]:
    from signals.backfill_range import resolve_backfill_since
    from signals.binance_copy_trading.bapi import ensure_binance_session, fetch_lead_records_bapi

    if not ensure_binance_session(debugger_url=debugger_url, progress=progress):
        raise RuntimeError("Binance Cookie 未就绪")
    since, _ = resolve_backfill_since(str(backfill_range or "last_7d"))
    return fetch_lead_records_bapi(
        lead,
        max_items=max_items,
        since=since,
        progress=progress,
    )


def _stamp_cdp_source(rows: List[Dict[str, Any]]) -> None:
    for row in rows:
        if isinstance(row, dict):
            row.setdefault("fetch_source", FETCH_CDP)


def run_copy_trading_fetch(
    *,
    lead_ids: Optional[List[str]] = None,
    debugger_url: Optional[str] = None,
    backfill_range: Optional[str] = None,
    cutoff_hours: Optional[float] = None,
    max_records_per_lead: Optional[int] = None,
    scroll_rounds: Optional[int] = None,
    progress: ProgressCb = None,
    control: Optional["RunControl"] = None,
    realtime_incremental: bool = False,
    persist_cards: Optional[bool] = None,
    push_cards: Optional[bool] = None,
) -> Dict[str, Any]:
    from public.platforms.cdp_common import connect_cdp, invalidate_cdp_driver
    from signals.store import resolve_signals_debugger_url

    cfg = load_config()
    dbg = (debugger_url or cfg.get("debugger_url") or resolve_signals_debugger_url() or "").strip()
    leads = enabled_leads(cfg)
    if lead_ids:
        want = {str(x).strip() for x in lead_ids if str(x).strip()}
        leads = [l for l in leads if str(l.get("id") or "") in want]
    if not leads:
        return {"success": False, "error": "未配置启用的带单员", "records": []}

    max_n = int(max_records_per_lead or cfg.get("max_records_per_lead") or 50)
    if not realtime_incremental:
        max_n = max(max_n, int(cfg.get("backfill_max_records_per_lead") or 400))
    scroll_n = int(scroll_rounds if scroll_rounds is not None else cfg.get("scroll_rounds") or 12)
    if realtime_incremental:
        scroll_n = min(scroll_n, 3)
    backfill_rk = str(backfill_range or cfg.get("backfill_range") or "last_7d")

    do_persist = bool(
        persist_cards
        if persist_cards is not None
        else cfg.get("persist_cards", False)
    )
    do_push = bool(push_cards if push_cards is not None else cfg.get("push_enabled", False))

    all_rows: List[Dict[str, Any]] = []
    aborted = False
    api_primary = _copy_api_primary(cfg)
    api_ok = False
    driver = None
    use_cdp = not api_primary

    if api_primary:
        _log(progress, "带单：优先 bapi（order-history）· CDP 仅读 Cookie")
        id_fn = lambda r: str(r.get("content_id") or "")
        is_known = (
            build_copy_known_checker() if realtime_incremental and do_persist else None
        )
        for i, lead in enumerate(leads, 1):
            if _wait_control(control, progress) == "stop":
                aborted = True
                break
            if lead.get("virtual"):
                _log(progress, f"  跳过虚拟带单员: {lead.get('name') or lead.get('id')}")
                continue
            name = str(lead.get("name") or lead.get("id"))
            _log(progress, f"======== [{i}/{len(leads)}] bapi 带单 · {name} ========")
            try:
                if realtime_incremental:
                    chunk = _fetch_lead_via_bapi(
                        lead,
                        max_items=max_n,
                        debugger_url=dbg,
                        progress=progress,
                    )
                else:
                    chunk = _fetch_lead_via_bapi_backfill(
                        lead,
                        max_items=max_n,
                        backfill_range=backfill_rk,
                        debugger_url=dbg,
                        progress=progress,
                    )
                api_ok = api_ok or bool(chunk)
            except Exception as e:
                _log(progress, f"  bapi 失败: {e}")
                chunk = []
                if realtime_incremental or _env_flag("BINANCE_COPY_API_ONLY"):
                    # 周期增量：单员失败不整轮回退 CDP（避免 chromedriver 问题拖垮全网入库/气泡）
                    continue
                use_cdp = True
            if realtime_incremental and is_known:
                chunk, _stop = filter_newest_until_known(
                    chunk,
                    id_fn=id_fn,
                    is_known=is_known,
                    enabled=True,
                )
            _log(progress, f"  抽到 {len(chunk)} 条")
            all_rows.extend(chunk)
            if (
                not realtime_incremental
                and api_primary
                and len(chunk) < max_n
                and len(chunk) > 0
            ):
                if _env_flag("BINANCE_COPY_API_ONLY"):
                    _log(
                        progress,
                        f"  bapi 未拉满（{len(chunk)}/{max_n}），API_ONLY 跳过 CDP",
                    )
                else:
                    use_cdp = True
                    _log(
                        progress,
                        f"  bapi 未拉满（{len(chunk)}/{max_n}），将 CDP 滚动补全历史…",
                    )
        if use_cdp and not all_rows:
            _log(progress, "带单：bapi 无数据或失败，回退 CDP 滚动…")
        elif api_primary and not use_cdp:
            use_cdp = False
        if api_primary and realtime_incremental and all_rows:
            use_cdp = False

    if use_cdp:
        try:
            driver = connect_cdp(dbg)
        except Exception as e:
            invalidate_cdp_driver(dbg)
            if all_rows:
                _log(progress, f"CDP 未连接（已有 bapi {len(all_rows)} 条）: {e}")
            else:
                return {"success": False, "error": f"CDP 连接失败: {e}", "records": []}

        if driver is not None:
            id_fn = lambda r: str(r.get("content_id") or "")
            is_known = (
                build_copy_known_checker() if realtime_incremental and do_persist else None
            )
            for i, lead in enumerate(leads, 1):
                if _wait_control(control, progress) == "stop":
                    aborted = True
                    break
                name = str(lead.get("name") or lead.get("id"))
                _log(progress, f"======== [{i}/{len(leads)}] CDP 带单 · {name} ========")
                try:
                    chunk = _fetch_lead_timeline(
                        driver,
                        lead,
                        max_items=max_n,
                        scroll_rounds=scroll_n,
                        progress=progress,
                    )
                    _stamp_cdp_source(chunk)
                except Exception as e:
                    _log(progress, f"  抓取失败: {e}")
                    chunk = []
                if realtime_incremental and is_known:
                    chunk, _stop = filter_newest_until_known(
                        chunk,
                        id_fn=id_fn,
                        is_known=is_known,
                        enabled=True,
                    )
                _log(progress, f"  抽到 {len(chunk)} 条")
                all_rows.extend(chunk)

    window_hours = float(cutoff_hours or cfg.get("cycle_cutoff_hours") or 24)
    if realtime_incremental:
        hours = window_hours
        merged = filter_records_by_hours(all_rows, hours)
        _log(progress, f"按近 {hours:g} 小时过滤：{len(merged)}/{len(all_rows)}（入库/推送用）")
        _log_window_by_lead(progress, all_rows, merged, hours=hours)
        if len(merged) < len(all_rows):
            newest = None
            for row in all_rows:
                dt = record_publish_dt(row) if isinstance(row, dict) else None
                if dt is not None and (newest is None or dt > newest):
                    newest = dt
            if newest is not None and len(merged) == 0:
                _log(
                    progress,
                    f"  提示：最近一条为 {newest.astimezone().strftime('%m-%d %H:%M')}，"
                    f"已超过 {hours:g}h；可调大「周期窗口(小时)」",
                )
    else:
        rk = backfill_rk
        merged = filter_records_by_range(all_rows, rk)
        _log(progress, f"按回溯 {range_label(rk)} 过滤：{len(merged)}/{len(all_rows)}")

    preview_source = all_rows if all_rows else merged
    # 跟单信号缺成交均价（CDP 时间线常无「均价」）→ 补信号时刻价格，避免气泡显示「入场：市价」
    try:
        from signals.binance_copy_trading.market_entry import fill_missing_signal_prices

        fill_missing_signal_prices(preview_source, progress=progress)
        if merged is not preview_source:
            fill_missing_signal_prices(merged, progress=progress)
    except Exception as e:  # noqa: BLE001 — 补价失败不影响入库
        _log(progress, f"补信号时刻价格失败（继续）: {e}")
    backfill_trips: List[Dict[str, Any]] = []
    if not realtime_incremental and merged:
        from signals.binance_copy_trading.path_pnl import attach_path_stats_to_trips
        from signals.binance_copy_trading.round_trips import pair_round_trips
        from signals.binance_copy_trading.settlement import apply_settlement_to_records

        skip_path = _env_flag("BINANCE_COPY_SKIP_PATH")
        include_excursion = _env_flag("BINANCE_COPY_INCLUDE_EXCURSION")
        if skip_path:
            _log(progress, "配对开/平仓（跳过 5m 路径统计，快速入库）…")
        else:
            _log(
                progress,
                "配对开/平仓并计算 5m 止盈止损路径"
                + ("（含 MFE/MAE excursion）…" if include_excursion else "…"),
            )
        backfill_trips = pair_round_trips(merged)
        if not skip_path:
            backfill_trips = attach_path_stats_to_trips(
                backfill_trips, progress=progress, include_excursion=include_excursion
            )
        apply_settlement_to_records(backfill_trips, records=preview_source)
        ok_n = sum(1 for t in backfill_trips if (t.get("path_stats") or {}).get("ok"))
        _log(
            progress,
            f"回合 {len(backfill_trips)} 笔"
            + (f" · 路径可算 {ok_n} 笔" if not skip_path else " · 路径统计已跳过"),
        )
        try:
            from signals.binance_copy_trading.position_avg import attach_position_avg_for_leads

            n_avg = attach_position_avg_for_leads(leads, preview_source, progress=progress)
            if n_avg:
                _log(progress, f"平仓卡附加 lead 持仓均价 {n_avg} 条")
        except Exception as e:  # noqa: BLE001
            _log(progress, f"持仓均价附加跳过: {e}")
    elif realtime_incremental and preview_source:
        from signals.binance_copy_trading.round_trips import pair_round_trips
        from signals.binance_copy_trading.settlement import apply_settlement_to_records

        trips = pair_round_trips(preview_source)
        apply_settlement_to_records(trips, records=preview_source)
        _log(progress, f"开平配对 {len(trips)} 笔（列表展示）")
        try:
            from signals.binance_copy_trading.position_avg import attach_position_avg_for_leads

            n_avg = attach_position_avg_for_leads(leads, preview_source, progress=progress)
            if n_avg:
                _log(progress, f"平仓卡附加 lead 持仓均价 {n_avg} 条")
        except Exception as e:  # noqa: BLE001
            _log(progress, f"持仓均价附加跳过: {e}")

    from signals.binance_copy_trading.cards_sync import record_to_card
    from signals.push import enrich_card_channel
    from signals.binance_copy_trading.settlement import collapse_copy_settled_round_cards

    preview_cards = [
        enrich_card_channel(record_to_card(r)) for r in preview_source if isinstance(r, dict)
    ]
    preview_cards = collapse_copy_settled_round_cards(
        preview_cards, lookup_pool=preview_cards
    )
    if realtime_incremental:
        _log(
            progress,
            f"已生成下方列表 {len(preview_cards)} 条（展示全部抓取；窗内含 {len(merged)} 条）",
        )
    else:
        _log(progress, f"已生成预览 {len(preview_cards)} 条 · 请先查看下方列表")

    if do_push and not do_persist:
        _log(progress, "跳过 Cards API 推送（需先勾选「抓取后入库」）")
        do_push = False

    sync: Dict[str, Any] = {"synced": 0, "skipped": 0, "trade_cards": [], "preview_only": True}
    push_result: Dict[str, Any] = {}
    if do_persist:
        sync = sync_records_to_cards(merged, progress=progress)
        sync["preview_only"] = False
        _log(progress, f"入库完成 · 新增 {sync.get('synced', 0)} 条")
        if do_push and sync.get("trade_cards"):
            from signals.push import push_cards_batch

            _log(progress, f"推送交易信号到 Cards API（{len(sync['trade_cards'])}）…")
            push_result = push_cards_batch(
                list(sync["trade_cards"]), force=False, progress=progress
            )
    else:
        _log(progress, "未写入 SQLite（确认列表后可勾选「抓取后入库」）")

    st = load_state()
    st["last_scraped_raw"] = all_rows[:300]
    st["last_records"] = merged[:300]
    st["last_run_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    if backfill_trips:
        by_lead: Dict[str, List[Dict[str, Any]]] = {}
        for trip in backfill_trips:
            lid = str(trip.get("lead_id") or "")
            slim = {k: trip.get(k) for k in (
                "lead_id", "kol_name", "symbol", "side", "entry_px", "exit_px",
                "actual_pnl_pct", "open_time_label", "close_time_label",
                "path_stats", "close_content_id",
            )}
            by_lead.setdefault(lid, []).append(slim)
        prev_trips = st.get("backfill_round_trips")
        prev_by = (
            prev_trips.get("by_lead")
            if isinstance(prev_trips, dict) and isinstance(prev_trips.get("by_lead"), dict)
            else {}
        )
        merged_by = {str(k): list(v) if isinstance(v, list) else [] for k, v in prev_by.items()}
        for lid, trips in by_lead.items():
            merged_by[str(lid)] = trips
        trip_count = sum(len(v) for v in merged_by.values())
        st["backfill_round_trips"] = {
            "range": backfill_rk,
            "trip_count": trip_count,
            "by_lead": merged_by,
            "updated_at": st["last_run_at"],
        }
    if do_persist:
        seen = set(str(x) for x in (st.get("seen_content_ids") or []))
        for row in merged:
            cid = str(row.get("content_id") or "").strip()
            if cid:
                seen.add(cid)
        st["seen_content_ids"] = sorted(seen)[-8000:]
    save_state(st)

    ok = not aborted
    return {
        "success": ok or bool(merged),
        "aborted": aborted,
        "records": merged,
        "records_scraped": all_rows,
        "cards": preview_cards,
        "cards_sync": sync,
        "push": push_result,
        "new_count": sync.get("synced", 0),
        "preview_count": len(preview_cards),
        "window_count": len(merged),
        "scraped_count": len(all_rows),
        "persisted": do_persist,
        "total": len(merged),
        "message": (
            (
                f"列表 {len(preview_cards)} 条 · 近 {window_hours:g}h 内 {len(merged)} 条"
                if realtime_incremental
                else f"预览 {len(preview_cards)} 条"
            )
            + (f" · 入库 {sync.get('synced', 0)} 条" if do_persist else "（未入库）")
        ),
        "backfill_range": backfill_rk,
        "round_trips": len(backfill_trips),
        "cutoff_hours": cutoff_hours,
    }