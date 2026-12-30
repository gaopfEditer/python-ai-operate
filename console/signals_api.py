# coding=utf-8
"""交易信号 / Whisper / task-os live-watch API（自 app.py 拆分）。"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional


def handle(
    method: str,
    path: str,
    query: Dict[str, List[str]],
    body: Dict[str, Any],
    headers: Optional[Any] = None,
) -> Optional[tuple[bytes, int, str]]:
    from console.app import _json_bytes, _set_job
    # ——— X List 交易信号 ———
    if path == "/api/signals/config" and method == "GET":
        from signals.push import bloggers_summary, channels_summary
        from signals.schedule import describe_schedule, estimate_daily_runs
        from signals.store import get_config, load_state, card_count
        from signals.cycle_watcher import status as cycle_status
        from signals.kol_realtime_watcher import status as kol_rt_status
        from signals.watcher import status as watch_status
        from signals.store import resolve_signals_debugger_url

        st = load_state()
        cfg = get_config()
        return _json_bytes(
            {
                "success": True,
                "config": cfg,
                "debugger_url_effective": resolve_signals_debugger_url(cfg),
                "windows": (st.get("windows") or [])[:12],
                "card_count": card_count(),
                "seen_count": len(st.get("seen_tweet_ids") or []),
                "pushed_count": len(st.get("pushed_tweet_ids") or []),
                "channels": channels_summary(),
                "bloggers": bloggers_summary(),
                "schedule": describe_schedule(),
                "daily_estimate": estimate_daily_runs(
                    str(cfg.get("deep_sleep_mode") or "sleep")
                ),
                "watch": watch_status(),
                "cycle": cycle_status(),
                "kol_realtime": kol_rt_status(),
            }
        )

    if path == "/api/signals/config" and method == "POST":
        from signals.cycle_watcher import set_cycle, start_cycle_watcher
        from signals.store import resolve_signals_debugger_url, save_config
        from signals.watcher import set_watch, start_watcher

        cfg = save_config(body if isinstance(body, dict) else {})
        # 同步监听开关
        if "watch_enabled" in (body or {}) or "deep_sleep_mode" in (body or {}):
            set_watch(
                bool(cfg.get("watch_enabled")),
                deep_sleep_mode=str(cfg.get("deep_sleep_mode") or "sleep"),
            )
        elif cfg.get("watch_enabled"):
            start_watcher(force=True)
        if "cycle_enabled" in (body or {}):
            set_cycle(bool(cfg.get("cycle_enabled")))
        elif cfg.get("cycle_enabled"):
            start_cycle_watcher(force=True)
        from signals.kol_realtime_watcher import (
            set_kol_realtime,
            start_kol_realtime_watcher,
            status as kol_rt_status,
        )

        if "kol_realtime_enabled" in (body or {}):
            set_kol_realtime(
                bool(cfg.get("kol_realtime_enabled")),
                new_session=bool(body.get("kol_realtime_new_session")),
            )
        elif cfg.get("kol_realtime_enabled"):
            start_kol_realtime_watcher(force=True)
        return _json_bytes(
            {
                "success": True,
                "config": cfg,
                "debugger_url_effective": resolve_signals_debugger_url(cfg),
                "kol_realtime": kol_rt_status(),
            }
        )

    if path == "/api/signals/kol-realtime" and method == "GET":
        from signals.kol_realtime_watcher import status as kol_rt_status

        return _json_bytes({"success": True, "kol_realtime": kol_rt_status()})

    if path == "/api/signals/kol-realtime" and method == "POST":
        from signals.kol_realtime_watcher import set_kol_realtime, status as kol_rt_status

        if isinstance(body, dict):
            from signals.store import save_config as save_sig_cfg

            save_sig_cfg(body)
        enabled = bool(body.get("enabled", body.get("kol_realtime_enabled", False)))
        st = set_kol_realtime(enabled, new_session=bool(body.get("new_session")))
        return _json_bytes({"success": True, "kol_realtime": st or kol_rt_status()})

    if path == "/api/signals/kol-realtime/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]
        from signals.control import RunControl, register, unregister

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress_krt(msg: str) -> None:
            text = str(msg or "")[:800]
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:280],
                logs=list(log_buf[-160:]),
                control_status=st,
            )

        def _worker_krt() -> None:
            try:
                from signals.pipeline import run_kol_realtime_batch
                from signals.store import get_config as gcfg

                from signals.push import merge_crawl_handles

                cfg = gcfg()
                raw_handles = body.get("handles") if "handles" in body else cfg.get("kol_realtime_handles")
                handles = merge_crawl_handles(
                    raw_handles if isinstance(raw_handles, list) else []
                )
                result = run_kol_realtime_batch(
                    handles=handles,
                    cutoff_hours=int(body.get("cutoff_hours") or cfg.get("kol_realtime_cutoff_hours") or 24),
                    max_tweets=int(body.get("max_tweets") or cfg.get("kol_realtime_max_tweets") or 40),
                    session_id=str(body.get("session_id") or cfg.get("kol_realtime_session_id") or ""),
                    push_enabled=bool(
                        body.get("push_enabled")
                        if "push_enabled" in body
                        else cfg.get("kol_realtime_push_enabled")
                    ),
                    progress=_progress_krt,
                    control=ctl,
                )
                aborted = bool(result.get("aborted"))
                ok = bool(result.get("success"))
                final = "cancelled" if aborted else ("done" if ok else "error")
                _set_job(
                    job_id,
                    status=final,
                    type="kol_realtime",
                    message=result.get("message") or result.get("error") or "完成",
                    result=result,
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                unregister(job_id)

        _set_job(job_id, status="queued", type="kol_realtime", message="排队中…")
        threading.Thread(target=_worker_krt, daemon=True, name=f"kol-rt-{job_id[:8]}").start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/signals/cycle" and method == "GET":
        from signals.cycle_watcher import status as cycle_status

        return _json_bytes({"success": True, "cycle": cycle_status()})

    if path == "/api/signals/cycle" and method == "POST":
        from signals.cycle_watcher import set_cycle, status as cycle_status

        enabled = bool(body.get("enabled", body.get("cycle_enabled", False)))
        st = set_cycle(enabled)
        return _json_bytes({"success": True, "cycle": st or cycle_status()})

    if path == "/api/signals/watch" and method == "GET":
        from signals.schedule import describe_schedule
        from signals.watcher import status as watch_status

        return _json_bytes(
            {
                "success": True,
                "watch": watch_status(),
                "schedule": describe_schedule(),
            }
        )

    if path == "/api/signals/watch" and method == "POST":
        from signals.watcher import set_watch, status as watch_status

        enabled = bool(body.get("enabled", body.get("watch_enabled", False)))
        mode = body.get("deep_sleep_mode")
        st = set_watch(enabled, deep_sleep_mode=mode)
        return _json_bytes({"success": True, "watch": st or watch_status()})

    if path == "/api/signals/channels" and method == "GET":
        from signals.push import channels_summary, load_channels_config

        return _json_bytes(
            {
                "success": True,
                "summary": channels_summary(),
                "config": load_channels_config(),
            }
        )

    if path == "/api/task-os/live-watch/status" and method == "GET":
        from console import task_os_live_watch as tolw

        return _json_bytes({"success": True, **tolw.load_status()})

    if path == "/api/task-os/live-watch/sync" and method == "POST":
        from console import task_os_live_watch as tolw

        slot_raw = body.get("slot")
        slot = int(slot_raw) if slot_raw is not None else None
        push = body.get("push")
        push_flag = None if push is None else bool(push)
        try:
            rep = tolw.run_sync(slot=slot, push=push_flag, dry_run=bool(body.get("dry_run")))
        except Exception as exc:
            return _json_bytes({"success": False, "error": str(exc)}, status=500)
        return _json_bytes({"success": True, "report": rep})

    if path == "/api/signals/push" and method == "POST":
        """手动把已存卡片增量/强制推送到 Cards API。"""
        from signals.push import push_cards_batch
        from signals.store import list_cards

        force = bool(body.get("force"))
        only_trade = body.get("only_trade")
        items = list_cards(
            list_id=str(body.get("list_id") or ""),
            only_trade=bool(only_trade) if only_trade is not None else False,
            limit=int(body.get("limit") or 80),
        )
        # 若指定 tweet_ids
        ids = body.get("tweet_ids") if isinstance(body.get("tweet_ids"), list) else None
        if ids:
            idset = {str(x) for x in ids}
            items = [c for c in items if str(c.get("tweet_id") or "") in idset]
        result = push_cards_batch(items, force=force)
        return _json_bytes({"success": True, **result})

    if path == "/api/signals/push-test" and method == "POST":
        """用测试数据验证频道映射 → Cards API（不写已推送库）。"""
        from signals.push import push_test_message

        result = push_test_message(
            handle=str(body.get("handle") or body.get("author") or ""),
            channel_id=str(body.get("channelId") or body.get("channel_id") or ""),
            channel_name=str(body.get("channelName") or body.get("channel_name") or ""),
            body=str(body.get("body") or ""),
            dry_run=bool(body.get("dry_run")),
            all_mapped=bool(body.get("all_mapped")),
        )
        if not result.get("success") and not result.get("dry_run"):
            try:
                from utils.stdio_encoding import safe_print, sanitize_for_console
                import json as _json

                safe_print("=" * 60)
                safe_print(" [signals-test] 测试推送失败")
                for it in result.get("items") or []:
                    if it.get("success"):
                        continue
                    safe_print(
                        f" · {it.get('channelName')} ({it.get('channelId')}) "
                        f"@{it.get('handle') or '-'}"
                    )
                    safe_print(
                        f"   原因: {sanitize_for_console(it.get('error_detail') or it.get('error') or '?')}"
                    )
                    req = it.get("request") or {}
                    safe_print(f"   URL: {req.get('url') or it.get('url') or '?'}")
                    safe_print(
                        f"   Headers: {sanitize_for_console(_json.dumps(req.get('headers') or {}, ensure_ascii=False))}"
                    )
                    safe_print(
                        f"   Body: {sanitize_for_console(_json.dumps(it.get('payload') or req.get('body') or {}, ensure_ascii=False, indent=2))}"
                    )
                    resp = it.get("response")
                    if resp:
                        safe_print(
                            f"   Response: {sanitize_for_console(_json.dumps(resp, ensure_ascii=False))}"
                        )
                safe_print("=" * 60)
            except Exception:
                pass
        code = 200 if result.get("success") else 400
        return _json_bytes({"success": bool(result.get("success")), **result}, code)

    if path == "/api/signals/cards" and method == "GET":
        from signals.push import enrich_card_channel, load_channels_config
        from signals.store import card_count, list_cards, load_state

        try:
            limit = int((query.get("limit") or ["80"])[0])
        except Exception:
            limit = 80
        only_trade = str((query.get("trade") or [""])[0]).lower() in ("1", "true", "yes")
        lid = (query.get("list_id") or [""])[0]
        handle = (query.get("handle") or query.get("user_id") or query.get("user") or [""])[0]
        handles_list: list[str] = []
        handles_q = query.get("handles") or query.get("handle_list") or []
        if isinstance(handles_q, str):
            handles_q = [handles_q]
        for part in handles_q:
            for h in str(part or "").replace(";", ",").split(","):
                h = str(h or "").strip().lstrip("@")
                if h and h.lower() not in handles_list:
                    handles_list.append(h)
        if not handles_list and str(handle or "").strip():
            handles_list = [str(handle).strip().lstrip("@")]
        from_raw = (query.get("from") or query.get("from_time") or [""])[0]
        to_raw = (query.get("to") or query.get("to_time") or [""])[0]
        days_raw = (query.get("days") or [""])[0]
        range_raw = (query.get("range") or query.get("backfill_range") or [""])[0]
        merge_raw = (query.get("merge") or query.get("merge_sources") or ["1"])[0]
        merge_sources = str(merge_raw).lower() not in ("0", "false", "no")
        source_mode = str((query.get("source") or query.get("source_mode") or [""])[0]).strip()
        session_id = str(
            (query.get("realtime_session_id") or query.get("session_id") or [""])[0]
        ).strip()
        recommended_only = str((query.get("recommended") or [""])[0]).lower() in (
            "1",
            "true",
            "yes",
        )
        min_score = None
        ms_raw = (query.get("min_score") or query.get("score") or [""])[0]
        if ms_raw not in (None, ""):
            try:
                min_score = float(ms_raw)
            except Exception:
                min_score = None
        days = None
        if days_raw and not range_raw:
            try:
                days = max(1, int(days_raw))
            except Exception:
                days = None
        cfg_ch = load_channels_config()
        if source_mode == "binance_square":
            from signals.binance_square.cards_sync import ensure_binance_cards_materialized

            ensure_binance_cards_materialized()
            if not str(range_raw or "").strip() and not str(from_raw or "").strip() and days is None:
                from signals.binance_square.store import load_config as load_bs_config

                bsc = load_bs_config()
                range_raw = str(bsc.get("backfill_range") or "last_7d")
        if source_mode == "kol_realtime":
            if not str(range_raw or "").strip() and not str(from_raw or "").strip() and days is None:
                from signals.store import load_state as load_sig_state

                scfg = load_sig_state().get("config") or {}
                try:
                    kh = float(scfg.get("kol_realtime_cutoff_hours") or 24)
                except (TypeError, ValueError):
                    kh = 24.0
                kh = max(1.0, min(168.0, kh))
                from_raw = (datetime.now(timezone.utc) - timedelta(hours=kh)).isoformat()
        if (
            not source_mode
            and not str(range_raw or "").strip()
            and not str(from_raw or "").strip()
            and days is None
        ):
            range_raw = "last_7d"
        items = [
            enrich_card_channel(c, cfg_ch)
            for c in list_cards(
                list_id=lid,
                user_handle=handles_list[0] if len(handles_list) == 1 else "",
                user_handles=handles_list if len(handles_list) > 1 else None,
                only_trade=only_trade,
                limit=limit,
                days=days,
                from_raw=str(from_raw or ""),
                to_raw=str(to_raw or ""),
                backfill_range=str(range_raw or ""),
                merge_sources=merge_sources,
                source_mode=source_mode,
                min_score=min_score,
                recommended_only=recommended_only,
            )
        ]
        if session_id:
            items = [
                c
                for c in items
                if str(c.get("realtime_session_id") or "") == session_id
            ]
        if source_mode == "binance_copy_trading":
            from signals.binance_copy_trading.settlement import enrich_copy_cards_with_settlement

            # 开平配对需比展示列表略宽，但不必每次扫全库（首屏与并发请求会拖死 Console）
            pair_limit = min(1200, max(limit, 400))
            if str(from_raw or "").strip() or str(range_raw or "").strip():
                pair_limit = min(1000, max(limit, limit * 2))
            pair_pool = list_cards(
                list_id=lid,
                user_handle=handles_list[0] if len(handles_list) == 1 else "",
                user_handles=handles_list if len(handles_list) > 1 else None,
                only_trade=False,
                limit=pair_limit,
                days=days,
                from_raw=str(from_raw or ""),
                to_raw=str(to_raw or ""),
                backfill_range=str(range_raw or ""),
                merge_sources=merge_sources,
                source_mode=source_mode,
                min_score=min_score,
                recommended_only=recommended_only,
            )
            from signals.binance_copy_trading.settlement import collapse_copy_settled_round_cards

            items = enrich_copy_cards_with_settlement(items, pairing_pool=pair_pool)
            items = collapse_copy_settled_round_cards(items, lookup_pool=pair_pool)
        st = load_state()
        return _json_bytes(
            {
                "success": True,
                "items": items,
                "windows": (st.get("windows") or [])[:8],
                "config": st.get("config") or {},
                "card_count": card_count(),
                "pushed_count": len(st.get("pushed_tweet_ids") or []),
                "storage": "sqlite",
                "db_path": "output/signals/cards.db",
                "channels": {
                    "mappings": [
                        {
                            "handle": k,
                            "channelId": (v or {}).get("channelId"),
                            "channelName": (v or {}).get("channelName"),
                        }
                        for k, v in (cfg_ch.get("channels") or {}).items()
                        if isinstance(v, dict)
                    ]
                },
            }
        )

    if path == "/api/signals/value/config" and method == "GET":
        from signals.store import get_config, list_url

        cfg = get_config()
        lid = str(cfg.get("list_id") or "")
        return _json_bytes(
            {
                "success": True,
                "config": {
                    "list_id": lid,
                    "list_url": list_url(lid) if lid else "",
                    "value_cutoff_hours": int(cfg.get("value_cutoff_hours") or cfg.get("cutoff_hours") or 24),
                    "value_max_tweets": int(cfg.get("value_max_tweets") or cfg.get("max_tweets") or 40),
                    "value_push_enabled": bool(cfg.get("value_push_enabled")),
                },
            }
        )

    if path == "/api/signals/value/config" and method == "POST":
        from signals.store import get_config, save_config

        patch = {
            "value_cutoff_hours": body.get("value_cutoff_hours") or body.get("cutoff_hours"),
            "value_max_tweets": body.get("value_max_tweets") or body.get("max_tweets"),
            "value_push_enabled": body.get("value_push_enabled"),
        }
        if body.get("list_id") or body.get("list_url"):
            patch["list_id"] = body.get("list_id") or body.get("list_url")
        cfg = save_config({k: v for k, v in patch.items() if v is not None})
        return _json_bytes({"success": True, "config": cfg})

    if path == "/api/signals/value/archive" and method == "POST":
        from signals.card_db import db_archive_card

        tid = str(body.get("tweet_id") or "").strip()
        if not tid:
            return _json_bytes({"success": False, "error": "缺少 tweet_id"}, 400)
        card = db_archive_card(tid)
        if not card:
            return _json_bytes({"success": False, "error": "未找到卡片"}, 404)
        return _json_bytes({"success": True, "item": card})

    if path == "/api/signals/value/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]

        from signals.control import RunControl, register, unregister

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress(msg: str) -> None:
            text = str(msg or "")[:800]
            try:
                from utils.stdio_encoding import safe_print, sanitize_for_console

                safe_print(f" [value] {sanitize_for_console(text)}")
            except Exception:
                print(f"[value] {text}", flush=True)
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:300],
                logs=list(log_buf[-120:]),
                control_status=st,
            )

        def _worker() -> None:
            _set_job(
                job_id,
                status="running",
                type="signals_value",
                message="价值回归：开始…",
                logs=[],
                control_status="running",
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                from signals.value import run_value_return_pipeline

                result = run_value_return_pipeline(
                    list_id=str(body.get("list_id") or body.get("list_url") or ""),
                    cutoff_hours=body.get("cutoff_hours") or body.get("value_cutoff_hours"),
                    max_tweets=body.get("max_tweets") or body.get("value_max_tweets"),
                    reparse=bool(body.get("reparse")),
                    progress=_progress,
                    control=ctl,
                )
                aborted = bool(result.get("aborted"))
                if aborted:
                    final_status = "cancelled"
                elif result.get("success"):
                    final_status = "done"
                else:
                    final_status = "error"
                _set_job(
                    job_id,
                    status=final_status,
                    message=result.get("message") or result.get("error") or "完成",
                    logs=list(log_buf[-120:]),
                    control_status=ctl.status(),
                    result={
                        k: result.get(k)
                        for k in (
                            "list_id",
                            "evaluated",
                            "recommended",
                            "skipped_prefilter",
                            "skipped_dup",
                            "card_count",
                            "message",
                            "error",
                            "aborted",
                            "item_logs",
                        )
                        if k in result
                    },
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-120:]),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                unregister(job_id)

        threading.Thread(target=_worker, daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/signals/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]

        from signals.control import RunControl, register, unregister

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress(msg: str) -> None:
            text = str(msg or "")[:800]
            try:
                from utils.stdio_encoding import safe_print, sanitize_for_console

                safe_print(f" [signals] {sanitize_for_console(text)}")
            except Exception:
                print(f"[signals] {text}", flush=True)
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:300],
                logs=list(log_buf[-120:]),
                control_status=st,
            )

        def _worker() -> None:
            try:
                from utils.stdio_encoding import safe_print

                safe_print("=" * 60)
                safe_print(" [signals] 列表交易信号 · 开始")
                safe_print("=" * 60)
            except Exception:
                pass
            _set_job(
                job_id,
                status="running",
                type="signals_list",
                message="开始抓取列表…",
                logs=[],
                control_status="running",
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                from signals.pipeline import run_list_signal_pipeline

                result = run_list_signal_pipeline(
                    list_id=str(body.get("list_id") or body.get("list_url") or ""),
                    cutoff_hours=body.get("cutoff_hours"),
                    max_tweets=body.get("max_tweets"),
                    ignore_windows=bool(body.get("ignore_windows")),
                    progress=_progress,
                    control=ctl,
                )
                aborted = bool(result.get("aborted"))
                if aborted:
                    final_status = "cancelled"
                elif result.get("success"):
                    final_status = "done"
                else:
                    final_status = "error"
                _set_job(
                    job_id,
                    status=final_status,
                    message=result.get("message") or result.get("error") or "完成",
                    logs=list(log_buf[-120:]),
                    control_status=ctl.status(),
                    result={
                        k: result.get(k)
                        for k in (
                            "list_id",
                            "list_url",
                            "fetched",
                            "candidates",
                            "parsed",
                            "skipped",
                            "window",
                            "cutoff_hours",
                            "floor",
                            "push",
                            "message",
                            "error",
                            "aborted",
                            "item_logs",
                        )
                        if k in result
                    },
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
                try:
                    from utils.stdio_encoding import safe_print

                    safe_print("-" * 60)
                    safe_print(
                        f" [signals] 结束 · {result.get('message') or result.get('error') or final_status}"
                    )
                    safe_print("=" * 60)
                except Exception:
                    pass
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-120:]),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
                try:
                    from utils.stdio_encoding import safe_print

                    safe_print(f" [signals] 失败: {e}")
                    safe_print("=" * 60)
                except Exception:
                    pass
            finally:
                unregister(job_id)

        _set_job(
            job_id,
            status="queued",
            type="signals_list",
            message="排队中…",
            logs=[],
            control_status="running",
        )
        threading.Thread(target=_worker, daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/whisper/config" and method == "GET":
        from console.whisper_service import load_whisper_settings

        s = load_whisper_settings()
        root = s["root"]
        script = s["script"]
        python = s["python"]
        return _json_bytes(
            {
                "success": True,
                "root": str(root),
                "output_dir": str(s["output_dir"]),
                "engine_ready": bool(script.is_file() and python.is_file() and root.is_dir()),
                "timeout_seconds": s["timeout_seconds"],
                "force_cpu": s["force_cpu"],
            }
        )

    if path == "/api/whisper/jobs" and method == "POST":
        job_id = uuid.uuid4().hex[:12]
        url = str(body.get("url") or "").strip()
        title = str(body.get("title") or body.get("name") or "").strip() or None
        force = bool(body.get("force"))
        force_cpu = body.get("force_cpu")
        if force_cpu is not None:
            force_cpu = bool(force_cpu)
        if not url:
            return _json_bytes({"success": False, "error": "url 不能为空"}, 400)

        from console.whisper_service import sanitize_title, transcribe_url_sync

        safe_name = sanitize_title(title, url)
        log_buf: List[str] = []

        def _progress_w(msg: str) -> None:
            text = str(msg or "")[:800]
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            _set_job(
                job_id,
                status="running",
                type="whisper",
                message=text[:280],
                logs=list(log_buf[-160:]),
            )

        def _worker_w() -> None:
            _set_job(
                job_id,
                status="running",
                type="whisper",
                message="转写开始…",
                logs=[],
                name=safe_name,
                url=url,
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                result = transcribe_url_sync(
                    url=url,
                    title=title,
                    force=force,
                    force_cpu=force_cpu,
                    on_log=_progress_w,
                )
                ok = bool(result.get("ok"))
                _set_job(
                    job_id,
                    status="done" if ok else "error",
                    message=(
                        f"转写完成 · {result.get('name')}"
                        if ok
                        else str(result.get("message") or "转写失败")
                    ),
                    result=result,
                    logs=list(log_buf[-200:]),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-200:]),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )

        _set_job(
            job_id,
            status="queued",
            type="whisper",
            message="排队中…",
            name=safe_name,
            url=url,
        )
        threading.Thread(target=_worker_w, daemon=True, name=f"whisper-{job_id[:8]}").start()
        return _json_bytes(
            {
                "success": True,
                "job_id": job_id,
                "status": "queued",
                "name": safe_name,
            }
        )

    if path == "/api/signals/binance-square/config" and method == "GET":
        from signals.binance_square.cycle_watcher import status as bs_cycle_status
        from signals.binance_square.store import load_config, load_state

        st = load_state()
        return _json_bytes(
            {
                "success": True,
                "config": load_config(),
                "cycle": bs_cycle_status(),
                "state": {
                    "last_run_at": st.get("last_run_at") or "",
                    "post_count": len(st.get("last_posts") or []),
                    "seen_count": len(st.get("seen_hrefs") or []),
                },
            }
        )

    if path == "/api/signals/binance-square/config" and method == "POST":
        from signals.binance_square.cycle_watcher import (
            set_cycle as set_bs_cycle,
            start_cycle_watcher as start_bs_cycle_watcher,
        )
        from signals.binance_square.store import load_config, save_config

        cfg = load_config()
        for key in (
            "debugger_url",
            "backfill_range",
            "cutoff_hours",
            "max_posts_per_profile",
            "try_bapi_first",
            "replay_whisper_auto",
            "replay_whisper_max_days",
            "cycle_enabled",
            "cycle_min_minutes",
            "cycle_max_minutes",
            "first_crawl_hours",
            "cycle_cutoff_hours",
            "last_crawl_at",
        ):
            if key in body:
                cfg[key] = body[key]
        if "profiles" in body and isinstance(body.get("profiles"), list):
            cfg["profiles"] = body["profiles"]
        saved = save_config(cfg)
        if "cycle_enabled" in (body or {}):
            set_bs_cycle(bool(saved.get("cycle_enabled")))
        elif saved.get("cycle_enabled"):
            start_bs_cycle_watcher(force=True)
        from signals.binance_square.cycle_watcher import status as bs_cycle_status

        return _json_bytes({"success": True, "config": saved, "cycle": bs_cycle_status()})

    if path == "/api/signals/binance-square/cycle" and method == "GET":
        from signals.binance_square.cycle_watcher import status as bs_cycle_status

        return _json_bytes({"success": True, "cycle": bs_cycle_status()})

    if path == "/api/signals/binance-square/cycle" and method == "POST":
        from signals.binance_square.cycle_watcher import set_cycle as set_bs_cycle
        from signals.binance_square.cycle_watcher import status as bs_cycle_status

        enabled = bool(body.get("enabled", body.get("cycle_enabled", False)))
        st = set_bs_cycle(enabled)
        return _json_bytes({"success": True, "cycle": st or bs_cycle_status()})

    if path == "/api/signals/binance-square/sync-cards" and method == "POST":
        from signals.binance_square.cards_sync import ensure_binance_cards_materialized

        result = ensure_binance_cards_materialized()
        return _json_bytes({"success": True, **result})

    if path == "/api/signals/binance-square/posts" and method == "GET":
        from signals.binance_square.store import apply_binance_time_filter, load_config, load_state, save_state

        from signals.binance_square.cards_sync import ensure_binance_cards_materialized

        ensure_binance_cards_materialized()
        st = load_state()
        raw_pool = st.get("last_posts_raw") or st.get("last_posts") or []
        if not isinstance(raw_pool, list):
            raw_pool = []
        full = list(raw_pool)
        if any(isinstance(p, dict) and not p.get("signal") for p in full):
            from signals.binance_square.enrich import fill_missing_signals_heuristic

            full = fill_missing_signals_heuristic(full)
            st["last_posts"] = full[:200]
            save_state(st)
        posts = full
        cfg = load_config()
        range_raw = (query.get("backfill_range") or query.get("range") or [None])[0]
        hours_raw = (query.get("cutoff_hours") or query.get("cutoff") or [None])[0]
        br = str(range_raw).strip() if range_raw not in (None, "") else None
        ch = None
        if hours_raw not in (None, ""):
            try:
                ch = float(hours_raw)
            except (TypeError, ValueError):
                ch = None
        if not br and not ch:
            br = str(cfg.get("backfill_range") or "").strip() or None
        posts = apply_binance_time_filter(
            posts, backfill_range=br, cutoff_hours=ch, cfg=cfg
        )
        return _json_bytes(
            {
                "success": True,
                "posts": posts,
                "last_run_at": st.get("last_run_at") or "",
                "backfill_range": br or cfg.get("backfill_range") or "",
                "cutoff_hours": ch if ch is not None else cfg.get("cutoff_hours"),
            }
        )

    if path == "/api/signals/binance-square/clear-cache" and method == "POST":
        from signals.binance_square.cache import clear_binance_square_cache

        profile_ids = body.get("profile_ids") or body.get("profiles")
        if isinstance(profile_ids, str):
            profile_ids = [
                x.strip() for x in profile_ids.replace(",", " ").split() if x.strip()
            ]
        if profile_ids is not None and not isinstance(profile_ids, list):
            profile_ids = None
        result = clear_binance_square_cache(profile_ids if profile_ids else None)
        return _json_bytes(result)

    if path == "/api/signals/binance-square/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]

        from signals.control import RunControl, register, unregister

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress_bs(msg: str) -> None:
            text = str(msg or "")[:800]
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:280],
                logs=list(log_buf[-160:]),
                control_status=st,
            )

        def _worker_bs() -> None:
            try:
                from signals.binance_square.crawl import run_binance_square_fetch

                _set_job(
                    job_id,
                    status="running",
                    type="binance_square_signals",
                    message="币安 Square 抓取开始…",
                    logs=[],
                    control_status="running",
                    started_at=datetime.now().isoformat(timespec="seconds"),
                )
                profile_ids = body.get("profile_ids") or body.get("profiles")
                if isinstance(profile_ids, str):
                    profile_ids = [
                        x.strip() for x in profile_ids.replace(",", " ").split() if x.strip()
                    ]
                rt_inc = body.get("realtime_incremental")
                if rt_inc is None:
                    rt_inc = body.get("realtime")
                realtime_incremental = bool(rt_inc)
                result = run_binance_square_fetch(
                    profile_ids=profile_ids if isinstance(profile_ids, list) else None,
                    debugger_url=str(body.get("debugger_url") or "").strip() or None,
                    backfill_range=body.get("backfill_range") or body.get("range"),
                    cutoff_hours=body.get("cutoff_hours"),
                    max_posts_per_profile=body.get("max_posts_per_profile"),
                    try_bapi=body.get("try_bapi_first"),
                    progress=_progress_bs,
                    control=ctl,
                    realtime_incremental=realtime_incremental,
                )
                aborted = bool(result.get("aborted"))
                ok = bool(result.get("success"))
                whisper_jobs: List[Dict[str, str]] = []
                if ok:
                    from signals.binance_square.store import load_config as load_bs_cfg
                    from signals.binance_square.replay_whisper import start_replay_whisper_jobs

                    bs_cfg = load_bs_cfg()
                    auto_whisper = bs_cfg.get("replay_whisper_auto")
                    if auto_whisper is None:
                        auto_whisper = bool(body.get("replay_whisper_auto"))
                    if auto_whisper:
                        from signals.binance_square.replay_whisper import posts_with_replay

                        posts = result.get("posts") if isinstance(result.get("posts"), list) else []
                        try:
                            max_days = float(bs_cfg.get("replay_whisper_max_days") or 2)
                        except (TypeError, ValueError):
                            max_days = 2.0
                        eligible = posts_with_replay(posts, max_age_days=max_days)
                        _progress_bs(
                            f"直播回放：近 {max_days:g} 天内 {len(eligible)} 条可转写"
                            f"（共扫描 {len(posts)} 条）…"
                        )
                        whisper_jobs = start_replay_whisper_jobs(
                            posts,
                            set_job=_set_job,
                            max_age_days=max_days,
                        )
                        if whisper_jobs:
                            _progress_bs(f"已提交 {len(whisper_jobs)} 个 WhisprRT 转写任务")
                        else:
                            _progress_bs(f"无近 {max_days:g} 天内的直播回放，跳过转写")
                    result["whisper_jobs"] = whisper_jobs
                if aborted:
                    final_status = "cancelled"
                elif ok:
                    final_status = "done"
                else:
                    final_status = "error"
                _set_job(
                    job_id,
                    status=final_status,
                    message=(
                        result.get("message")
                        or (
                            f"完成 · {result.get('total', 0)} 条"
                            f"（新增 {result.get('new_count', 0)}）"
                            + (
                                f" · 转写 {len(whisper_jobs)} 个"
                                if ok and whisper_jobs
                                else ""
                            )
                        )
                        if ok or aborted
                        else str(result.get("error") or "失败")
                    ),
                    result=result,
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                unregister(job_id)

        _set_job(job_id, status="queued", type="binance_square_signals", message="排队中…")
        threading.Thread(target=_worker_bs, daemon=True, name=f"bs-square-{job_id[:8]}").start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/signals/binance-copy/config" and method == "GET":
        from signals.binance_copy_trading.cycle_watcher import status as bct_cycle_status
        from signals.binance_copy_trading.stats import (
            normalize_summary_range,
            summary_from_state,
        )
        from signals.binance_copy_trading.store import StoreBusyError, load_config, load_state

        range_raw = (query.get("range") or query.get("backfill_range") or [""])[0]
        range_key = normalize_summary_range(range_raw)
        try:
            st = load_state()
            cfg = load_config()
        except StoreBusyError as e:
            return _json_bytes({"success": False, "error": str(e)}, status=503)
        return _json_bytes(
            {
                "success": True,
                "config": cfg,
                "state": st,
                "round_trip_summary": summary_from_state(st, range_key=range_key),
                "cycle": bct_cycle_status(),
            }
        )

    if path == "/api/signals/binance-copy/config" and method == "POST":
        from signals.binance_copy_trading.cycle_watcher import (
            set_cycle as set_bct_cycle,
            start_cycle_watcher as start_bct_cycle,
            status as bct_cycle_status,
        )
        from signals.binance_copy_trading.store import load_config, save_config

        cfg = load_config()
        for key in (
            "backfill_range",
            "max_records_per_lead",
            "scroll_rounds",
            "cycle_cutoff_hours",
            "persist_cards",
            "push_enabled",
            "debugger_url",
        ):
            if key in body:
                cfg[key] = body[key]
        if "cycle_enabled" in body:
            cfg["cycle_enabled"] = bool(body["cycle_enabled"])
        leads = body.get("leads")
        if isinstance(leads, list) and leads:
            cfg["leads"] = leads
        saved = save_config(cfg)
        if "cycle_enabled" in body:
            set_bct_cycle(bool(saved.get("cycle_enabled")))
        elif saved.get("cycle_enabled"):
            start_bct_cycle(force=True)
        return _json_bytes(
            {"success": True, "config": saved, "cycle": bct_cycle_status()}
        )

    if path == "/api/signals/binance-copy/excursions" and method == "GET":
        from signals.binance_copy_trading.round_trips import pair_round_trips
        from signals.binance_copy_trading.settlement import _is_copy_card, card_to_pair_record
        from signals.binance_copy_trading.trip_path_excursion import build_lead_excursion_report
        from signals.card_db import _row_to_card, connect, init_db

        lead = str((query.get("lead_id") or query.get("lead") or [""])[0]).strip()
        if not lead:
            return _json_bytes({"success": False, "error": "lead_id required"}, status=400)
        from_raw = str((query.get("from") or query.get("from_dt") or [""])[0]).strip()
        to_raw = str((query.get("to") or query.get("to_dt") or [""])[0]).strip()

        def _ms_local(s: str) -> int:
            from datetime import timedelta, timezone as tz

            sh = tz(timedelta(hours=8))
            for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                try:
                    dt = datetime.strptime(s, fmt).replace(tzinfo=sh)
                    return int(dt.timestamp() * 1000)
                except ValueError:
                    continue
            return 0

        from_ms = _ms_local(from_raw) if from_raw else 0
        to_ms = _ms_local(to_raw) + 86_400_000 - 1 if to_raw else 0

        list_id = f"binance:copy:{lead}"
        init_db()
        with connect() as conn:
            rows = conn.execute(
                "SELECT * FROM signal_cards WHERE list_id=? ORDER BY created_at_ts",
                (list_id,),
            ).fetchall()
        cards = [_row_to_card(r) for r in rows if _is_copy_card(_row_to_card(r))]
        records = [card_to_pair_record(c) for c in cards]
        for rec in records:
            rec["lead_id"] = lead
        trips = pair_round_trips(records)
        report = build_lead_excursion_report(
            trips,
            lead_id=lead,
            from_exit_ms=from_ms or None,
            to_exit_ms=to_ms or None,
        )
        report["success"] = True
        return _json_bytes(report)

    if path == "/api/signals/binance-copy/cycle" and method == "GET":
        from signals.binance_copy_trading.cycle_watcher import status as bct_cycle_status
        from signals.binance_copy_trading.store import StoreBusyError

        try:
            cycle = bct_cycle_status()
        except StoreBusyError as e:
            return _json_bytes({"success": False, "error": str(e)}, status=503)
        return _json_bytes({"success": True, "cycle": cycle})

    if path == "/api/signals/binance-copy/cycle" and method == "POST":
        from signals.binance_copy_trading.cycle_watcher import (
            set_cycle as set_bct_cycle,
            status as bct_cycle_status,
        )

        enabled = bool(body.get("enabled", body.get("cycle_enabled", False)))
        st = set_bct_cycle(enabled)
        return _json_bytes({"success": True, "cycle": st or bct_cycle_status()})

    if path == "/api/signals/binance-copy/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]

        from signals.control import RunControl, register, unregister

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress_bct(msg: str) -> None:
            text = str(msg or "")[:800]
            log_buf.append(text)
            if len(log_buf) > 400:
                del log_buf[:120]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:280],
                logs=list(log_buf[-160:]),
                control_status=st,
            )

        def _worker_bct() -> None:
            try:
                from signals.binance_copy_trading.crawl import run_copy_trading_fetch

                _set_job(
                    job_id,
                    status="running",
                    type="binance_copy_trading",
                    message="币安带单抓取开始…",
                    logs=[],
                    control_status="running",
                    started_at=datetime.now().isoformat(timespec="seconds"),
                )
                lead_ids = body.get("lead_ids") or body.get("leads")
                if isinstance(lead_ids, str):
                    lead_ids = [
                        x.strip() for x in lead_ids.replace(",", " ").split() if x.strip()
                    ]
                if lead_ids is not None and not isinstance(lead_ids, list):
                    lead_ids = None
                rt_inc = body.get("realtime_incremental")
                if rt_inc is None:
                    rt_inc = body.get("realtime")
                realtime_incremental = bool(rt_inc)
                result = run_copy_trading_fetch(
                    lead_ids=lead_ids if isinstance(lead_ids, list) else None,
                    debugger_url=str(body.get("debugger_url") or "").strip() or None,
                    backfill_range=body.get("backfill_range") or body.get("range"),
                    cutoff_hours=body.get("cutoff_hours"),
                    max_records_per_lead=body.get("max_records_per_lead"),
                    scroll_rounds=body.get("scroll_rounds"),
                    persist_cards=body.get("persist_cards"),
                    push_cards=body.get("push_enabled"),
                    progress=_progress_bct,
                    control=ctl,
                    realtime_incremental=realtime_incremental,
                )
                ok = bool(result.get("success"))
                _set_job(
                    job_id,
                    status="done" if ok else "error",
                    message=result.get("message") or result.get("error") or ("完成" if ok else "失败"),
                    result=result,
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-200:]),
                    control_status=ctl.status(),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                unregister(job_id)

        _set_job(job_id, status="queued", type="binance_copy_trading", message="排队中…")
        threading.Thread(
            target=_worker_bct, daemon=True, name=f"bct-{job_id[:8]}"
        ).start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/signals/user/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]

        from signals.control import RunControl, register, unregister
        from signals.push import resolve_blogger_targets

        handles_raw = body.get("handles") or body.get("blogger_ids") or body.get("ids") or []
        if isinstance(handles_raw, str):
            handles_raw = [x.strip() for x in handles_raw.replace(",", " ").split() if x.strip()]
        if not isinstance(handles_raw, list):
            handles_raw = []
        targets = resolve_blogger_targets(
            handles=handles_raw,
            profile_url=str(
                body.get("profile_url")
                or body.get("user_url")
                or body.get("user_handle")
                or ""
            ),
            user_handle=str(body.get("user_handle") or ""),
        )
        if not targets:
            return _json_bytes({"success": False, "error": "请选择博主或填写链接/@handle"}, 400)

        ctl = register(job_id, RunControl(job_id))
        log_buf: List[str] = []

        def _progress_u(msg: str) -> None:
            text = str(msg or "")[:800]
            try:
                from utils.stdio_encoding import safe_print, sanitize_for_console

                safe_print(f" [signals-user] {sanitize_for_console(text)}")
            except Exception:
                print(f"[signals-user] {text}", flush=True)
            log_buf.append(text)
            if len(log_buf) > 500:
                del log_buf[:150]
            st = ctl.status()
            _set_job(
                job_id,
                status="paused" if st == "paused" else "running",
                message=text[:300],
                logs=list(log_buf[-160:]),
                control_status=st,
            )

        def _worker_user() -> None:
            try:
                from utils.stdio_encoding import safe_print

                safe_print("=" * 60)
                names = "、".join(f"@{t['id']}" for t in targets)
                safe_print(f" [signals-user] 博主回溯 · 开始（{len(targets)}）：{names}")
                safe_print("=" * 60)
            except Exception:
                pass
            _set_job(
                job_id,
                status="running",
                type="signals_user",
                message=f"开始抓取 {len(targets)} 位博主…",
                logs=[],
                control_status="running",
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                from signals.pipeline import run_user_signal_pipeline

                batch_results: List[Dict[str, Any]] = []
                all_item_logs: List[Dict[str, Any]] = []
                aborted = False
                last_result: Dict[str, Any] = {}
                for i, target in enumerate(targets, 1):
                    if ctl.is_stopped():
                        aborted = True
                        _progress_u(f"用户终止于批量进度 {i - 1}/{len(targets)}")
                        break
                    _progress_u(
                        f"======== 批量 {i}/{len(targets)} · @{target['id']}"
                        f"（{target.get('name') or target['id']}） ========"
                    )
                    result = run_user_signal_pipeline(
                        profile_url=str(target.get("profile_url") or ""),
                        user_handle=str(target.get("id") or ""),
                        weeks=body.get("weeks"),
                        backfill_range=body.get("backfill_range") or body.get("range"),
                        max_tweets=body.get("max_tweets"),
                        progress=_progress_u,
                        control=ctl,
                    )
                    last_result = result
                    batch_results.append(
                        {
                            "id": target["id"],
                            "name": target.get("name") or target["id"],
                            "success": bool(result.get("success")),
                            "aborted": bool(result.get("aborted")),
                            "fetched": result.get("fetched"),
                            "parsed": result.get("parsed"),
                            "trade_count": result.get("trade_count"),
                            "message": result.get("message") or result.get("error") or "",
                        }
                    )
                    for ilog in result.get("item_logs") or []:
                        if isinstance(ilog, dict):
                            all_item_logs.append(ilog)
                    if result.get("aborted"):
                        aborted = True
                        break
                    if not result.get("success"):
                        _progress_u(
                            f"@{target['id']} 失败：{result.get('error') or result.get('message') or '未知错误'}"
                        )

                ok_n = sum(1 for r in batch_results if r.get("success") and not r.get("aborted"))
                fail_n = sum(1 for r in batch_results if not r.get("success") and not r.get("aborted"))
                if aborted:
                    final_status = "cancelled"
                elif fail_n and not ok_n:
                    final_status = "error"
                else:
                    final_status = "done"
                if len(targets) == 1 and last_result:
                    msg = last_result.get("message") or last_result.get("error") or "完成"
                    result_payload = {
                        k: last_result.get(k)
                        for k in (
                            "handle",
                            "profile_url",
                            "scope_id",
                            "backfill_range",
                            "range_label",
                            "since",
                            "fetched",
                            "candidates",
                            "parsed",
                            "skipped",
                            "trade_count",
                            "reused_cache",
                            "window",
                            "push",
                            "message",
                            "error",
                            "aborted",
                            "item_logs",
                        )
                        if k in last_result
                    }
                else:
                    fail_rows = [
                        r for r in batch_results if not r.get("success") and not r.get("aborted")
                    ]
                    fail_detail = "；".join(
                        f"@{r.get('id')}: {(r.get('message') or '未知错误')[:120]}"
                        for r in fail_rows
                    )
                    msg = (
                        f"批量完成：成功 {ok_n}/{len(targets)}"
                        + (f" · 失败 {fail_n}" if fail_n else "")
                        + (" · 已终止" if aborted else "")
                    )
                    if fail_detail:
                        msg = f"{msg} · {fail_detail}"
                        _progress_u("")
                        _progress_u("======== 批量失败明细 ========")
                        for r in fail_rows:
                            _progress_u(
                                f"✗ @{r.get('id')}（{r.get('name') or r.get('id')}）："
                                f"{r.get('message') or '未知错误'}"
                            )
                    _progress_u(msg)
                    result_payload = {
                        "batch": True,
                        "targets": [t["id"] for t in targets],
                        "items": batch_results,
                        "ok": ok_n,
                        "failed": fail_n,
                        "aborted": aborted,
                        "failures": [
                            {
                                "id": r.get("id"),
                                "name": r.get("name"),
                                "error": r.get("message") or "未知错误",
                            }
                            for r in fail_rows
                        ],
                        "item_logs": all_item_logs[-200:],
                        "message": msg,
                        "backfill_range": body.get("backfill_range") or body.get("range"),
                    }
                _set_job(
                    job_id,
                    status=final_status,
                    message=msg,
                    logs=list(log_buf[-160:]),
                    control_status=ctl.status(),
                    result=result_payload,
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    logs=list(log_buf[-160:]),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                unregister(job_id)

        _set_job(
            job_id,
            status="queued",
            type="signals_user",
            message="排队中…",
            logs=[],
            control_status="running",
        )
        threading.Thread(target=_worker_user, daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id, "targets": [t["id"] for t in targets]})

    if path == "/api/signals/user/clear-cache" and method == "POST":
        from signals.push import resolve_blogger_targets
        from signals.store import clear_user_cache

        handles_raw = body.get("handles") or body.get("blogger_ids") or body.get("ids") or []
        if isinstance(handles_raw, str):
            handles_raw = [x.strip() for x in handles_raw.replace(",", " ").split() if x.strip()]
        if not isinstance(handles_raw, list):
            handles_raw = []
        targets = resolve_blogger_targets(
            handles=handles_raw,
            profile_url=str(
                body.get("profile_url")
                or body.get("user_url")
                or body.get("user_handle")
                or ""
            ),
            user_handle=str(body.get("user_handle") or ""),
        )
        if not targets:
            return _json_bytes({"success": False, "error": "请选择博主或填写有效的博主 handle"}, 400)
        cleared = []
        total_removed = 0
        for t in targets:
            result = clear_user_cache(t["id"])
            if result.get("success"):
                n = int(result.get("removed_cards") or 0)
                total_removed += n
                cleared.append({"id": t["id"], "removed_cards": n})
            else:
                return _json_bytes(result, 400)
        names = "、".join(f"@{c['id']}" for c in cleared)
        return _json_bytes(
            {
                "success": True,
                "cleared": cleared,
                "removed_cards": total_removed,
                "message": f"已清除 {names} 缓存共 {total_removed} 条",
            }
        )

    if path == "/api/signals/control" and method == "POST":
        from signals.control import control_action, get as get_sig_ctl

        action = str(body.get("action") or "").strip().lower()
        job_id = str(body.get("job_id") or "").strip()
        out = control_action(job_id, action)
        if not out.get("success"):
            return _json_bytes(out, 400)
        jid = str(out.get("job_id") or job_id)
        ctl = get_sig_ctl(jid)
        st = (ctl.status() if ctl else out.get("status")) or ""
        if jid:
            if st == "paused":
                _set_job(jid, status="paused", control_status="paused", message="已暂停")
            elif action in ("resume", "continue"):
                _set_job(jid, status="running", control_status="running", message="已继续")
            elif action in ("stop", "cancel", "abort"):
                _set_job(jid, control_status="stopped", message="正在终止…")
        return _json_bytes(out)

    if path == "/api/signals/media" and method == "GET":
        import mimetypes

        from signals.store import resolve_media

        rel = (query.get("rel") or [""])[0].strip()
        try:
            fpath = resolve_media(rel)
            if not fpath.is_file():
                return _json_bytes({"success": False, "error": "文件不存在"}, 404)
            data = fpath.read_bytes()
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            return data, 200, ctype
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/signals/cards/ws-config" and method == "GET":
        from signals.cards_api import ws_config

        return _json_bytes({"success": True, **ws_config()})

    if path == "/api/signals/cards/remote" and method == "GET":
        from signals.cards_api import fetch_cards
        from signals.push import resolve_channel

        try:
            days = int((query.get("days") or ["7"])[0])
        except Exception:
            days = 7
        channel_id = (query.get("channelId") or query.get("channel_id") or [""])[0]
        symbol = (query.get("symbol") or query.get("coin") or [""])[0]
        sources = (query.get("sources") or query.get("source") or ["x"])[0]
        try:
            limit = int((query.get("limit") or ["200"])[0])
        except Exception:
            limit = 200
        handle = (query.get("handle") or [""])[0]
        if handle and not channel_id:
            ch = resolve_channel(str(handle))
            channel_id = ch.get("channelId") or ""
        result = fetch_cards(
            days=days,
            channel_id=str(channel_id or ""),
            symbol=str(symbol or ""),
            sources=str(sources or "x"),
            limit=limit,
        )
        if not result.get("success"):
            code = 502
            payload = {
                "success": False,
                **result,
                "message": result.get("hint") or result.get("error") or "Cards API 不可用",
            }
            return _json_bytes(payload, code)
        return _json_bytes({"success": True, **result})

    if path == "/api/signals/cards/validate" and method == "POST":
        from signals.cards_api import start_validate

        signals = body.get("signals")
        if signals is None:
            signals = body.get("items") or body.get("coins") or body.get("list")
        if not isinstance(signals, list):
            signals = None
        mock_flag = bool(body.get("mock"))
        try:
            mock_count = int(body.get("mockCount") or body.get("mock_count") or 8)
        except Exception:
            mock_count = 8
        if mock_flag:
            result = start_validate(mock=True, mock_count=mock_count)
        elif signals:
            result = start_validate(signals=signals)
        else:
            result = {
                "success": False,
                "error": "请提供 signals[] 或使用回测入口",
            }
        code = 202 if result.get("success") else (503 if result.get("status_code") == 503 else 400)
        return _json_bytes({"success": bool(result.get("success")), **result}, code)

    if path.startswith("/api/signals/cards/validate/") and method == "GET":
        from signals.cards_api import poll_validate

        job_id = path.split("/api/signals/cards/validate/", 1)[-1].strip("/")
        result = poll_validate(job_id)
        code = 200 if result.get("success") else 404
        return _json_bytes(result, code)

    if path == "/api/signals/cards/backtest" and method == "POST":
        from signals.cards_api import start_local_backtest

        signals = body.get("signals")
        if signals is None:
            signals = body.get("items") or body.get("coins") or body.get("list")
        if not isinstance(signals, list):
            signals = []
        result = start_local_backtest(
            signals=signals,
            handle=str(body.get("handle") or ""),
            list_id=str(body.get("list_id") or ""),
        )
        code = 202 if result.get("success") else 400
        return _json_bytes(result, code)

    if path == "/api/signals/cards/reparse" and method == "POST":
        from signals.reparse import reparse_local_card

        tweet_id = str(body.get("tweet_id") or body.get("tweetId") or "")
        text = body.get("text")
        supplement = str(body.get("supplement") or "")
        result = reparse_local_card(tweet_id, text=text, supplement=supplement)
        code = 200 if result.get("success") else 400
        return _json_bytes(result, code)
    return None

