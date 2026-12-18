# coding=utf-8
"""实时发送 /api/realtime API（自 app.py 拆分）。"""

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
    from console.app import PROJECT_ROOT, _get_job, _json_bytes, _save_article, _set_job

    # ——— 实时发送（资讯 -> 摘要 -> 配图 -> 定时发送队列）———
    if path == "/api/realtime/events" and method == "GET":
        try:
            import requests as _req
        except ImportError:
            return _json_bytes({"ok": False, "error": "requests 未安装", "items": []})
        base = "http://127.0.0.1:8770"
        try:
            channel = (query.get("channel") or ["all"])[0]
            min_star = int((query.get("min_star") or ["1"])[0])
            limit = int((query.get("limit") or ["50"])[0])
            resp = _req.get(
                f"{base}/api/v1/events",
                params={"channel": channel, "min_star": min_star, "limit": limit},
                timeout=12,
            )
            if resp.status_code != 200:
                return _json_bytes({"ok": False, "error": f"接口返回 {resp.status_code}", "items": []})
            data = resp.json()
            items = data.get("items") or []
            by_url, by_title = {}, {}
            if any(isinstance(it, dict) and not (it.get("publish_at") or it.get("published_at")) for it in items):
                try:
                    hot = _req.get(f"{base}/api/v1/hotlists", timeout=8).json()
                    for board in hot.get("boards") or []:
                        for hi in board.get("items") or []:
                            ts = hi.get("published_at") or ""
                            if not ts:
                                continue
                            if hi.get("url"):
                                by_url[hi["url"]] = ts
                            if hi.get("title"):
                                by_title[hi["title"]] = ts
                except Exception:
                    pass
            for item in items:
                if not isinstance(item, dict):
                    continue
                if not item.get("publish_at"):
                    item["publish_at"] = (
                        item.get("published_at")
                        or by_url.get(item.get("url") or "")
                        or by_title.get(item.get("title") or "")
                        or item.get("pub_time")
                        or item.get("event_time")
                        or ""
                    )
            return _json_bytes({"ok": True, "items": items, "total": data.get("total", 0)})
        except _req.exceptions.ConnectionError:
            return _json_bytes({"ok": False, "error": "news_mornitor 服务未启动（需 python -m news_mornitor）", "items": []})
        except Exception as e:
            return _json_bytes({"ok": False, "error": str(e), "items": []})

    if path == "/api/realtime/summarize" and method == "POST":
        from utils.ai_client import generate_text
        item_id = str(body.get("id") or "")
        title = str(body.get("title") or "")
        description = str(body.get("description") or "")
        category_name = str(body.get("category_name") or "")
        bias_label = str(body.get("bias_label") or "")
        star = int(body.get("star") or 3)
        source = str(body.get("source") or "")
        url = str(body.get("url") or "")

        if not description:
            if not title:
                return _json_bytes({"success": False, "error": "标题和描述都为空，无法摘要"})
            description = f"标题：{title}（暂无详细内容，请根据标题和类目自行生成摘要）"

        prompt = f"""你是一个加密货币内容编辑。请根据以下事件的标题和内容，撰写一条面向币圈人士的社交平台短文（约300字），发布到币安广场和OKX星球：

标题：{title}
事件：{description}
类目：{category_name}
偏向：{bias_label}
星级：{"重要" if star >= 4 else "一般"}
来源：{source}

要求：
  - 纯正文输出，**禁止使用任何 Markdown 格式**（不要加 ## 标题、**加粗**、- 列表、> 引用等）
  - 开头用疑问句或惊人数据开场，吸引眼球，引发讨论
  - 加入一点情绪化表达（如"不容错过"、"值得关注"、"令人振奋"、"要小心了"等），但不要过度夸张
  - 围绕"这对币圈/相关赛道/相关币种有什么影响"展开分析
  - 明确指出利多还是利空，以及影响程度
  - 有观点有判断，不只是描述事件
  - 可在末尾加1-2个话题标签（用 # 符号，如 #BTC #以太坊），不要太多
  - 中文输出，直接给正文内容"""
        try:
            result = generate_text(prompt, max_tokens=400, temperature=0.7)
            if not result.get("success"):
                return _json_bytes({"success": False, "error": f"摘要生成失败: {result.get('error', '')}"})
            summary = str(result.get("content") or "").strip()
            if not summary:
                return _json_bytes({"success": False, "error": "摘要内容为空"})
            return _json_bytes({"success": True, "summary": summary})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)})

    if path == "/api/realtime/gen-image" and method == "POST":
        item_id = str(body.get("id") or uuid.uuid4().hex[:12])
        title = str(body.get("title") or "")
        content = str(body.get("content") or title)
        debugger_url = str(body.get("debugger_url") or "").strip()
        try:
            sys.path.insert(0, str(PROJECT_ROOT))
            from corpus.cdp_web_image import gen_realtime_image, normalize_engine
            from corpus.lab_tti import compose_memos_image_brief, build_memos_image_prompt

            brief = compose_memos_image_brief(content, hook=title, title=title)
            prompt_text = build_memos_image_prompt(brief, title=title)
            engine = normalize_engine(body.get("image_engine") or body.get("engine"))
        except Exception as e:
            return _json_bytes({"success": False, "error": f"生成 prompt 失败: {e}"})

        result = gen_realtime_image(
            item_id=item_id,
            prompt_text=prompt_text,
            engine=engine,
            debugger_url=debugger_url,
            human_pause=human_pause,
        )
        return _json_bytes(result)

    # ——— 批量生图（当天事件优先，宏观日历最后）———
    if path == "/api/realtime/gen-images-batch" and method == "POST":
        import uuid as _uuid2

        items = body.get("items") if isinstance(body.get("items"), list) else []
        if not items:
            return _json_bytes({"success": False, "error": "缺少 items"}, 400)

        from corpus.cdp_web_image import gen_realtime_image, normalize_engine
        from corpus.lab_tti import compose_memos_image_brief, build_memos_image_prompt

        batch_engine = normalize_engine(body.get("image_engine") or body.get("engine"))
        debugger_url = str(body.get("debugger_url") or "").strip()

        TODAY = datetime.now().strftime("%Y-%m-%d")

        def _priority(item: dict) -> int:
            pub_at = str(item.get("publish_at") or "")
            cat = str(item.get("category_name") or "").lower()
            if pub_at.startswith(TODAY):
                return 0
            if any(k in cat for k in ("宏观", "日历", "economic", "calendar", "macro")):
                return 2
            return 1

        sorted_items = sorted(items, key=_priority)
        results = []
        ok_n = 0
        total = len(sorted_items)
        job_id = f"rt_batch_{_uuid2.uuid4().hex[:8]}"

        for i, item in enumerate(sorted_items):
            item_id = str(item.get("id") or _uuid2.uuid4().hex[:8])
            title = str(item.get("title") or "")
            content = str(item.get("content") or title)
            engine = normalize_engine(item.get("image_engine") or item.get("engine") or batch_engine)

            _set_job(
                job_id,
                status="running",
                message=f"配图 {i+1}/{total} · {title[:20] or item_id}… ({engine})",
                type="rt_batch_images",
                progress={"current": i + 1, "total": total, "item_id": item_id},
            )

            try:
                brief = compose_memos_image_brief(content, hook=title, title=title)
                prompt_text = build_memos_image_prompt(brief, title=title)
            except Exception as e:
                results.append({"id": item_id, "success": False, "error": f"生成 prompt 失败: {e}"})
                continue

            gen_result = gen_realtime_image(
                item_id=item_id,
                prompt_text=prompt_text,
                engine=engine,
                debugger_url=debugger_url,
                human_pause=human_pause,
            )
            if gen_result.get("success"):
                ok_n += 1
            results.append({"id": item_id, **gen_result})

        msg = f"配图完成 {ok_n}/{total}"
        _set_job(job_id, status="done", message=msg)
        return _json_bytes(
            {
                "success": ok_n > 0,
                "ok_count": ok_n,
                "total": total,
                "results": results,
                "job_id": job_id,
            }
        )

    # ——— CDP 辅助：失败后强制导航到目标平台页面 ———
    if path == "/api/cdp/goto" and method == "POST":
        url = str(body.get("url") or "").strip()
        debugger_url = str(body.get("debugger_url") or "127.0.0.1:9222").strip()
        if not url:
            return _json_bytes({"success": False, "error": "缺少 url"})
        try:
            sys.path.insert(0, str(PROJECT_ROOT))
            from public.platforms.cdp_common import connect_cdp, open_url_new_tab
            driver = connect_cdp(debugger_url)
            open_url_new_tab(driver, url)
            return _json_bytes({"success": True})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)})

    if path == "/api/realtime/publish-one" and method == "POST":
        platform = str(body.get("platform") or "").strip()
        text = str(body.get("text") or "").strip()
        image_path = body.get("image_path")
        debugger_url = str(body.get("debugger_url") or "127.0.0.1:9223").strip()

        if not platform:
            return _json_bytes({"success": False, "error": "需要 platform"})
        if not text:
            return _json_bytes({"success": False, "error": "正文不能为空"})

        # 6 秒内同一 (platform,text,image) 直接拒，避免重复输入
        if not _publish_dedup_check(platform, text, image_path):
            return _json_bytes(
                {"success": False, "error": "刚刚已发过相同内容（6s 内去重）", "dedup": True},
                429,
            )

        # 串行发布，避免并发抢占 tab 反复输入
        lock_key = f"rt-publish|{platform}|{text[:64]}"
        if not _publish_lock_acquire(lock_key):
            return _json_bytes(
                {
                    "success": False,
                    "error": "发布锁等待超时（上一任务可能仍在浏览器中操作），请稍后重试",
                },
                429,
            )

        try:
            sys.path.insert(0, str(PROJECT_ROOT))
            from public.platforms.binance_square_publisher import BinanceSquarePublisher
            from public.platforms.okx_publisher import OkxPublisher
            from public.platforms.x_publisher import XPublisher
        except Exception as e:
            return _json_bytes({"success": False, "error": f"导入失败: {e}"})

        images = [image_path] if image_path and _Path(image_path).exists() else None

        try:
            if platform == "binance_square":
                pub = BinanceSquarePublisher(
                    square_url="https://www.binance.com/zh-CN/square",
                    platform_id="binance_square",
                    platform_name="币安广场",
                    debugger_url=debugger_url,
                    close_driver=False,
                )
                result = pub.publish(text=text, media_paths=images or [])
                return _json_bytes({"success": bool(result.get("success")), "result": result})
            elif platform == "okx":
                pub = OkxPublisher(
                    square_url="https://www.okx.com/cn/orbit",
                    platform_id="okx",
                    platform_name="OKX星球",
                    debugger_url=debugger_url,
                    close_driver=False,
                )
                result = pub.publish(text=text, media_paths=images or [])
                return _json_bytes({"success": bool(result.get("success")), "result": result})
            elif platform in ("x", "x-cdp"):
                pub = XPublisher(
                    platform_id="x-cdp",
                    platform_name="X",
                    debugger_url=debugger_url,
                    close_driver=False,
                )
                result = pub.publish(text=text, media_paths=images or [])
                return _json_bytes({"success": bool(result.get("success")), "result": result})
            else:
                return _json_bytes({"success": False, "error": f"未知平台: {platform}"})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)})
        finally:
            _publish_lock_release()

    # ——— 实时资讯 realtime_info（本地审阅，默认不外发）———
    if path == "/api/realtime/events" and method == "GET":
        from realtime_info.review.api import list_for_review
        from realtime_info.storage.db import init_db

        init_db()
        status = (query.get("status") or ["pending"])[0]
        module = (query.get("module") or [""])[0]
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except Exception:
            limit = 50
        try:
            offset = int((query.get("offset") or ["0"])[0])
        except Exception:
            offset = 0
        return _json_bytes(
            list_for_review(status=status, module=module, limit=limit, offset=offset)
        )

    if path == "/api/realtime/events" and method == "POST":
        from realtime_info.review.api import set_status
        from realtime_info.storage.db import init_db

        init_db()
        try:
            eid = int(body.get("id") or body.get("event_id") or 0)
        except Exception:
            eid = 0
        status = str(body.get("status") or "").strip()
        note = str(body.get("note") or "")
        if not eid or not status:
            return _json_bytes({"success": False, "error": "需要 id 与 status"}, 400)
        result = set_status(eid, status, note=note)
        code = 200 if result.get("success") else 400
        return _json_bytes(result, code)

    if path == "/api/realtime/stats" and method == "GET":
        from realtime_info.storage.db import init_db, stats as rt_stats

        init_db()
        return _json_bytes({"success": True, **rt_stats()})

    if path == "/api/realtime/ingest/tv" and method == "POST":
        from realtime_info.collectors.tv_webhook import handle_tv_webhook
        from realtime_info.storage.db import init_db

        init_db()
        skip = bool(body.get("skip_llm"))
        payload = body.get("payload") if "payload" in body else body
        result = handle_tv_webhook(payload, skip_llm=skip)
        code = 200 if result.get("ok") else 400
        return _json_bytes(result, code)

    if path == "/api/realtime/run" and method == "POST":
        from realtime_info.storage.db import init_db

        init_db()
        module = str(body.get("module") or "").strip()
        skip_llm = bool(body.get("skip_llm", True))
        if module == "oi_funding":
            from realtime_info.collectors.oi_funding import run_oi_funding_once

            return _json_bytes(
                {"success": True, "results": run_oi_funding_once(skip_llm=skip_llm)}
            )
        if module == "onchain":
            from realtime_info.collectors.onchain_free import run_onchain_once

            return _json_bytes(
                {"success": True, "results": run_onchain_once(skip_llm=skip_llm)}
            )
        if module == "kol":
            from realtime_info.collectors.kol import run_kol_once

            return _json_bytes(
                {"success": True, "results": run_kol_once(skip_llm=skip_llm)}
            )
        return _json_bytes(
            {"success": False, "error": "module 须为 oi_funding | onchain | kol"},
            400,
        )
    return None
