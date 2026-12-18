# coding=utf-8
"""语料库 corpus API（自 app.py 拆分）。"""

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
    from datetime import datetime

    from console.app import (
        PROJECT_ROOT,
        _find_post_ref,
        _flatten_posts,
        _get_job,
        _json_bytes,
        _load_posts_state,
        _save_article,
        _set_job,
    )

    if path == "/api/corpus/stats" and method == "GET":
        from corpus.db import init_db, stats as corpus_stats

        init_db()
        return _json_bytes({"success": True, **corpus_stats()})

    if path == "/api/corpus/templates" and method == "GET":
        from corpus.db import init_db, list_templates

        init_db()
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except Exception:
            limit = 50
        items = list_templates(
            emotion=(query.get("emotion") or [""])[0],
            tag=(query.get("tag") or [""])[0],
            quality=(query.get("quality") or [""])[0],
            status=(query.get("status") or ["active"])[0] or "active",
            keyword=(query.get("keyword") or [""])[0],
            platform=(query.get("platform") or [""])[0],
            material_category=(query.get("material_category") or [""])[0],
            category_template=(
                True
                if (query.get("category_template") or [""])[0] in ("1", "true", "yes")
                else False
                if (query.get("category_template") or [""])[0] in ("0", "false", "no")
                else None
            ),
            limit=limit,
        )
        return _json_bytes({"success": True, "total": len(items), "items": items})

    if path.startswith("/api/corpus/templates/") and method == "GET":
        from corpus.db import get_template, init_db, list_template_history

        init_db()
        parts = [p for p in path.split("/api/corpus/templates/", 1)[1].strip("/").split("/") if p]
        if not parts:
            return _json_bytes({"success": False, "error": "无效 id"}, 400)
        try:
            tid = int(parts[0])
        except Exception:
            return _json_bytes({"success": False, "error": "无效 id"}, 400)
        if len(parts) > 1 and parts[1] == "history":
            try:
                limit = int((query.get("limit") or ["30"])[0])
            except Exception:
                limit = 30
            return _json_bytes(
                {
                    "success": True,
                    "items": list_template_history(tid, limit=limit),
                    "template_id": tid,
                }
            )
        item = get_template(tid)
        if not item:
            return _json_bytes({"success": False, "error": "模板不存在"}, 404)
        return _json_bytes({"success": True, "item": item})

    if path == "/api/corpus/templates" and method == "POST":
        from corpus.db import create_template, init_db

        init_db()
        item = create_template(
            source_platform=str(body.get("source_platform") or body.get("platform") or ""),
            source_url=str(body.get("source_url") or body.get("url") or body.get("href") or ""),
            source_key=str(body.get("source_key") or body.get("key") or ""),
            source_title=str(body.get("source_title") or body.get("title") or ""),
            raw_text=str(body.get("raw_text") or body.get("raw") or body.get("content") or ""),
            pattern=str(body.get("pattern") or ""),
            emotion=str(body.get("emotion") or ""),
            tension=str(body.get("tension") or ""),
            keywords=body.get("keywords") if isinstance(body.get("keywords"), list) else [],
            hooks=str(body.get("hooks") or ""),
            tags=body.get("tags") if isinstance(body.get("tags"), list) else [],
            weight=float(body.get("weight") or 1.0),
            quality=str(body.get("quality") or "unrated"),
            status=str(body.get("status") or "active"),
            provenance=body.get("provenance") if isinstance(body.get("provenance"), dict) else {},
            factors=body.get("factors") if isinstance(body.get("factors"), dict) else {},
        )
        return _json_bytes({"success": True, "item": item})

    if path.startswith("/api/corpus/templates/") and method == "POST":
        from corpus.db import (
            archive_template,
            delete_template,
            get_template,
            init_db,
            update_template,
        )

        init_db()
        parts = [p for p in path.split("/api/corpus/templates/", 1)[1].strip("/").split("/") if p]
        try:
            tid = int(parts[0])
        except Exception:
            return _json_bytes({"success": False, "error": "无效 id"}, 400)
        action = str(body.get("action") or (parts[1] if len(parts) > 1 else "update")).strip().lower()
        if action in ("update", "edit", "patch"):
            item = update_template(tid, body, history_reason="manual_edit")
            if not item:
                return _json_bytes({"success": False, "error": "模板不存在"}, 404)
            return _json_bytes({"success": True, "item": item})
        if action in ("archive",):
            item = archive_template(tid)
            return _json_bytes({"success": True, "item": item})
        if action in ("restore", "unarchive"):
            item = update_template(tid, {"status": "active"}, history_reason="restore")
            return _json_bytes({"success": True, "item": item})
        if action in ("delete", "remove"):
            ok = delete_template(tid, hard=bool(body.get("hard")))
            return _json_bytes({"success": ok, "deleted": ok, "id": tid})
        if action in ("rate_good", "good"):
            item = update_template(
                tid,
                {"quality": "good", "weight": float((get_template(tid) or {}).get("weight") or 1) + 0.3},
                history_reason="rate_good",
            )
            return _json_bytes({"success": True, "item": item})
        if action in ("rate_bad", "bad"):
            item = update_template(tid, {"quality": "bad"}, history_reason="rate_bad")
            return _json_bytes({"success": True, "item": item})
        if action in ("add_tags",):
            cur = get_template(tid)
            if not cur:
                return _json_bytes({"success": False, "error": "模板不存在"}, 404)
            tags = list(cur.get("tags") or [])
            extra = body.get("tags") if isinstance(body.get("tags"), list) else []
            for t in extra:
                if t and t not in tags:
                    tags.append(str(t))
            item = update_template(tid, {"tags": tags}, history_reason="add_tags")
            return _json_bytes({"success": True, "item": item})
        if action in ("set_material_category", "material_category"):
            from corpus.db import patch_template_factors

            cat = str(body.get("material_category") or body.get("category") or "").strip()
            item = patch_template_factors(
                tid,
                {"material_category": cat},
                history_reason="set_material_category",
            )
            if not item:
                return _json_bytes({"success": False, "error": "模板不存在"}, 404)
            return _json_bytes({"success": True, "item": item})
        if action in ("set_category_template", "category_template"):
            from corpus.db import patch_template_factors

            enabled = body.get("enabled")
            if enabled is None:
                enabled = body.get("is_category_template")
            if enabled is None:
                cur = get_template(tid) or {}
                factors = cur.get("factors") or {}
                enabled = not bool(factors.get("is_category_template"))
            cat = str(body.get("material_category") or body.get("category") or "").strip()
            patch: Dict[str, Any] = {"is_category_template": bool(enabled)}
            if cat:
                patch["material_category"] = cat
            elif enabled:
                cur = get_template(tid) or {}
                existing = str((cur.get("factors") or {}).get("material_category") or "").strip()
                if not existing:
                    return _json_bytes(
                        {"success": False, "error": "请先选择素材类目或指定 material_category"},
                        400,
                    )
            item = patch_template_factors(tid, patch, history_reason="set_category_template")
            if not item:
                return _json_bytes({"success": False, "error": "模板不存在"}, 404)
            return _json_bytes({"success": True, "item": item})
        if action in ("restore_history", "rollback"):
            from corpus.db import list_template_history

            hid = body.get("history_id")
            hist = list_template_history(tid, limit=100)
            snap = None
            for h in hist:
                if hid is None or int(h.get("id") or 0) == int(hid):
                    snap = h.get("snapshot") or {}
                    if hid is not None:
                        break
            if not snap:
                return _json_bytes({"success": False, "error": "历史快照不存在"}, 404)
            fields = {
                k: snap.get(k)
                for k in (
                    "pattern",
                    "emotion",
                    "tension",
                    "keywords",
                    "hooks",
                    "tags",
                    "weight",
                    "quality",
                    "status",
                    "source_title",
                    "raw_text",
                    "factors",
                    "provenance",
                )
                if snap.get(k) is not None
            }
            item = update_template(tid, fields, history_reason=f"rollback:{hid or 'latest'}")
            return _json_bytes({"success": True, "item": item})
        return _json_bytes({"success": False, "error": f"未知操作: {action}"}, 400)

    if path == "/api/corpus/deconstruct" and method == "POST":
        from corpus.deconstruct import deconstruct_post, import_and_deconstruct

        posts = body.get("posts")
        if isinstance(posts, list) and posts:
            return _json_bytes(import_and_deconstruct(posts))

        title = str(body.get("title") or "")
        raw_text = str(body.get("raw") or body.get("content") or body.get("summary") or "")
        platform = str(body.get("platform") or body.get("platform_id") or "")
        url = str(body.get("url") or body.get("href") or "")
        source_key = str(body.get("key") or body.get("source_key") or "")
        tags = body.get("tags") if isinstance(body.get("tags"), list) else []
        fetched_at = str(body.get("fetched_at") or "")
        author = str(body.get("author") or "")

        # 仅传 key 时从本地缓存补全正文，便于列表一键拆解
        if source_key or url:
            state = _load_posts_state()
            _, found_key, entry = _find_post_ref(
                state, platform_id=platform, key=source_key, href=url
            )
            if isinstance(entry, dict):
                title = title or str(entry.get("title") or "")
                raw_text = raw_text or str(
                    entry.get("content")
                    or entry.get("raw")
                    or entry.get("summary")
                    or entry.get("title")
                    or ""
                )
                platform = platform or str(entry.get("platform_id") or "")
                url = url or str(entry.get("href") or found_key or "")
                source_key = source_key or str(found_key or entry.get("key") or url)
                fetched_at = fetched_at or str(entry.get("fetched_at") or "")
                author = author or str(entry.get("author") or "")
                if not tags and isinstance(entry.get("tags"), list):
                    tags = list(entry.get("tags") or [])

        result = deconstruct_post(
            title=title,
            raw_text=raw_text,
            platform=platform,
            url=url,
            source_key=source_key,
            tags=tags,
            collect_meta={
                "via": platform or "console",
                "fetched_at": fetched_at,
                "author": author,
            },
        )
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/generate" and method == "POST":
        from corpus.generate import compose_from_templates, regenerate_from_template
        from corpus.lab import lab_compose

        # 灵感碰撞多版本模式
        if body.get("lab") or body.get("mode") == "lab" or body.get("variants"):
            ids = body.get("template_ids") if isinstance(body.get("template_ids"), list) else []
            tid_list = []
            for x in ids:
                try:
                    tid_list.append(int(x))
                except Exception:
                    pass
            if body.get("template_id") is not None and not tid_list:
                try:
                    tid_list = [int(body.get("template_id"))]
                except Exception:
                    pass
            result = lab_compose(
                template_ids=tid_list,
                topic=str(body.get("topic") or "").strip(),
                formula_id=str(body.get("formula") or body.get("formula_id") or "contrarian"),
                prompt_profile_id=str(
                    body.get("prompt_profile")
                    or body.get("profile")
                    or body.get("prompt_profile_id")
                    or "general"
                ),
                platform_style=str(body.get("platform_style") or body.get("style") or "X/Twitter"),
                extra_prompt=str(body.get("prompt") or body.get("extra_prompt") or ""),
                variant_count=int(body.get("variant_count") or 3),
                bump_weight=bool(body.get("bump_weight", True)),
                material_category=str(
                    body.get("material_category") or body.get("material") or ""
                ).strip(),
            )
            status = 200 if result.get("success") else 400
            return _json_bytes(result, status)

        ids = body.get("template_ids")
        tid_list = []
        if isinstance(ids, list) and ids:
            for x in ids:
                try:
                    tid_list.append(int(x))
                except Exception:
                    pass
        elif body.get("template_id") is not None:
            try:
                tid_list = [int(body.get("template_id"))]
            except Exception:
                tid_list = []
        if not tid_list:
            return _json_bytes({"success": False, "error": "缺少 template_id / template_ids"}, 400)

        topic = str(body.get("topic") or "").strip()
        style = str(body.get("platform_style") or body.get("style") or "通用")
        extra = str(body.get("prompt") or body.get("extra_prompt") or "")
        bump = bool(body.get("bump_weight", True))
        if len(tid_list) == 1:
            result = regenerate_from_template(
                template_id=tid_list[0],
                topic=topic,
                platform_style=style,
                extra_prompt=extra,
                bump_weight=bump,
            )
        else:
            result = compose_from_templates(
                template_ids=tid_list,
                topic=topic,
                platform_style=style,
                extra_prompt=extra,
                bump_weight=bump,
            )
        if result.get("success") and body.get("save_article") and result.get("content"):
            saved = _save_article(
                str(body.get("topic") or "语料再生成"),
                result["content"],
                {"platform": body.get("platform_style") or "语料", "style": "爆款模板"},
            )
            result["saved_path"] = saved
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/lab/formulas" and method == "GET":
        from corpus.lab import list_formulas

        return _json_bytes({"success": True, "items": list_formulas()})

    if path == "/api/corpus/lab/materials" and method == "GET":
        from corpus.materials import material_category_stats

        return _json_bytes({"success": True, **material_category_stats()})

    if path == "/api/corpus/lab/profiles" and method == "GET":
        from corpus.lab import list_prompt_profiles, is_profiles_customized

        return _json_bytes(
            {
                "success": True,
                "items": list_prompt_profiles(),
                "customized": is_profiles_customized(),
            }
        )

    if path == "/api/corpus/lab/profiles/config" and method == "GET":
        from corpus.lab import list_prompt_profiles_full, is_profiles_customized

        return _json_bytes(
            {
                "success": True,
                "items": list_prompt_profiles_full(),
                "customized": is_profiles_customized(),
            }
        )

    if path == "/api/corpus/lab/profiles/config" and method == "POST":
        from corpus.lab import reset_prompt_profiles, save_prompt_profiles

        if body.get("reset"):
            return _json_bytes(reset_prompt_profiles())
        profiles = body.get("profiles")
        if not isinstance(profiles, list):
            return _json_bytes({"success": False, "error": "profiles 须为数组"}, 400)
        result = save_prompt_profiles(profiles)
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/lab/tweak" and method == "POST":
        from corpus.lab import tweak_content

        result = tweak_content(
            content=str(body.get("content") or ""),
            tweak_id=str(body.get("tweak") or body.get("tweak_id") or "sharper_hook"),
            custom=str(body.get("custom") or ""),
            topic=str(body.get("topic") or ""),
        )
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/lab/images" and method == "POST":
        variants = body.get("variants") if isinstance(body.get("variants"), list) else []
        indices = body.get("indices") if isinstance(body.get("indices"), list) else []
        if not variants:
            return _json_bytes({"success": False, "error": "缺少 variants"}, 400)
        if not indices:
            return _json_bytes({"success": False, "error": "请勾选至少一个变体"}, 400)
        job_id = uuid.uuid4().hex
        topic = str(body.get("topic") or "").strip()
        debugger_url = str(body.get("debugger_url") or "").strip()
        sync_to_memos = bool(body.get("sync_to_memos") or body.get("sync_memos"))
        image_engine = str(body.get("image_engine") or body.get("engine") or "gemini").strip()

        def _worker() -> None:
            from corpus.cdp_web_image import normalize_engine
            from corpus.lab_tti import batch_generate_images

            eng = normalize_engine(image_engine)

            def _progress(cur: int, total: int, idx: int, label: str) -> None:
                _set_job(
                    job_id,
                    status="running",
                    message=f"配图 {cur}/{total} · {label or idx}…",
                    progress={"current": cur, "total": total, "index": idx},
                )

            _set_job(
                job_id,
                status="running",
                message=f"启动 {eng} 网页文生图…",
                type="lab_images",
            )
            try:
                use_brief = sync_to_memos or topic.strip().lower() == "memos"
                result = batch_generate_images(
                    variants,
                    indices,
                    topic=topic,
                    debugger_url=debugger_url,
                    progress_cb=_progress,
                    use_content_brief=use_brief,
                    image_engine=eng,
                )
                if sync_to_memos and result.get("ok_count"):
                    _set_job(job_id, status="running", message="上传配图并写回 Memos…")
                    from corpus.memos_client import apply_image_results_to_memos

                    result = apply_image_results_to_memos(variants, result)
                msg = f"配图完成 {result.get('ok_count', 0)}/{result.get('total', 0)}"
                if result.get("fail_count"):
                    msg += f" · 失败 {result.get('fail_count')}"
                if sync_to_memos:
                    msg += f" · 写回 {result.get('sync_ok', 0)}"
                    if result.get("sync_fail"):
                        msg += f"/{result.get('sync_ok', 0) + result.get('sync_fail', 0)}"
                        msg += f" · 写回失败 {result.get('sync_fail')}"
                _set_job(
                    job_id,
                    status="done" if result.get("success") else "error",
                    message=msg,
                    result=result,
                )
            except Exception as e:
                _set_job(job_id, status="error", message=str(e))

        threading.Thread(target=_worker, daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id})

    if path == "/api/corpus/lab/media" and method == "GET":
        from corpus.lab_tti import resolve_lab_media
        import mimetypes

        rel = (query.get("rel") or [""])[0].strip()
        try:
            fpath = resolve_lab_media(rel)
            if not fpath.is_file():
                return _json_bytes({"success": False, "error": "文件不存在"}, 404)
            data = fpath.read_bytes()
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            return data, 200, ctype
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/memos/config" and method == "GET":
        from corpus.memos_client import public_config

        return _json_bytes({"success": True, "config": public_config()})

    if path == "/api/corpus/memos/asset" and method == "GET":
        from corpus.memos_client import fetch_asset

        asset_path = (query.get("path") or query.get("url") or [""])[0].strip()
        try:
            asset = fetch_asset(asset_path)
            return asset["data"], 200, asset.get("content_type") or "application/octet-stream"
        except ValueError as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 502)

    if path == "/api/corpus/memos/config" and method == "POST":
        from corpus.memos_client import save_config

        try:
            cfg = save_config(body if isinstance(body, dict) else {})
            return _json_bytes({"success": True, "config": cfg})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/memos" and method == "GET":
        from corpus.memos_client import list_memos

        try:
            page_size = (query.get("page_size") or query.get("pageSize") or [None])[0]
            page_size_i = int(page_size) if page_size not in (None, "") else None
        except Exception:
            page_size_i = None
        try:
            result = list_memos(
                page_size=page_size_i,
                page_token=str((query.get("page_token") or query.get("pageToken") or [""])[0]),
                filter_expr=str((query.get("filter") or [""])[0]) or None,
                order_by=str((query.get("order_by") or query.get("orderBy") or [""])[0]) or None,
                keyword=str((query.get("keyword") or query.get("q") or [""])[0]),
                tag=str((query.get("tag") or [""])[0]),
                since=str((query.get("since") or query.get("from") or [""])[0]),
                until=str((query.get("until") or query.get("to") or [""])[0]),
                range_key=str((query.get("range") or query.get("range_key") or [""])[0]),
            )
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/memos/tags" and method == "GET":
        from corpus.memos_client import collect_tags

        try:
            result = collect_tags()
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/memos/update" and method == "POST":
        from corpus.memos_client import update_memo_content

        name = str(body.get("name") or body.get("id") or "").strip()
        content = str(body.get("content") or "")
        if not name:
            return _json_bytes({"success": False, "error": "缺少 name"}, 400)
        try:
            result = update_memo_content(name, content)
            return _json_bytes(result)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/memos/sync" and method == "POST":
        from corpus.memos_client import sync_images_to_memos

        items = body.get("items") if isinstance(body.get("items"), list) else []
        if not items:
            return _json_bytes({"success": False, "error": "缺少 items"}, 400)
        try:
            result = sync_images_to_memos(items)
            status = 200 if result.get("success") else 400
            return _json_bytes(result, status)
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)}, 400)

    if path == "/api/corpus/lab/feature" and method == "POST":
        from corpus.lab import feature_variant

        tids = []
        raw_ids = body.get("template_ids") if isinstance(body.get("template_ids"), list) else []
        for x in raw_ids:
            try:
                tids.append(int(x))
            except Exception:
                pass
        gid = body.get("generation_id")
        try:
            gid_int = int(gid) if gid is not None and str(gid).strip() != "" else None
        except Exception:
            gid_int = None
        cards = body.get("source_cards") if isinstance(body.get("source_cards"), list) else None
        cot = body.get("cot") if isinstance(body.get("cot"), list) else None
        result = feature_variant(
            content=str(body.get("content") or ""),
            topic=str(body.get("topic") or ""),
            hook=str(body.get("hook") or ""),
            variant_id=str(body.get("variant_id") or body.get("id") or ""),
            variant_label=str(body.get("variant_label") or body.get("label") or ""),
            formula_id=str(body.get("formula") or body.get("formula_id") or ""),
            structure_name=str(body.get("structure_name") or body.get("formula") or ""),
            production_line=str(body.get("production_line") or ""),
            number_part=str(body.get("number_part") or ""),
            engagement=str(body.get("engagement") or "静"),
            persona=str(body.get("persona") or ""),
            account_type=str(body.get("account_type") or ""),
            generation_id=gid_int,
            template_ids=tids,
            source_cards=cards,
            cot=[str(x) for x in (cot or [])],
            platform_style=str(body.get("platform_style") or body.get("style") or "X/Twitter"),
            note=str(body.get("note") or ""),
        )
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/capture" and method == "POST":
        from corpus.lab import quick_capture

        result = quick_capture(
            str(body.get("text") or body.get("content") or ""),
            source_url=str(body.get("url") or body.get("href") or ""),
        )
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/synthesize" and method == "POST":
        from corpus.synthesize import pick_random_posts, synthesize_from_posts

        mode = str(body.get("mode") or "specified").strip().lower()
        posts = body.get("posts") if isinstance(body.get("posts"), list) else []
        keys = body.get("keys") if isinstance(body.get("keys"), list) else []
        refs = body.get("refs") if isinstance(body.get("refs"), list) else []
        need_cache = bool(keys or refs) or mode in ("random", "sample")
        if need_cache:
            state = _load_posts_state()
            pool = _flatten_posts(
                state,
                keyword=str(body.get("keyword") or ""),
                platform=str(body.get("platform") or ""),
                view=str(body.get("view") or "all"),
                tag=str(body.get("tag") or ""),
            )
            if mode in ("random", "sample") and not keys and not refs:
                try:
                    n = int(body.get("count") or body.get("n") or 3)
                except Exception:
                    n = 3
                posts = pick_random_posts(pool, n)
            else:
                if keys:
                    want = {str(k) for k in keys}
                    posts = [
                        p
                        for p in pool
                        if str(p.get("key") or "") in want or str(p.get("href") or "") in want
                    ]
                for ref in refs:
                    if not isinstance(ref, dict):
                        continue
                    found_plat, found_key, entry = _find_post_ref(
                        state,
                        platform_id=str(ref.get("platform_id") or ""),
                        key=str(ref.get("key") or ""),
                        href=str(ref.get("href") or ""),
                    )
                    if isinstance(entry, dict):
                        posts.append(
                            {
                                "title": entry.get("title"),
                                "raw": entry.get("content") or entry.get("raw"),
                                "content": entry.get("content") or entry.get("raw"),
                                "summary": entry.get("summary"),
                                "platform_id": found_plat
                                or ref.get("platform_id")
                                or entry.get("platform_id"),
                                "key": found_key or ref.get("key") or entry.get("key"),
                                "href": entry.get("href"),
                                "tags": entry.get("tags") or [],
                            }
                        )
        result = synthesize_from_posts(
            posts,
            tags=body.get("tags") if isinstance(body.get("tags"), list) else [],
            note=str(body.get("note") or ""),
        )
        status = 200 if result.get("success") else 400
        return _json_bytes(result, status)

    if path == "/api/corpus/generations" and method == "GET":
        from corpus.db import init_db, list_generations

        init_db()
        tid = None
        if (query.get("template_id") or [""])[0]:
            try:
                tid = int((query.get("template_id") or [""])[0])
            except Exception:
                tid = None
        try:
            limit = int((query.get("limit") or ["30"])[0])
        except Exception:
            limit = 30
        featured_flag = str((query.get("featured") or [""])[0]).lower()
        featured_only = featured_flag in ("1", "true", "yes", "featured")
        return _json_bytes(
            {
                "success": True,
                "items": list_generations(
                    template_id=tid, featured_only=featured_only, limit=limit
                ),
            }
        )

    if path == "/api/corpus/taxonomy" and method == "GET":
        from corpus.taxonomy import TAG_TREE, flatten_tag_options

        return _json_bytes(
            {
                "success": True,
                "tree": TAG_TREE,
                "options": [
                    {"domain": d, "primary": p, "secondary": s}
                    for d, p, s in flatten_tag_options()
                ],
            }
        )

    if path == "/api/corpus/xgrowth/run" and method == "POST":
        job_id = uuid.uuid4().hex[:12]
        try:
            limit = int(body.get("limit") or 8)
        except Exception:
            limit = 8
        try:
            min_velocity = int(body.get("min_velocity") or 0)
        except Exception:
            min_velocity = 0
        include_potential = bool(body.get("include_potential", True))
        open_tweet = bool(body.get("open_tweet", True))

        def _progress(msg: str) -> None:
            _set_job(job_id, message=str(msg or "")[:300])

        def _worker() -> None:
            _set_job(
                job_id,
                status="running",
                type="xgrowth_viral",
                message="开始抓取 xgrowth 热榜…",
                started_at=datetime.now().isoformat(timespec="seconds"),
            )
            try:
                from corpus.xgrowth import run_xgrowth_viral_pipeline

                result = run_xgrowth_viral_pipeline(
                    limit=limit,
                    include_potential=include_potential,
                    open_tweet=open_tweet,
                    min_velocity=min_velocity,
                    progress=_progress,
                )
                _set_job(
                    job_id,
                    status="done" if result.get("success") else "error",
                    message=(
                        f"完成：成功 {result.get('ok', 0)} / 失败 {result.get('fail', 0)}"
                        if result.get("success")
                        else str(result.get("error") or "失败")
                    ),
                    result=result,
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            except Exception as e:
                _set_job(
                    job_id,
                    status="error",
                    message=str(e),
                    error=str(e),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )

        _set_job(
            job_id,
            status="queued",
            type="xgrowth_viral",
            message="排队中",
            limit=limit,
            include_potential=include_potential,
            open_tweet=open_tweet,
            min_velocity=min_velocity,
        )
        threading.Thread(target=_worker, name=f"xgrowth-{job_id}", daemon=True).start()
        return _json_bytes({"success": True, "job_id": job_id})
    return None
