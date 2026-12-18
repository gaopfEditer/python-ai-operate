# coding=utf-8
"""控制台发布 /api/publish API（自 app.py 拆分）。"""

from __future__ import annotations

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
        _get_job,
        _json_bytes,
        _publish_lock_acquire,
        _publish_lock_release,
        _publish_queue_module,
        _read_article,
        _save_article,
        _set_job,
    )

    if path == "/api/publish/run/active" and method == "GET":
        from console import publish_run as pr

        return pr.active_run_payload(get_job=_get_job)

    if path == "/api/publish/run/control" and method == "POST":
        from console import publish_run as pr

        return pr.control_run(body, set_job=_set_job)

    if path == "/api/publish/run" and method == "POST":
        from console import publish_run as pr

        return pr.start_run(
            body,
            set_job=_set_job,
            get_job=_get_job,
            lock_acquire=_publish_lock_acquire,
            lock_release=_publish_lock_release,
        )

    if path == "/api/publish/history" and method == "GET":
        from console.publish_history_db import list_history

        try:
            page = int((query.get("page") or ["1"])[0])
        except Exception:
            page = 1
        try:
            page_size = int((query.get("page_size") or query.get("limit") or ["24"])[0])
        except Exception:
            page_size = 24
        kind = (query.get("kind") or query.get("filter") or ["all"])[0]
        return _json_bytes(
            {"success": True, **list_history(page=page, page_size=page_size, kind=kind)}
        )

    if path == "/api/publish/history/file" and method == "GET":
        from console.publish_history_db import resolve_history_path
        import mimetypes

        rel = (query.get("rel") or [""])[0].strip()
        try:
            fpath = resolve_history_path(rel)
            if not fpath.is_file():
                return _json_bytes({"success": False, "error": "文件不存在"}, 404)
            data = fpath.read_bytes()
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            return data, 200, ctype
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path.startswith("/api/publish/history/") and method == "GET":
        from console.publish_history_db import get_history

        rid = path[len("/api/publish/history/") :].strip("/")
        if not rid or rid == "file":
            return _json_bytes({"success": False, "error": "缺少 id"}, 400)
        item = get_history(rid)
        if not item:
            return _json_bytes({"success": False, "error": "未找到"}, 404)
        return _json_bytes({"success": True, "item": item})

    if path.startswith("/api/publish/history/") and method == "DELETE":
        from console.publish_history_db import delete_history

        rid = path[len("/api/publish/history/") :].strip("/")
        if not rid:
            return _json_bytes({"success": False, "error": "缺少 id"}, 400)
        ok = delete_history(rid)
        if not ok:
            from console import publish_queue as pq

            ok = pq.delete_item(rid, remove_files=True)
        return _json_bytes({"success": ok, "error": None if ok else "未找到"}, 200 if ok else 404)

    if path == "/api/publish" and method == "POST":
        title = str(body.get("title") or "").strip()
        content = str(body.get("content") or body.get("text") or "").strip()
        file_path = str(body.get("file") or "").strip()
        tags = str(body.get("tags") or "").strip() or None
        platforms = body.get("platforms")
        if isinstance(platforms, str):
            platforms = [p.strip() for p in platforms.split(",") if p.strip()]
        if not isinstance(platforms, list):
            platforms = None

        media_paths = []
        try:
            pq = _publish_queue_module()
            media_paths = pq.resolve_publish_media(body)
        except ValueError as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)
        except Exception as e:
            return _json_bytes({"success": False, "error": f"媒体处理失败: {e}"}, 500)

        if file_path and not content:
            art = _read_article(file_path)
            if not art.get("success"):
                return _json_bytes(art, 400)
            title = title or art["title"]
            content = content or art["content"]

        use_cdp = body.get("use_cdp", True)
        if isinstance(use_cdp, str):
            use_cdp = use_cdp.strip().lower() not in ("0", "false", "no", "off")
        else:
            use_cdp = bool(use_cdp)
        debugger_url = str(body.get("debugger_url") or "").strip()
        submit = body.get("submit", True)
        if isinstance(submit, str):
            submit = submit.strip().lower() not in ("0", "false", "no", "off")
        else:
            submit = bool(submit)

        # 控制台 CDP 发布：正文或图片至少其一，不要求标题
        if not content and not media_paths:
            return _json_bytes(
                {"success": False, "error": "请填写正文或上传图片"}, 400
            )

        # 串行发布：并发请求拿到锁直接拒，避免反复输入同一页面
        lock_key = f"publish|{','.join(platforms or [])}|{(content or '')[:64]}|{','.join(map(str, media_paths))}"
        if not _publish_lock_acquire(lock_key):
            return _json_bytes(
                {
                    "success": False,
                    "error": "发布锁等待超时（上一任务可能仍在浏览器中操作），请稍后重试",
                },
                429,
            )
        try:
            if str(PROJECT_ROOT) not in sys.path:
                sys.path.insert(0, str(PROJECT_ROOT))
            from public.index import publish_content_with_retry

            from console.publish_api import build_publish_content

            pay = {
                "title": title,
                "content": content,
                **dict(body or {}),
            }
            result = publish_content_with_retry(
                content=build_publish_content(pay),
                platform_ids=platforms,
                tags=tags,
                use_cdp=use_cdp,
                debugger_url=debugger_url or None,
                media_paths=media_paths,
                submit=submit,
                job_id=str(body.get("job_id") or body.get("jobId") or ""),
            )
            result["media_paths"] = media_paths
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 500)
        finally:
            _publish_lock_release()

    # —— 定时发布队列 ——
    if path == "/api/publish/queue" and method == "GET":
        pq = _publish_queue_module()

        status = (query.get("status") or [""])[0].strip() or None
        include_done = (query.get("include_done") or ["1"])[0] not in ("0", "false", "no")
        return _json_bytes(
            {
                "success": True,
                "items": pq.list_items(status=status, include_done=include_done),
                "stats": pq.stats(),
                "cache_root": str(pq.cache_root()),
                "paused": pq.is_paused(),
            }
        )

    if path == "/api/publish/queue/pause" and method == "POST":
        from console.publish_queue import pause_scheduler, is_paused
        was_running = pause_scheduler()
        return _json_bytes({"success": True, "paused": True, "was_running": was_running})

    if path == "/api/publish/queue/resume" and method == "POST":
        from console.publish_queue import resume_scheduler, is_paused
        was_paused = resume_scheduler()
        return _json_bytes({"success": True, "paused": is_paused(), "was_paused": was_paused})

    if path == "/api/publish/queue/pause" and method == "GET":
        from console.publish_queue import is_paused
        return _json_bytes({"paused": is_paused()})

    if path == "/api/publish/queue" and method == "POST":
        pq = _publish_queue_module()

        try:
            item = pq.add_item(body)
            return _json_bytes({"success": True, "item": item, "stats": pq.stats()})
        except ValueError as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 500)

    if path == "/api/publish/cache/save" and method == "POST":
        from console.publish_history_db import save_draft_from_body

        try:
            item = save_draft_from_body(body)
            return _json_bytes({"success": True, "item": item})
        except ValueError as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 500)

    if path == "/api/publish/cache/months" and method == "GET":
        from console import publish_queue as pq

        return _json_bytes(
            {
                "success": True,
                "months": pq.list_months(),
                "cache_root": str(pq.cache_root()),
            }
        )

    if path == "/api/publish/cache" and method == "GET":
        from console import publish_queue as pq

        month = (query.get("month") or [""])[0].strip()
        if not month:
            month = datetime.now().strftime("%Y-%m")
        try:
            items = pq.list_cache_month(month)
            return _json_bytes(
                {
                    "success": True,
                    "month": month,
                    "items": items,
                    "cache_root": str(pq.cache_root()),
                }
            )
        except ValueError as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/publish/cache/content" and method == "GET":
        from console import publish_queue as pq

        rel = (query.get("rel") or [""])[0].strip()
        try:
            text = pq.read_content_md(rel)
            return _json_bytes({"success": True, "rel": rel, "content_md": text})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/publish/cache/reveal" and method == "POST":
        from console import publish_queue as pq

        rel = str(body.get("rel") or body.get("path") or body.get("storage_dir") or "").strip()
        try:
            result = pq.reveal_in_finder(rel)
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/publish/cache/file" and method == "GET":
        from console import publish_queue as pq
        import mimetypes

        rel = (query.get("rel") or [""])[0].strip()
        try:
            fpath = pq.resolve_cache_path(rel)
            if not fpath.is_file():
                return _json_bytes({"success": False, "error": "文件不存在"}, 404)
            data = fpath.read_bytes()
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            return data, 200, ctype
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    # 大文件（视频等）粘贴上传 → base64 JSON 到服务器存储
    if path == "/api/publish/cache/media-upload" and method == "POST":
        from console import publish_queue as pq
        import base64, mimetypes

        try:
            raw = body if isinstance(body, dict) else {}
            b64 = str(raw.get("base64") or raw.get("data") or "").strip()
            filename = str(raw.get("filename") or "video.mp4")
            if not b64:
                return _json_bytes({"success": False, "error": "无文件数据"}, 400)

            # 自动检测类型
            try:
                head = base64.b64decode(b64[:32])
            except Exception:
                return _json_bytes({"success": False, "error": "base64 解码失败"}, 400)

            ctype = "application/octet-stream"
            ext = Path(filename).suffix.lower()
            if head[:4] == b"\xff\xd8\xff":
                ctype = "image/jpeg"
                ext = ext or ".jpg"
            elif head[:8] == b"\x89PNG\r\n\x1a\n":
                ctype = "image/png"
                ext = ext or ".png"
            elif head[:3] == b"GIF":
                ctype = "image/gif"
                ext = ext or ".gif"
            elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                ctype = "image/webp"
                ext = ext or ".webp"
            elif head[:4] in (b"\x00\x00\x00\x18", b"\x00\x00\x00\x20") or filename.lower().endswith(".mp4") or filename.lower().endswith(".mov"):
                ctype = "video/mp4"
                ext = ext or ".mp4"
            elif head[:4] == b"ftyp" or head[:4] == b"moov":
                ctype = "video/mp4"
                ext = ext or ".mp4"
            else:
                ext = mimetypes.guess_extension(ctype) or ext or ".bin"

            file_bytes = base64.b64decode(b64)
            cache_dir = pq.cache_root()
            subdir = cache_dir / "media_uploads"
            subdir.mkdir(parents=True, exist_ok=True)
            safe_name = f"{uuid.uuid4().hex[:16]}{ext}"
            dest = subdir / safe_name
            dest.write_bytes(file_bytes)
            rel = str(dest.relative_to(cache_dir))
            return _json_bytes({
                "success": True,
                "rel": rel,
                "name": filename,
                "size": len(file_bytes),
                "type": ctype,
            })
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 500)

    if path == "/api/publish/queue/clear-done" and method == "POST":
        from console import publish_queue as pq

        n = pq.clear_done()
        return _json_bytes({"success": True, "cleared": n, "stats": pq.stats()})

    if path == "/api/publish/queue/batch-run" and method == "POST":
        from console import publish_queue as pq

        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        if not ids:
            return _json_bytes({"success": False, "error": "请提供 ids 数组"}, 400)
        platforms = body.get("platforms")
        debugger_url = str(body.get("debugger_url") or "").strip()
        try:
            result = pq.batch_publish(
                [str(x) for x in ids],
                platforms=platforms if isinstance(platforms, list) else None,
                debugger_url=debugger_url,
            )
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 500)

    if path.startswith("/api/publish/queue/") and method in ("GET", "POST", "DELETE"):
        from console import publish_queue as pq

        rest = path[len("/api/publish/queue/") :].strip("/")
        parts = [p for p in rest.split("/") if p]
        if not parts:
            return _json_bytes({"success": False, "error": "缺少队列 id"}, 400)
        item_id = parts[0]
        action = parts[1] if len(parts) > 1 else ""

        if method == "GET":
            item = pq.get_item(item_id)
            if not item:
                return _json_bytes({"success": False, "error": "条目不存在"}, 404)
            return _json_bytes({"success": True, "item": item})

        if method == "DELETE" or action in ("delete", "remove"):
            remove_files = False
            if method == "DELETE":
                remove_files = (query.get("remove_files") or ["0"])[0] in ("1", "true", "yes")
            else:
                remove_files = bool(body.get("remove_files"))
            ok = pq.delete_item(item_id, remove_files=remove_files)
            if not ok:
                return _json_bytes({"success": False, "error": "条目不存在"}, 404)
            return _json_bytes({"success": True, "stats": pq.stats()})

        if action in ("run", "publish", "now"):
            result = pq.publish_now(item_id)
            code = 200 if result.get("success") else 400
            return _json_bytes(result, code)

        if action in ("update", "patch", "") or method == "POST":
            try:
                item = pq.update_item(item_id, body)
            except ValueError as e:
                return _json_bytes({"success": False, "error": str(e)}, 400)
            if not item:
                return _json_bytes({"success": False, "error": "条目不存在"}, 404)
            return _json_bytes({"success": True, "item": item, "stats": pq.stats()})

        return _json_bytes({"success": False, "error": f"未知操作: {action}"}, 404)
    return None
