# coding=utf-8
"""推文卡片（粘贴链接解析）API（自 app.py 拆分）。"""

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

    # ——— 推文卡片（粘贴链接解析） ———
    if path == "/api/tweet-cards/categories" and method == "GET":
        from tweet_cards.store import list_categories, stats

        return _json_bytes(
            {"success": True, "categories": list_categories(), "stats": stats()}
        )

    if path == "/api/tweet-cards" and method == "GET":
        from tweet_cards.pipeline import list_tweet_cards

        try:
            page = int((query.get("page") or ["1"])[0])
        except Exception:
            page = 1
        try:
            page_size = int((query.get("page_size") or query.get("limit") or ["20"])[0])
        except Exception:
            page_size = 20
        keyword = (query.get("keyword") or [""])[0]
        category = (query.get("category") or [""])[0]
        favorited = (query.get("favorited") or [""])[0]
        taxonomy_topic_id = (query.get("taxonomy_topic_id") or [""])[0]
        taxonomy_category_id = (query.get("taxonomy_category_id") or [""])[0]
        return _json_bytes(
            list_tweet_cards(
                page=page,
                page_size=page_size,
                keyword=keyword,
                category=category,
                favorited=favorited,
                taxonomy_topic_id=taxonomy_topic_id,
                taxonomy_category_id=taxonomy_category_id,
            )
        )

    if path == "/api/tweet-cards/ingest" and method == "POST":
        job_id = uuid.uuid4().hex[:12]
        raw = str(body.get("text") or body.get("url") or body.get("input") or "")

        def _progress(msg: str) -> None:
            _set_job(job_id, message=str(msg or "")[:300])

        def _worker() -> None:
            _set_job(
                job_id,
                status="running",
                type="tweet_cards_ingest",
                message="开始解析推文…",
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                from tweet_cards.pipeline import ingest_tweet_input

                result = ingest_tweet_input(raw, progress=_progress)
                _set_job(
                    job_id,
                    status="done" if result.get("success") else "error",
                    message=result.get("message") or result.get("error") or "完成",
                    result={
                        k: result.get(k)
                        for k in (
                            "ok_count",
                            "fail_count",
                            "failed",
                            "cards",
                            "stats",
                            "message",
                            "error",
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
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )

        _set_job(job_id, status="queued", type="tweet_cards_ingest", message="排队中…")
        threading.Thread(target=_worker, daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path.startswith("/api/tweet-cards/") and method in ("PATCH", "DELETE"):
        rest = path[len("/api/tweet-cards/") :].strip("/")
        if not rest or "/" in rest:
            return _json_bytes({"success": False, "error": "缺少 tweet_id"}, 400)
        tid = rest
        if method == "DELETE":
            from tweet_cards.store import delete_card

            ok = delete_card(tid)
            return _json_bytes(
                {"success": ok, "error": None if ok else "未找到"},
                200 if ok else 404,
            )
        from tweet_cards.pipeline import patch_tweet_card

        result = patch_tweet_card(tid, body or {})
        code = 200 if result.get("success") else 404
        return _json_bytes(result, code)
    return None
