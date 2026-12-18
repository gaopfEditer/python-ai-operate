# coding=utf-8
"""帖子库 / 抓取任务 API（自 app.py 拆分）。"""

from __future__ import annotations

import re
import sys
import threading
import uuid
from typing import Any, Dict, List, Optional


def handle(
    method: str,
    path: str,
    query: Dict[str, List[str]],
    body: Dict[str, Any],
    headers: Optional[Any] = None,
) -> Optional[tuple[bytes, int, str]]:
    from console.app import (
        PROJECT_ROOT,
        _CRAWL_TASKS,
        _CRAWL_TASKS_LOCK,
        _collect_post_stats,
        _delete_crawl_task,
        _entry_public_meta,
        _find_post_entry,
        _find_post_ref,
        _flatten_posts,
        _get_job,
        _interleave_by_platform,
        _json_bytes,
        _load_posts_state,
        _normalize_tags,
        _platform_display_name,
        _public_task_view,
        _resume_crawl_task,
        _run_crawl_job,
        _run_task_once,
        _save_posts_state,
        _set_job,
        _start_crawl_task,
        _stop_crawl_task,
        _update_crawl_task,
    )

    if path == "/api/platforms/crawl":
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from crawler.index import CONFIG

        platforms = CONFIG.get("PLATFORMS") or []
        return _json_bytes({"success": True, "platforms": platforms})

    if path == "/api/platforms/publish" and method == "GET":
        fallback = [
            {"id": "binance_square", "name": "币安广场", "enabled": True, "type": "binance_square"},
            {"id": "okx", "name": "OKX", "enabled": True, "type": "okx"},
            {"id": "bitget", "name": "Bitget", "enabled": True, "type": "bitget"},
            {"id": "gate", "name": "Gate 广场", "enabled": True, "type": "gate"},
            {"id": "reddit", "name": "Reddit", "enabled": True, "type": "reddit"},
            {"id": "x", "name": "X / Twitter", "enabled": True, "type": "x"},
        ]
        try:
            if str(PROJECT_ROOT) not in sys.path:
                sys.path.insert(0, str(PROJECT_ROOT))
            from public.index import list_platforms

            platforms = list_platforms() or []
            if not platforms:
                platforms = fallback
            return _json_bytes({"success": True, "platforms": platforms})
        except Exception as e:
            return _json_bytes({"success": True, "platforms": fallback, "warning": str(e)})

    if path == "/api/posts" and method == "GET":
        keyword = (query.get("keyword") or [""])[0]
        platform = (query.get("platform") or [""])[0]
        view = (query.get("view") or ["all"])[0]
        tag = (query.get("tag") or [""])[0]
        try:
            limit = int((query.get("limit") or ["100"])[0])
        except Exception:
            limit = 100
        state = _load_posts_state()
        rows = _flatten_posts(
            state, keyword=keyword, platform=platform, view=view, tag=tag
        )
        # 未指定平台时按来源混排，避免全是 X
        if not (platform or "").strip():
            items = _interleave_by_platform(rows, max(1, limit))
        else:
            items = rows[: max(1, limit)]
        matched_platform_counts: Dict[str, int] = defaultdict(int)
        for row in rows:
            matched_platform_counts[str(row.get("platform_id") or "unknown")] += 1
        matched_platforms = [
            {
                "id": pid,
                "name": _platform_display_name(pid, state.get("platform_labels") or {}),
                "count": count,
            }
            for pid, count in sorted(
                matched_platform_counts.items(), key=lambda x: (-x[1], x[0])
            )
        ]
        try:
            from utils.summary_zh import generate_zh_summary

            dirty = False
            for row in items:
                if str(row.get("summary") or "").strip():
                    continue
                title = str(row.get("title") or "")
                raw = str(row.get("raw") or row.get("content") or "")
                if not (title or raw):
                    continue
                summary = generate_zh_summary(title, raw)
                if not summary:
                    continue
                row["summary"] = summary
                entry = _find_post_entry(
                    state, str(row.get("platform_id") or ""), str(row.get("key") or "")
                )
                if isinstance(entry, dict):
                    entry["summary"] = summary
                    dirty = True
            if dirty:
                try:
                    _save_posts_state(state)
                except Exception:
                    pass
        except Exception:
            pass
        return _json_bytes(
            {
                "success": True,
                "generated_at": state.get("generated_at") or "",
                "total": len(rows),
                "items": items,
                "view": view,
                "tag": tag,
                "matched_platforms": matched_platforms,
                "platform": platform,
                **_collect_post_stats(state),
            }
        )

    if path == "/api/posts/stats" and method == "GET":
        state = _load_posts_state()
        stats = _collect_post_stats(state)
        return _json_bytes(
            {
                "success": True,
                "generated_at": state.get("generated_at") or "",
                **stats,
            }
        )

    if path == "/api/posts/meta" and method == "POST":
        platform_id = str(body.get("platform_id") or "").strip()
        key = str(body.get("key") or body.get("href") or "").strip()
        href = str(body.get("href") or "").strip()
        action = str(body.get("action") or "").strip().lower()
        if not key and not href:
            return _json_bytes({"success": False, "error": "缺少 key 或 href"}, 400)
        if action not in {
            "archive",
            "unarchive",
            "toggle_archive",
            "watch_later",
            "unwatch_later",
            "toggle_watch_later",
            "set_tags",
            "add_tags",
            "remove_tags",
            "clear_tags",
        }:
            return _json_bytes({"success": False, "error": f"不支持的 action: {action}"}, 400)

        state = _load_posts_state()
        found_plat, found_key, entry = _find_post_ref(
            state, platform_id=platform_id, key=key, href=href
        )
        if not isinstance(entry, dict) or not found_plat or not found_key:
            return _json_bytes({"success": False, "error": "未找到该帖子"}, 404)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tags = _normalize_tags(entry.get("tags"))

        if action == "archive":
            entry["archived"] = True
            entry["archived_at"] = now
        elif action == "unarchive":
            entry["archived"] = False
            entry.pop("archived_at", None)
        elif action == "toggle_archive":
            entry["archived"] = not bool(entry.get("archived"))
            if entry["archived"]:
                entry["archived_at"] = now
            else:
                entry.pop("archived_at", None)
        elif action == "watch_later":
            entry["watch_later"] = True
            entry["watch_later_at"] = now
        elif action == "unwatch_later":
            entry["watch_later"] = False
            entry.pop("watch_later_at", None)
        elif action == "toggle_watch_later":
            entry["watch_later"] = not bool(entry.get("watch_later"))
            if entry["watch_later"]:
                entry["watch_later_at"] = now
            else:
                entry.pop("watch_later_at", None)
        elif action == "set_tags":
            tags = _normalize_tags(body.get("tags"))
            entry["tags"] = tags
            entry["tags_updated_at"] = now
        elif action == "add_tags":
            extra = _normalize_tags(body.get("tags"))
            if not extra:
                return _json_bytes({"success": False, "error": "标签不能为空"}, 400)
            merged = list(tags)
            seen = {t.lower() for t in merged}
            for t in extra:
                if t.lower() not in seen:
                    merged.append(t)
                    seen.add(t.lower())
            tags = merged[:30]
            entry["tags"] = tags
            entry["tags_updated_at"] = now
        elif action == "remove_tags":
            remove = {t.lower() for t in _normalize_tags(body.get("tags"))}
            if not remove:
                return _json_bytes({"success": False, "error": "未指定要移除的标签"}, 400)
            tags = [t for t in tags if t.lower() not in remove]
            entry["tags"] = tags
            entry["tags_updated_at"] = now
        elif action == "clear_tags":
            entry["tags"] = []
            entry["tags_updated_at"] = now

        try:
            _save_posts_state(state)
        except Exception as e:
            return _json_bytes({"success": False, "error": f"保存失败: {e}"}, 500)

        stats = _collect_post_stats(state)
        return _json_bytes(
            {
                "success": True,
                "item": _entry_public_meta(found_plat, found_key, entry),
                "counts": stats["counts"],
                "tags": stats["tags"],
            }
        )

    if path == "/api/crawl" and method == "POST":
        keyword = str(body.get("keyword") or "").strip()
        expand = bool(body.get("expand", True)) if keyword else False
        platforms = body.get("platforms")
        if isinstance(platforms, str):
            platforms = [p.strip() for p in re.split(r"[,，;；|\s]+", platforms) if p.strip()]
        elif not isinstance(platforms, list):
            platforms = ["x-cdp", "reddit", "telegram"]
        else:
            platforms = [str(p).strip() for p in platforms if str(p).strip()]

        scheduled = bool(body.get("scheduled") or body.get("task") or body.get("recurring"))
        if scheduled:
            if not keyword:
                return _json_bytes({"success": False, "error": "任务化抓取需要填写关键词"}, 400)
            try:
                interval_min = int(body.get("interval_min") or 30)
            except Exception:
                interval_min = 30
            try:
                jitter_min = int(body.get("jitter_min") or 10)
            except Exception:
                jitter_min = 10
            try:
                daily_hour = int(body.get("daily_hour") if body.get("daily_hour") is not None else 9)
            except Exception:
                daily_hour = 9
            schedule_mode = str(body.get("schedule_mode") or "interval").strip().lower()
            task = _start_crawl_task(
                keyword=keyword,
                interval_min=interval_min,
                jitter_min=jitter_min,
                expand=expand,
                platforms=platforms,
                run_now=bool(body.get("run_now", True)),
                schedule_mode=schedule_mode,
                daily_hour=daily_hour,
                name=str(body.get("name") or ""),
                note=str(body.get("note") or ""),
                reuse=bool(body.get("reuse", True)),
            )
            return _json_bytes(
                {
                    "success": True,
                    "scheduled": True,
                    "task": task,
                    "job_id": task.get("last_job_id"),
                }
            )

        job_id = uuid.uuid4().hex[:12]
        _set_job(
            job_id,
            status="queued",
            message="任务已排队",
            keyword=keyword,
            expand=expand,
            platforms=platforms,
        )
        t = threading.Thread(
            target=_run_crawl_job,
            args=(job_id, keyword, expand, platforms, None),
            daemon=True,
        )
        t.start()
        return _json_bytes({"success": True, "job_id": job_id, "scheduled": False})

    if path == "/api/keywords/expand" and method == "POST":
        keyword = str(body.get("keyword") or "").strip()
        if not keyword:
            return _json_bytes({"success": False, "error": "请填写关键词"}, 400)
        from console.keyword_expand import expand_keyword

        return _json_bytes(expand_keyword(keyword))

    if path == "/api/crawl/tasks" and method == "GET":
        status = ((query.get("status") or ["all"])[0] or "all").strip().lower()
        with _CRAWL_TASKS_LOCK:
            items = [_public_task_view(t) for t in _CRAWL_TASKS.values()]
        if status in ("active", "enabled", "running"):
            items = [t for t in items if t.get("enabled")]
        elif status in ("stopped", "disabled", "history"):
            items = [t for t in items if not t.get("enabled")]
        items.sort(
            key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""),
            reverse=True,
        )
        return _json_bytes(
            {
                "success": True,
                "items": items,
                "counts": {
                    "all": len(_CRAWL_TASKS),
                    "active": sum(1 for t in _CRAWL_TASKS.values() if t.get("enabled")),
                    "stopped": sum(1 for t in _CRAWL_TASKS.values() if not t.get("enabled")),
                },
            }
        )

    if path == "/api/crawl/tasks" and method == "POST":
        keyword = str(body.get("keyword") or "").strip()
        if not keyword:
            return _json_bytes({"success": False, "error": "请填写关键词"}, 400)
        platforms = body.get("platforms") or ["x-cdp", "reddit", "telegram"]
        if isinstance(platforms, str):
            platforms = [p.strip() for p in re.split(r"[,，;；|\s]+", platforms) if p.strip()]
        try:
            interval_min = int(body.get("interval_min") or 30)
        except Exception:
            interval_min = 30
        try:
            jitter_min = int(body.get("jitter_min") or 10)
        except Exception:
            jitter_min = 10
        try:
            daily_hour = int(body.get("daily_hour") if body.get("daily_hour") is not None else 9)
        except Exception:
            daily_hour = 9
        task = _start_crawl_task(
            keyword=keyword,
            interval_min=interval_min,
            jitter_min=jitter_min,
            expand=bool(body.get("expand", True)),
            platforms=platforms,
            run_now=bool(body.get("run_now", True)),
            schedule_mode=str(body.get("schedule_mode") or "interval"),
            daily_hour=daily_hour,
            name=str(body.get("name") or ""),
            note=str(body.get("note") or ""),
            reuse=bool(body.get("reuse", True)),
        )
        return _json_bytes({"success": True, "task": task, "job_id": task.get("last_job_id")})

    if path.startswith("/api/crawl/tasks/") and method in ("DELETE", "POST"):
        parts = [p for p in path.split("/api/crawl/tasks/", 1)[1].strip("/").split("/") if p]
        task_id = parts[0] if parts else ""
        action = ""
        if method == "POST":
            action = str(body.get("action") or "").strip().lower()
            if len(parts) > 1:
                action = parts[1].strip().lower() or action
        if method == "DELETE" or action in ("stop", "disable"):
            ok = _stop_crawl_task(task_id)
            if not ok:
                return _json_bytes({"success": False, "error": "任务不存在"}, 404)
            with _CRAWL_TASKS_LOCK:
                task = _CRAWL_TASKS.get(task_id)
                view = _public_task_view(task) if task else {"id": task_id}
            return _json_bytes({"success": True, "stopped": True, "task": view})
        if action in ("start", "resume", "enable"):
            view = _resume_crawl_task(task_id, run_now=bool(body.get("run_now", False)))
            if not view:
                return _json_bytes({"success": False, "error": "任务不存在"}, 404)
            return _json_bytes({"success": True, "task": view, "job_id": view.get("last_job_id")})
        if action in ("run", "run_now", "trigger"):
            job_id = _run_task_once(task_id)
            if job_id is None:
                return _json_bytes({"success": False, "error": "任务不存在"}, 404)
            with _CRAWL_TASKS_LOCK:
                view = _public_task_view(_CRAWL_TASKS[task_id])
            return _json_bytes({"success": True, "job_id": job_id, "task": view})
        if action in ("update", "edit", "patch"):
            view = _update_crawl_task(task_id, body)
            if not view:
                return _json_bytes({"success": False, "error": "任务不存在"}, 404)
            return _json_bytes({"success": True, "task": view})
        if action in ("delete", "remove", "purge"):
            ok = _delete_crawl_task(task_id)
            if not ok:
                return _json_bytes({"success": False, "error": "任务不存在"}, 404)
            return _json_bytes({"success": True, "deleted": True, "id": task_id})
        return _json_bytes({"success": False, "error": "未知操作"}, 400)
    return None
