# coding=utf-8
"""
TrendRadar 控制台 HTTP 服务
- 静态页：列表信号 / 灵感碰撞 / Prompt 创作 / CDP 发布
- 复用 crawler / create / public 现有能力
"""

from __future__ import annotations

import json
import os
import random
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler

from console.bounded_http import BoundedThreadingHTTPServer, default_max_request_threads
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"

import sys as _sys
if str(PROJECT_ROOT) not in _sys.path:
    _sys.path.insert(0, str(PROJECT_ROOT))
# 直接加载 cdp_common.py，绕过 public.__init__ 的 yaml 依赖
import importlib.util as _util
_spec = _util.spec_from_file_location(
    "_cdp_common", PROJECT_ROOT / "public" / "platforms" / "cdp_common.py"
)
_cdp_mod = _util.module_from_spec(_spec)
_spec.loader.exec_module(_cdp_mod)
human_pause = _cdp_mod.human_pause
del _spec, _cdp_mod, _util
STATE_PATH = PROJECT_ROOT / "output" / "trendradar_posts_state.json"
ARTICLES_DIR = PROJECT_ROOT / "output" / "articles"

# 全局发布锁：CDP 浏览器只能串行使用，避免并发抢占同一 tab 反复输入
_PUBLISH_LOCK = threading.RLock()
_PUBLISH_LOCK_KEY = None
_PUBLISH_LOCK_TIMEOUT = 0.05  # 50ms 快速尝试
_PUBLISH_LOCK_WAIT_PREEMPT = 120.0  # 终止上一任务后等待释放 CDP 锁
_LAST_PUBLISH_FINGERPRINT = {}
_LAST_PUBLISH_FINGERPRINT_TS = 0.0
_PUBLISH_DEDUP_WINDOW = 6.0  # 同一 (platform,text,image) 6s 内拒收


def _abort_active_publish_run(*, set_job=None) -> str:
    """终止进行中的 publish_run（新发布取代旧任务）。"""
    try:
        from console import publish_run as pr
        from signals.control import control_action

        jid = pr.active_run_id()
        if not jid:
            return ""
        control_action(jid, "stop")
        if set_job:
            set_job(
                jid,
                status="cancelled",
                message="已被新发布任务取代",
                control_status="stopped",
                finished_at=datetime.now().isoformat(timespec="seconds"),
            )
        return jid
    except Exception:
        return ""


def _publish_lock_acquire(key: str, *, preempt: bool = True) -> bool:
    """CDP 串行锁；若被占用且 preempt=True，则终止上一发布并等待释放。"""
    global _PUBLISH_LOCK_KEY
    if _PUBLISH_LOCK.acquire(blocking=True, timeout=_PUBLISH_LOCK_TIMEOUT):
        _PUBLISH_LOCK_KEY = key
        return True
    if not preempt:
        return False
    _abort_active_publish_run()
    if _PUBLISH_LOCK.acquire(blocking=True, timeout=_PUBLISH_LOCK_WAIT_PREEMPT):
        _PUBLISH_LOCK_KEY = key
        return True
    return False


def _publish_lock_release():
    global _PUBLISH_LOCK_KEY
    _PUBLISH_LOCK_KEY = None
    try:
        _PUBLISH_LOCK.release()
    except RuntimeError:
        pass


def _publish_dedup_check(platform: str, text: str, image_path):
    """6 秒内同一平台/正文/图片的发布只允许一次。"""
    global _LAST_PUBLISH_FINGERPRINT, _LAST_PUBLISH_FINGERPRINT_TS
    import time as _t
    fp = (platform, (text or "")[:120], str(image_path or ""))
    now = _t.time()
    if now - _LAST_PUBLISH_FINGERPRINT_TS < _PUBLISH_DEDUP_WINDOW \
            and _LAST_PUBLISH_FINGERPRINT == fp:
        return False
    _LAST_PUBLISH_FINGERPRINT = fp
    _LAST_PUBLISH_FINGERPRINT_TS = now
    return True

PLATFORM_DISPLAY = {
    "x-cdp": "X",
    "x": "X",
    "twitter": "X",
    "reddit": "Reddit",
    "telegram": "Telegram",
    "tg": "Telegram",
}

# 后台任务状态
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()

# 周期性资讯任务
_CRAWL_TASKS: Dict[str, Dict[str, Any]] = {}
_CRAWL_TASKS_LOCK = threading.Lock()
TASKS_PATH = PROJECT_ROOT / "output" / "console_crawl_tasks.json"


def _json_bytes(data: Any, status: int = 200) -> tuple[bytes, int, str]:
    body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return body, status, "application/json; charset=utf-8"


def _read_json_body(handler: SimpleHTTPRequestHandler) -> Dict[str, Any]:
    return _read_api_body(handler)


def _read_api_body(handler: SimpleHTTPRequestHandler) -> Dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    ctype = handler.headers.get("Content-Type") or ""
    if "multipart/form-data" in ctype.lower():
        from console.publish_api import parse_multipart

        return parse_multipart(raw, ctype)
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _publish_queue_module():
    """确保发布队列/缓存已初始化（避免 resolve_publish_media 等调用崩溃）。"""
    from console import publish_queue as pq

    try:
        pq.cache_root()
    except RuntimeError:
        pq.init(
            PROJECT_ROOT / "output" / "publish_queue.json",
            cache_root=PROJECT_ROOT / "output" / "publish_cache",
        )
    return pq


_STATE_LOCK = threading.Lock()


def _load_posts_state() -> Dict[str, Any]:
    if not STATE_PATH.exists():
        return {"version": 1, "generated_at": "", "platform_labels": {}, "posts": {}}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        return {"error": str(e), "posts": {}}


def _save_posts_state(state: Dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _STATE_LOCK:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)


def _normalize_tags(value: Any) -> List[str]:
    """标签按逗号/分号/竖线分隔；保留空格（支持多词标签）。"""
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,，;；|]+", value)
    elif isinstance(value, list):
        parts = [str(x) for x in value]
    else:
        parts = [str(value)]
    out: List[str] = []
    seen = set()
    for p in parts:
        tag = re.sub(r"\s+", " ", p).strip()
        if not tag or len(tag) > 40:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
    return out[:30]


def _normalize_post_key(value: str) -> str:
    s = (value or "").strip()
    if not s:
        return ""
    # 去掉末尾斜杠与 fragment，提升 href/key 匹配率
    s = s.split("#", 1)[0].rstrip("/")
    return s


def _find_post_ref(
    state: Dict[str, Any], platform_id: str = "", key: str = "", href: str = ""
) -> tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """
    定位帖子：返回 (platform_id, key, entry)。
    支持 key / href 互查，以及跨平台兜底扫描。
    """
    posts = state.get("posts") if isinstance(state.get("posts"), dict) else {}
    want_key = _normalize_post_key(key)
    want_href = _normalize_post_key(href) or want_key
    candidates = [want_key, want_href]
    # twitter.com <-> x.com
    for c in list(candidates):
        if "://twitter.com/" in c:
            candidates.append(c.replace("://twitter.com/", "://x.com/", 1))
        if "://x.com/" in c:
            candidates.append(c.replace("://x.com/", "://twitter.com/", 1))
    candidates = [c for c in dict.fromkeys(candidates) if c]

    plat_order: List[str] = []
    if platform_id and platform_id in posts:
        plat_order.append(platform_id)
    for p in posts.keys():
        if p not in plat_order:
            plat_order.append(str(p))

    for plat in plat_order:
        bucket = posts.get(plat)
        if not isinstance(bucket, dict):
            continue
        for cand in candidates:
            entry = bucket.get(cand)
            if isinstance(entry, dict):
                return str(plat), cand, entry
            # 有时 dict key 与 href 字段不一致
            for ek, ev in bucket.items():
                if not isinstance(ev, dict):
                    continue
                ek_n = _normalize_post_key(str(ek))
                href_n = _normalize_post_key(str(ev.get("href") or ""))
                if cand in (ek_n, href_n):
                    return str(plat), str(ek), ev
    return None, None, None


def _find_post_entry(
    state: Dict[str, Any], platform_id: str, key: str
) -> Optional[Dict[str, Any]]:
    _, _, entry = _find_post_ref(state, platform_id=platform_id, key=key)
    return entry


def _platform_display_name(platform_id: str, labels: Optional[Dict[str, Any]] = None) -> str:
    pid = str(platform_id or "").strip()
    if not pid:
        return "未知来源"
    if labels and labels.get(pid):
        # 旧标签可能是乱码/过长，优先用规范短名
        mapped = PLATFORM_DISPLAY.get(pid.lower())
        if mapped:
            return mapped
        return str(labels.get(pid))
    return PLATFORM_DISPLAY.get(pid.lower(), pid)


def _interleave_by_platform(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """按平台轮询混排，避免单一来源占满前 N 条。"""
    if not rows:
        return []
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    order: List[str] = []
    for row in rows:
        pid = str(row.get("platform_id") or "unknown")
        if pid not in buckets:
            order.append(pid)
        buckets[pid].append(row)
    if len(order) <= 1:
        return rows[: max(1, limit)]
    out: List[Dict[str, Any]] = []
    idx = {p: 0 for p in order}
    while len(out) < max(1, limit):
        progressed = False
        for p in order:
            i = idx[p]
            if i < len(buckets[p]):
                out.append(buckets[p][i])
                idx[p] = i + 1
                progressed = True
                if len(out) >= max(1, limit):
                    break
        if not progressed:
            break
    return out


def _platform_counts_from_state(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    posts = state.get("posts") if isinstance(state.get("posts"), dict) else {}
    labels = state.get("platform_labels") if isinstance(state.get("platform_labels"), dict) else {}
    out = []
    for pid, bucket in posts.items():
        n = len(bucket) if isinstance(bucket, dict) else 0
        out.append(
            {
                "id": str(pid),
                "name": _platform_display_name(str(pid), labels),
                "count": n,
            }
        )
    out.sort(key=lambda x: (-int(x["count"]), str(x["name"]).lower()))
    return out


def _collect_post_stats(state: Dict[str, Any]) -> Dict[str, Any]:
    posts = state.get("posts") if isinstance(state.get("posts"), dict) else {}
    counts = {"all": 0, "active": 0, "archived": 0, "watch_later": 0, "tagged": 0}
    tag_map: Dict[str, int] = {}
    for bucket in posts.values():
        if not isinstance(bucket, dict):
            continue
        for entry in bucket.values():
            if not isinstance(entry, dict):
                continue
            counts["all"] += 1
            archived = bool(entry.get("archived"))
            later = bool(entry.get("watch_later"))
            tags = _normalize_tags(entry.get("tags"))
            if archived:
                counts["archived"] += 1
            else:
                counts["active"] += 1
            if later:
                counts["watch_later"] += 1
            if tags:
                counts["tagged"] += 1
            for t in tags:
                tag_map[t] = tag_map.get(t, 0) + 1
    tag_list = [
        {"name": name, "count": count}
        for name, count in sorted(tag_map.items(), key=lambda x: (-x[1], x[0].lower()))
    ]
    return {
        "counts": counts,
        "tags": tag_list,
        "platforms": _platform_counts_from_state(state),
    }


def _entry_public_meta(
    platform_id: str, key: str, entry: Dict[str, Any]
) -> Dict[str, Any]:
    return {
        "platform_id": platform_id,
        "key": key,
        "href": str(entry.get("href") or key),
        "title": str(entry.get("title") or ""),
        "archived": bool(entry.get("archived")),
        "archived_at": str(entry.get("archived_at") or ""),
        "watch_later": bool(entry.get("watch_later")),
        "watch_later_at": str(entry.get("watch_later_at") or ""),
        "tags": _normalize_tags(entry.get("tags")),
    }


def _persist_crawl_tasks() -> None:
    TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _CRAWL_TASKS_LOCK:
        dump = []
        for t in _CRAWL_TASKS.values():
            dump.append(
                {
                    "id": t.get("id"),
                    "keyword": t.get("keyword"),
                    "name": t.get("name") or t.get("keyword") or "",
                    "note": t.get("note") or "",
                    "schedule_mode": t.get("schedule_mode") or "interval",
                    "interval_min": t.get("interval_min", 30),
                    "jitter_min": t.get("jitter_min", 10),
                    "daily_hour": t.get("daily_hour", 9),
                    "expand": bool(t.get("expand", True)),
                    "platforms": t.get("platforms") or ["x-cdp", "reddit", "telegram"],
                    "enabled": bool(t.get("enabled", True)),
                    "created_at": t.get("created_at"),
                    "updated_at": t.get("updated_at") or t.get("created_at"),
                    "stopped_at": t.get("stopped_at"),
                    "last_run_at": t.get("last_run_at"),
                    "next_run_at": t.get("next_run_at"),
                    "last_status": t.get("last_status"),
                    "last_message": t.get("last_message"),
                    "run_count": t.get("run_count", 0),
                    "expansion": t.get("expansion"),
                }
            )
    with open(TASKS_PATH, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "tasks": dump}, f, ensure_ascii=False, indent=2)


def _next_interval_seconds(interval_min: int = 30, jitter_min: int = 10) -> int:
    base = max(5, int(interval_min or 30))
    jitter = max(0, int(jitter_min or 0))
    delta = random.randint(-jitter, jitter) if jitter else 0
    minutes = max(5, base + delta)
    return minutes * 60


def _seconds_until_daily(daily_hour: int = 9, jitter_min: int = 10) -> int:
    """距下次每日定点执行的秒数。"""
    hour = max(0, min(23, int(daily_hour if daily_hour is not None else 9)))
    now = datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target = target + timedelta(days=1)
    wait = (target - now).total_seconds()
    jitter = max(0, int(jitter_min or 0))
    if jitter:
        wait += random.randint(-jitter, jitter) * 60
    return max(60, int(wait))


def _task_wait_seconds(task: Dict[str, Any]) -> int:
    mode = str(task.get("schedule_mode") or "interval").strip().lower()
    if mode == "daily":
        return _seconds_until_daily(
            int(task.get("daily_hour") if task.get("daily_hour") is not None else 9),
            int(task.get("jitter_min") or 0),
        )
    return _next_interval_seconds(
        int(task.get("interval_min") or 30),
        int(task.get("jitter_min") or 10),
    )


def _schedule_label(task: Dict[str, Any]) -> str:
    mode = str(task.get("schedule_mode") or "interval").strip().lower()
    if mode == "daily":
        hour = int(task.get("daily_hour") if task.get("daily_hour") is not None else 9)
        return f"每天 {hour:02d}:00"
    interval = int(task.get("interval_min") or 30)
    jitter = int(task.get("jitter_min") or 0)
    if interval >= 1440 and interval % 1440 == 0:
        days = interval // 1440
        base = f"每 {days} 天" if days > 1 else "每天(间隔)"
    elif interval >= 60 and interval % 60 == 0:
        base = f"每 {interval // 60} 小时"
    else:
        base = f"每 {interval} 分钟"
    if jitter:
        return f"{base} ±{jitter} 分"
    return base


def _public_task_view(task: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": task.get("id"),
        "keyword": task.get("keyword"),
        "name": task.get("name") or task.get("keyword") or "",
        "note": task.get("note") or "",
        "schedule_mode": task.get("schedule_mode") or "interval",
        "schedule_label": _schedule_label(task),
        "interval_min": task.get("interval_min", 30),
        "jitter_min": task.get("jitter_min", 10),
        "daily_hour": task.get("daily_hour", 9),
        "expand": bool(task.get("expand", True)),
        "platforms": task.get("platforms") or [],
        "enabled": bool(task.get("enabled", True)),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at") or task.get("created_at"),
        "stopped_at": task.get("stopped_at"),
        "last_run_at": task.get("last_run_at"),
        "next_run_at": task.get("next_run_at"),
        "last_status": task.get("last_status"),
        "last_message": task.get("last_message"),
        "run_count": task.get("run_count", 0),
        "expansion": task.get("expansion"),
        "running": bool(task.get("_running")),
        "last_job_id": task.get("last_job_id"),
    }


def _normalize_task_platforms(platforms: Optional[List[str]]) -> List[str]:
    if not platforms:
        return ["x-cdp", "reddit", "telegram"]
    out = []
    seen = set()
    for p in platforms:
        pid = str(p).strip()
        if not pid:
            continue
        key = pid.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(pid)
    return out or ["x-cdp"]


def _find_reusable_task(keyword: str) -> Optional[Dict[str, Any]]:
    """按关键词复用历史任务（不区分大小写）。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return None
    with _CRAWL_TASKS_LOCK:
        for t in _CRAWL_TASKS.values():
            if str(t.get("keyword") or "").strip().lower() == kw:
                return t
    return None


def _ensure_task_runtime(task: Dict[str, Any]) -> None:
    if not isinstance(task.get("_stop"), threading.Event):
        task["_stop"] = threading.Event()
    task.setdefault("_running", False)


def _spawn_schedule_thread(task_id: str) -> None:
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task or not task.get("enabled"):
            return
        th = task.get("_thread")
        if isinstance(th, threading.Thread) and th.is_alive():
            return
        _ensure_task_runtime(task)
        stop_event: threading.Event = task["_stop"]
        stop_event.clear()
    thread = threading.Thread(target=_schedule_loop, args=(task_id,), daemon=True)
    thread.start()
    with _CRAWL_TASKS_LOCK:
        t = _CRAWL_TASKS.get(task_id)
        if t:
            t["_thread"] = thread


def _load_crawl_tasks() -> int:
    """从磁盘恢复历史周期任务；已启用的会自动续跑。"""
    if not TASKS_PATH.exists():
        return 0
    try:
        with open(TASKS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return 0
    raw_tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(raw_tasks, list):
        return 0
    restored = 0
    enabled_ids: List[str] = []
    with _CRAWL_TASKS_LOCK:
        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            task_id = str(item.get("id") or "").strip() or uuid.uuid4().hex[:10]
            keyword = str(item.get("keyword") or "").strip()
            if not keyword:
                continue
            mode = str(item.get("schedule_mode") or "interval").strip().lower()
            if mode not in ("interval", "daily"):
                mode = "interval"
            task = {
                "id": task_id,
                "keyword": keyword,
                "name": str(item.get("name") or keyword),
                "note": str(item.get("note") or ""),
                "schedule_mode": mode,
                "interval_min": max(5, int(item.get("interval_min") or 30)),
                "jitter_min": max(0, int(item.get("jitter_min") or 0)),
                "daily_hour": max(0, min(23, int(item.get("daily_hour") if item.get("daily_hour") is not None else 9))),
                "expand": bool(item.get("expand", True)),
                "platforms": _normalize_task_platforms(item.get("platforms")),
                "enabled": bool(item.get("enabled", False)),
                "created_at": item.get("created_at") or datetime.now().isoformat(timespec="seconds"),
                "updated_at": item.get("updated_at") or item.get("created_at"),
                "stopped_at": item.get("stopped_at"),
                "last_run_at": item.get("last_run_at"),
                "next_run_at": item.get("next_run_at"),
                "last_status": item.get("last_status") or ("idle" if not item.get("enabled") else "restored"),
                "last_message": item.get("last_message") or "已从历史恢复",
                "run_count": int(item.get("run_count") or 0),
                "expansion": item.get("expansion"),
                "_stop": threading.Event(),
                "_running": False,
            }
            if not task["enabled"]:
                task["_stop"].set()
            _CRAWL_TASKS[task_id] = task
            restored += 1
            if task["enabled"]:
                enabled_ids.append(task_id)
    for tid in enabled_ids:
        _spawn_schedule_thread(tid)
    return restored


def _apply_task_fields(task: Dict[str, Any], body: Dict[str, Any]) -> None:
    if "keyword" in body and str(body.get("keyword") or "").strip():
        task["keyword"] = str(body.get("keyword")).strip()
        if not task.get("name") or task.get("name") == task.get("id"):
            task["name"] = task["keyword"]
    if "name" in body and str(body.get("name") or "").strip():
        task["name"] = str(body.get("name")).strip()
    if "note" in body:
        task["note"] = str(body.get("note") or "").strip()
    if "schedule_mode" in body:
        mode = str(body.get("schedule_mode") or "interval").strip().lower()
        task["schedule_mode"] = mode if mode in ("interval", "daily") else "interval"
    if "interval_min" in body:
        try:
            task["interval_min"] = max(5, int(body.get("interval_min") or 30))
        except Exception:
            pass
    if "jitter_min" in body:
        try:
            task["jitter_min"] = max(0, int(body.get("jitter_min") or 0))
        except Exception:
            pass
    if "daily_hour" in body:
        try:
            task["daily_hour"] = max(0, min(23, int(body.get("daily_hour"))))
        except Exception:
            pass
    if "expand" in body:
        task["expand"] = bool(body.get("expand"))
    if "platforms" in body:
        plats = body.get("platforms")
        if isinstance(plats, str):
            plats = [p.strip() for p in re.split(r"[,，;；|\s]+", plats) if p.strip()]
        if isinstance(plats, list):
            task["platforms"] = _normalize_task_platforms(plats)
    task["updated_at"] = datetime.now().isoformat(timespec="seconds")



def _flatten_posts(
    state: Dict[str, Any],
    keyword: str = "",
    platform: str = "",
    view: str = "all",
    tag: str = "",
) -> List[Dict[str, Any]]:
    posts = state.get("posts") or {}
    labels = state.get("platform_labels") or {}
    kw = (keyword or "").strip().lower()
    plat = (platform or "").strip()
    view_mode = (view or "all").strip().lower()
    tag_filter = (tag or "").strip().lower()
    rows: List[Dict[str, Any]] = []

    for platform_id, bucket in posts.items():
        if plat and str(platform_id) != plat:
            continue
        if not isinstance(bucket, dict):
            continue
        for key, entry in bucket.items():
            if not isinstance(entry, dict):
                continue
            archived = bool(entry.get("archived"))
            watch_later = bool(entry.get("watch_later"))
            tags = _normalize_tags(entry.get("tags"))
            if view_mode == "active" and archived:
                continue
            if view_mode == "archived" and not archived:
                continue
            if view_mode in ("watch_later", "later") and not watch_later:
                continue
            if tag_filter and tag_filter not in [t.lower() for t in tags]:
                continue
            title = str(entry.get("title") or "")
            content = str(entry.get("content") or entry.get("raw") or "")
            summary = str(entry.get("summary") or "").strip()
            href = str(entry.get("href") or key)
            tags_hay = " ".join(tags)
            hay = f"{title} {content} {summary} {href} {tags_hay}".lower()
            if kw and kw not in hay:
                continue
            display = _platform_display_name(str(platform_id), labels)
            source = str(entry.get("source") or display)
            rows.append(
                {
                    "platform_id": str(platform_id),
                    "platform_name": display,
                    "source": source,
                    "key": key,
                    "href": href,
                    "title": title,
                    "raw": entry.get("raw") or "",
                    "content": entry.get("content") or "",
                    "summary": summary,
                    "author": entry.get("author") or "",
                    "fetched_at": entry.get("fetched_at") or "",
                    "first_fetched_at": entry.get("first_fetched_at") or entry.get("fetched_at") or "",
                    "star": entry.get("star", 0),
                    "isUseful": entry.get("isUseful", False),
                    "rank": entry.get("rank"),
                    "archived": archived,
                    "archived_at": str(entry.get("archived_at") or ""),
                    "watch_later": watch_later,
                    "watch_later_at": str(entry.get("watch_later_at") or ""),
                    "tags": tags,
                    "subreddit": str(entry.get("subreddit") or ""),
                    "chat": str(entry.get("chat") or ""),
                }
            )

    def sort_key(item: Dict[str, Any]):
        return str(item.get("fetched_at") or ""), str(item.get("title") or "")

    rows.sort(key=sort_key, reverse=True)
    return rows


def _set_job(job_id: str, **kwargs) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id, {"id": job_id})
        job.update(kwargs)
        _JOBS[job_id] = job


def _get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def _prepare_search_plan(
    keyword: str,
    expand: bool = True,
    platforms: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """衍生关键词并整理各平台查询。"""
    plats = [str(p).strip() for p in (platforms or ["x-cdp", "reddit", "telegram"]) if str(p).strip()]
    plan: Dict[str, Any] = {
        "keyword": keyword,
        "expand": expand,
        "platforms": plats,
        "seeds": [keyword] if keyword else [],
        "twitter_queries": [],
        "reddit_queries": [keyword] if keyword else [],
        "telegram_queries": [keyword] if keyword else [],
        "expansion": None,
    }
    if not keyword:
        return plan

    if expand:
        from console.keyword_expand import expand_keyword

        expansion = expand_keyword(keyword)
        plan["expansion"] = expansion
        if expansion.get("success"):
            seeds = expansion.get("seeds") or [keyword]
            plan["seeds"] = seeds
            plan["twitter_queries"] = expansion.get("twitter_queries") or []
            plan["reddit_queries"] = expansion.get("reddit_queries") or seeds[:4]
            plan["telegram_queries"] = expansion.get("telegram_queries") or seeds[:4]
    else:
        plan["twitter_queries"] = []
        plan["reddit_queries"] = [keyword]
        plan["telegram_queries"] = [keyword]
    return plan


def _run_crawl_job(
    job_id: str,
    keyword: str = "",
    expand: bool = True,
    platforms: Optional[List[str]] = None,
    task_id: Optional[str] = None,
) -> None:
    from utils.stdio_encoding import ensure_utf8_stdio, sanitize_for_console, safe_print

    ensure_utf8_stdio()
    _set_job(
        job_id,
        status="running",
        message="正在准备抓取…",
        started_at=datetime.now().isoformat(),
        keyword=keyword,
        expand=expand,
        platforms=platforms or [],
        task_id=task_id,
    )
    prev_kw = os.environ.get("X_SEARCH_KEYWORDS")
    prev_queries = os.environ.get("X_SEARCH_QUERIES")
    try:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))

        safe_print("=" * 60)
        safe_print(" [Crawl] 开始抓取")
        safe_print("=" * 60)
        if keyword:
            safe_print(f" 主题: {keyword}")
        else:
            safe_print(" 主题: (使用 config.yaml 默认)")

        plan = _prepare_search_plan(keyword, expand=expand, platforms=platforms)
        _set_job(
            job_id,
            message="衍生词已就绪，开始抓取…",
            expansion=plan.get("expansion"),
            plan={
                "seeds": plan.get("seeds"),
                "twitter_queries": plan.get("twitter_queries"),
                "reddit_queries": plan.get("reddit_queries"),
                "telegram_queries": plan.get("telegram_queries"),
                "platforms": plan.get("platforms"),
            },
        )
        if plan.get("expansion"):
            provider = (plan["expansion"] or {}).get("provider") or "ai"
            safe_print(f" 衍生来源: {provider}")
            tw = plan.get("twitter_queries") or []
            if tw:
                safe_print(f" Twitter 查询 {len(tw)} 条:")
                for q in tw[:6]:
                    safe_print(f"   · {sanitize_for_console(q)}")

        plats = {p.lower() for p in (plan.get("platforms") or [])}
        run_x = (not plats) or any(p in plats for p in ("x-cdp", "x", "twitter", "all"))
        run_reddit = (not plats) or any(p in plats for p in ("reddit", "all"))
        run_tg = (not plats) or any(p in plats for p in ("telegram", "tg", "all"))

        if run_x:
            if plan.get("twitter_queries"):
                os.environ["X_SEARCH_QUERIES"] = " | ".join(plan["twitter_queries"][:8])
                # 同时给 seeds，便于无 queries 兜底路径
                os.environ["X_SEARCH_KEYWORDS"] = ",".join((plan.get("seeds") or [keyword])[:8])
            elif keyword:
                os.environ.pop("X_SEARCH_QUERIES", None)
                os.environ["X_SEARCH_KEYWORDS"] = keyword
            else:
                os.environ.pop("X_SEARCH_KEYWORDS", None)
                os.environ.pop("X_SEARCH_QUERIES", None)

            safe_print(" 平台: X CDP 搜索工作流")
            safe_print("-" * 60)
            from crawler.index import main as crawl_main

            crawl_main()
        else:
            safe_print(" 跳过 X CDP（未选平台）")

        extra_summary = {}
        if run_reddit or run_tg:
            from console.extra_sources import run_extra_searches

            extra_platforms = []
            if run_reddit:
                extra_platforms.append("reddit")
            if run_tg:
                extra_platforms.append("telegram")
            safe_print(f" 额外源: {', '.join(extra_platforms)}")
            extra_summary = run_extra_searches(
                reddit_queries=plan.get("reddit_queries") if run_reddit else [],
                telegram_queries=plan.get("telegram_queries") if run_tg else [],
                platforms=extra_platforms,
            )

        state = _load_posts_state()
        # 列表过滤用主题词，避免衍生长查询匹配不到标题
        filter_kw = keyword
        rows = _flatten_posts(state, keyword=filter_kw)
        plat_counts = defaultdict(int)
        for row in rows:
            plat_counts[str(row.get("platform_id") or "?")] += 1
        plat_bits = []
        for pid, n in sorted(plat_counts.items(), key=lambda x: (-x[1], x[0])):
            plat_bits.append(f"{_platform_display_name(pid)} {n}")
        msg = f"抓取完成，匹配 {len(rows)} 条"
        if plat_bits:
            msg += "｜" + " / ".join(plat_bits)
        if extra_summary:
            msg += (
                f"（本轮 Reddit +{extra_summary.get('reddit', 0)} / "
                f"Telegram +{extra_summary.get('telegram', 0)}）"
            )
            errs = extra_summary.get("errors") or []
            if errs:
                # 把关键原因带进状态栏（截断避免过长）
                tip = str(errs[0])
                if len(tip) > 160:
                    tip = tip[:157] + "..."
                msg += f"；注意：{tip}"
        safe_print("-" * 60)
        safe_print(f" [Crawl] {msg}")
        if extra_summary and (extra_summary.get("errors") or []):
            safe_print(" 额外源说明:")
            for e in (extra_summary.get("errors") or [])[:5]:
                safe_print(f"  ! {sanitize_for_console(str(e))}")
            if int(extra_summary.get("telegram") or 0) == 0 and any(
                "Telegram" in str(e) for e in (extra_summary.get("errors") or [])
            ):
                safe_print(
                    "  提示: Telegram 需先运行 python messages/telegram_listener.py 登录生成会话"
                )
            if int(extra_summary.get("reddit") or 0) == 0:
                safe_print(
                    "  提示: Reddit 官方常 403；已尝试 Arctic Shift 兜底，请确认 HTTPS_PROXY 可用"
                )
        if rows:
            for i, row in enumerate(rows[:5], 1):
                title = sanitize_for_console((row.get("title") or "")[:80])
                src = row.get("platform_name") or row.get("platform_id")
                safe_print(f"  {i}. [{src}] {title}")
            if len(rows) > 5:
                safe_print(f"  ... 另有 {len(rows) - 5} 条，请在页面查看")
        safe_print("=" * 60)
        _set_job(
            job_id,
            status="done",
            message=msg,
            finished_at=datetime.now().isoformat(),
            matched_count=len(rows),
            keyword=keyword,
            extra=extra_summary,
            matched_platforms=[
                {
                    "id": pid,
                    "name": _platform_display_name(pid),
                    "count": n,
                }
                for pid, n in sorted(plat_counts.items(), key=lambda x: (-x[1], x[0]))
            ],
        )
        if task_id:
            with _CRAWL_TASKS_LOCK:
                t = _CRAWL_TASKS.get(task_id)
                if t:
                    t["last_run_at"] = datetime.now().isoformat(timespec="seconds")
                    t["last_status"] = "done"
                    t["last_message"] = msg
                    t["run_count"] = int(t.get("run_count") or 0) + 1
                    t["expansion"] = plan.get("expansion")
            _persist_crawl_tasks()
    except Exception as e:
        err = sanitize_for_console(str(e))
        safe_print("=" * 60)
        safe_print(f" [Crawl] 失败: {err}")
        safe_print("=" * 60)
        _set_job(
            job_id,
            status="error",
            message=err,
            detail=sanitize_for_console(traceback.format_exc()),
            finished_at=datetime.now().isoformat(),
        )
        if task_id:
            with _CRAWL_TASKS_LOCK:
                t = _CRAWL_TASKS.get(task_id)
                if t:
                    t["last_run_at"] = datetime.now().isoformat(timespec="seconds")
                    t["last_status"] = "error"
                    t["last_message"] = err
                    t["run_count"] = int(t.get("run_count") or 0) + 1
            _persist_crawl_tasks()
    finally:
        if prev_kw is None:
            os.environ.pop("X_SEARCH_KEYWORDS", None)
        else:
            os.environ["X_SEARCH_KEYWORDS"] = prev_kw
        if prev_queries is None:
            os.environ.pop("X_SEARCH_QUERIES", None)
        else:
            os.environ["X_SEARCH_QUERIES"] = prev_queries


def _schedule_loop(task_id: str) -> None:
    while True:
        with _CRAWL_TASKS_LOCK:
            task = _CRAWL_TASKS.get(task_id)
            if not task or not task.get("enabled"):
                return
            stop_event: threading.Event = task["_stop"]
            keyword = str(task.get("keyword") or "")
            expand = bool(task.get("expand", True))
            platforms = list(task.get("platforms") or [])
            wait_sec = _task_wait_seconds(task)

        next_at = datetime.now().timestamp() + wait_sec
        with _CRAWL_TASKS_LOCK:
            t = _CRAWL_TASKS.get(task_id)
            if t:
                t["next_run_at"] = datetime.fromtimestamp(next_at).isoformat(timespec="seconds")
        _persist_crawl_tasks()

        if stop_event.wait(wait_sec):
            return

        with _CRAWL_TASKS_LOCK:
            task = _CRAWL_TASKS.get(task_id)
            if not task or not task.get("enabled"):
                return
            if task.get("_running"):
                continue
            task["_running"] = True

        job_id = uuid.uuid4().hex[:12]
        _set_job(job_id, status="queued", message="周期任务触发", keyword=keyword, task_id=task_id)
        try:
            with _CRAWL_TASKS_LOCK:
                t = _CRAWL_TASKS.get(task_id)
                if t:
                    t["last_job_id"] = job_id
            _run_crawl_job(
                job_id,
                keyword=keyword,
                expand=expand,
                platforms=platforms,
                task_id=task_id,
            )
        finally:
            with _CRAWL_TASKS_LOCK:
                t = _CRAWL_TASKS.get(task_id)
                if t:
                    t["_running"] = False


def _run_task_once(task_id: str) -> Optional[str]:
    """立即执行一次已有任务，返回 job_id。"""
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task:
            return None
        if task.get("_running"):
            return str(task.get("last_job_id") or "")
        keyword = str(task.get("keyword") or "")
        expand = bool(task.get("expand", True))
        platforms = list(task.get("platforms") or [])
        task["_running"] = True
    job_id = uuid.uuid4().hex[:12]
    _set_job(job_id, status="queued", message="手动触发执行", keyword=keyword, task_id=task_id)

    def _worker():
        try:
            _run_crawl_job(
                job_id,
                keyword=keyword,
                expand=expand,
                platforms=platforms,
                task_id=task_id,
            )
        finally:
            with _CRAWL_TASKS_LOCK:
                t = _CRAWL_TASKS.get(task_id)
                if t:
                    t["_running"] = False

    with _CRAWL_TASKS_LOCK:
        t = _CRAWL_TASKS.get(task_id)
        if t:
            t["last_job_id"] = job_id
            t["last_message"] = "已手动触发"
            t["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _persist_crawl_tasks()
    threading.Thread(target=_worker, daemon=True).start()
    return job_id


def _start_crawl_task(
    keyword: str,
    interval_min: int = 30,
    jitter_min: int = 10,
    expand: bool = True,
    platforms: Optional[List[str]] = None,
    run_now: bool = True,
    schedule_mode: str = "interval",
    daily_hour: int = 9,
    name: str = "",
    note: str = "",
    reuse: bool = True,
) -> Dict[str, Any]:
    keyword = (keyword or "").strip()
    plats = _normalize_task_platforms(platforms)
    mode = (schedule_mode or "interval").strip().lower()
    if mode not in ("interval", "daily"):
        mode = "interval"

    existing = _find_reusable_task(keyword) if reuse else None
    if existing:
        task_id = str(existing.get("id"))
        with _CRAWL_TASKS_LOCK:
            task = _CRAWL_TASKS.get(task_id)
            if task:
                _apply_task_fields(
                    task,
                    {
                        "keyword": keyword,
                        "name": name or task.get("name") or keyword,
                        "note": note if note is not None else task.get("note") or "",
                        "schedule_mode": mode,
                        "interval_min": interval_min,
                        "jitter_min": jitter_min,
                        "daily_hour": daily_hour,
                        "expand": expand,
                        "platforms": plats,
                    },
                )
                task["enabled"] = True
                task["stopped_at"] = None
                task["last_status"] = "queued" if run_now else "idle"
                task["last_message"] = "已复用历史任务并启动"
                _ensure_task_runtime(task)
                stop_event: threading.Event = task["_stop"]
                # 先停旧循环，再清事件并拉起
                stop_event.set()
                task["_stop"] = threading.Event()
                existing = task
            else:
                existing = None
        if existing:
            _persist_crawl_tasks()
            time.sleep(0.05)
            _spawn_schedule_thread(task_id)
            job_id = _run_task_once(task_id) if run_now else None
            with _CRAWL_TASKS_LOCK:
                view = _public_task_view(_CRAWL_TASKS[task_id])
            if job_id:
                view["last_job_id"] = job_id
            return view

    task_id = uuid.uuid4().hex[:10]
    stop_event = threading.Event()
    now = datetime.now().isoformat(timespec="seconds")
    task = {
        "id": task_id,
        "keyword": keyword,
        "name": (name or keyword).strip() or keyword,
        "note": (note or "").strip(),
        "schedule_mode": mode,
        "interval_min": max(5, int(interval_min or 30)),
        "jitter_min": max(0, int(jitter_min or 0)),
        "daily_hour": max(0, min(23, int(daily_hour if daily_hour is not None else 9))),
        "expand": bool(expand),
        "platforms": plats,
        "enabled": True,
        "created_at": now,
        "updated_at": now,
        "stopped_at": None,
        "last_run_at": None,
        "next_run_at": None,
        "last_status": "queued" if run_now else "idle",
        "last_message": "已创建周期任务",
        "run_count": 0,
        "expansion": None,
        "_stop": stop_event,
        "_running": False,
    }
    with _CRAWL_TASKS_LOCK:
        _CRAWL_TASKS[task_id] = task
    _persist_crawl_tasks()

    job_id = None
    if run_now:
        job_id = _run_task_once(task_id)

    _spawn_schedule_thread(task_id)
    with _CRAWL_TASKS_LOCK:
        view = _public_task_view(_CRAWL_TASKS[task_id])
    if job_id:
        view["last_job_id"] = job_id
    return view


def _stop_crawl_task(task_id: str) -> bool:
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task:
            return False
        task["enabled"] = False
        task["stopped_at"] = datetime.now().isoformat(timespec="seconds")
        task["updated_at"] = task["stopped_at"]
        task["last_message"] = "已停止（仍保留在历史任务库）"
        task["last_status"] = "stopped"
        task["next_run_at"] = None
        stop_event = task.get("_stop")
        if isinstance(stop_event, threading.Event):
            stop_event.set()
    _persist_crawl_tasks()
    return True


def _resume_crawl_task(task_id: str, run_now: bool = False) -> Optional[Dict[str, Any]]:
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task:
            return None
        task["enabled"] = True
        task["stopped_at"] = None
        task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        task["last_message"] = "已重新启动"
        task["last_status"] = "idle"
        _ensure_task_runtime(task)
        stop_event: threading.Event = task["_stop"]
        stop_event.clear()
    _persist_crawl_tasks()
    _spawn_schedule_thread(task_id)
    job_id = None
    if run_now:
        job_id = _run_task_once(task_id)
    with _CRAWL_TASKS_LOCK:
        view = _public_task_view(_CRAWL_TASKS[task_id])
    if job_id:
        view["last_job_id"] = job_id
    return view


def _delete_crawl_task(task_id: str) -> bool:
    """从历史库永久删除。"""
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task:
            return False
        task["enabled"] = False
        stop_event = task.get("_stop")
        if isinstance(stop_event, threading.Event):
            stop_event.set()
        del _CRAWL_TASKS[task_id]
    _persist_crawl_tasks()
    return True


def _update_crawl_task(task_id: str, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    with _CRAWL_TASKS_LOCK:
        task = _CRAWL_TASKS.get(task_id)
        if not task:
            return None
        _apply_task_fields(task, body)
        # 若正在运行，重启调度线程以应用新间隔（通过 stop + respawn）
        need_respawn = bool(task.get("enabled"))
        if need_respawn:
            stop_event = task.get("_stop")
            if isinstance(stop_event, threading.Event):
                stop_event.set()
            task["_stop"] = threading.Event()
    _persist_crawl_tasks()
    if need_respawn:
        # 稍等旧循环退出
        time.sleep(0.05)
        _spawn_schedule_thread(task_id)
    with _CRAWL_TASKS_LOCK:
        return _public_task_view(_CRAWL_TASKS[task_id])

def _list_articles(limit: int = 50) -> List[Dict[str, Any]]:
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(ARTICLES_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    items = []
    for path in files[: max(1, limit)]:
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            text = ""
        title = path.stem
        for line in text.splitlines():
            if line.startswith("#"):
                title = line.lstrip("#").strip() or title
                break
        items.append(
            {
                "path": str(path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                "name": path.name,
                "title": title,
                "mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "size": path.stat().st_size,
            }
        )
    return items


def _read_article(rel_path: str) -> Dict[str, Any]:
    path = (PROJECT_ROOT / rel_path).resolve()
    if not str(path).startswith(str(ARTICLES_DIR.resolve())):
        return {"success": False, "error": "非法路径"}
    if not path.exists():
        return {"success": False, "error": "文件不存在"}
    text = path.read_text(encoding="utf-8")
    title = path.stem
    body = text
    lines = text.splitlines()
    if lines and lines[0].startswith("#"):
        title = lines[0].lstrip("#").strip()
        body = "\n".join(lines[1:]).strip()
        # 去掉前置元信息块
        if body.startswith("**生成时间**"):
            parts = re.split(r"\n---\n", body, maxsplit=1)
            if len(parts) == 2:
                body = parts[1].strip()
    return {"success": True, "path": rel_path, "title": title, "content": body, "raw": text}


def _save_article(topic: str, content: str, meta: Optional[Dict[str, Any]] = None) -> str:
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]+', "_", (topic or "untitled")[:40]).strip() or "untitled"
    filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe}.md"
    path = ARTICLES_DIR / filename
    meta = meta or {}
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {topic}\n\n")
        f.write(f"**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        if meta.get("platform"):
            f.write(f"**平台**: {meta['platform']}\n\n")
        if meta.get("style"):
            f.write(f"**风格**: {meta['style']}\n\n")
        f.write("---\n\n")
        f.write(content or "")
    return str(path.relative_to(PROJECT_ROOT)).replace("\\", "/")


def handle_api(
    method: str,
    path: str,
    query: Dict[str, List[str]],
    body: Dict[str, Any],
    headers: Optional[Any] = None,
) -> tuple[bytes, int, str]:
    if path.startswith("/api/v1/publish"):
        from console.publish_api import handle as handle_publish_v1

        return handle_publish_v1(method, path, query, body or {}, headers)

    if path.startswith("/api/v1/trade-signal"):
        from console.trade_signal_api import handle as handle_trade_signal_v1

        return handle_trade_signal_v1(method, path, query, body or {}, headers)

    if path.startswith("/api/tasks"):
        from console.tasks_api import handle as handle_tasks_api

        return handle_tasks_api(method, path, query, body or {})

    # ── 文件代理：/api/file/<safe-path> 避免浏览器 file:// 限制 ──────
    import urllib.parse
    if path.startswith("/api/file/"):
        import urllib.parse
        safe_path = urllib.parse.unquote(path[10:])
        safe_path = (PROJECT_ROOT / safe_path).resolve()
        if not str(safe_path).startswith(str(PROJECT_ROOT)):
            return '{"error":"非法路径"}'.encode("utf-8"), 403, "application/json"
        if not safe_path.is_file():
            return '{"error":"文件不存在"}'.encode("utf-8"), 404, "application/json"
        ext = safe_path.suffix.lower()
        ctype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                 "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml"}.get(ext.lstrip("."), "application/octet-stream")
        return safe_path.read_bytes(), 200, ctype

    if path == "/api/file/exists":
        import urllib.parse
        raw = (query.get("path") or [None])[0]
        if not raw:
            return b'{"exists":false}', 200, "application/json"
        p = _Path(urllib.parse.unquote(raw)).resolve()
        return _json_bytes({"exists": p.is_file() and p.stat().st_size > 0})

    # ── 文件上传：粘贴图片或拖拽图片 ───────────────────────────────
    if path == "/api/file/upload" and method == "POST":
        try:
            import urllib.parse, base64, re
            b64 = body.get("base64", "") if isinstance(body, dict) else ""

            if not b64:
                b64 = (query.get("base64") or [None])[0]

            if not b64:
                return _json_bytes({"success": False, "error": "无图片数据"})

            # 去除 data:image/xxx;base64, 前缀
            b64 = re.sub(r"^data:image/\w+;base64,", "", b64)
            img_bytes = base64.b64decode(b64)
            ext = "png"
            # 检测格式
            if img_bytes[:4] == b"\xff\xd8\xff":
                ext = "jpg"
            elif img_bytes[:8] == b"\x89PNG\r\n\x1a\n":
                ext = "png"
            elif img_bytes[:3] == b"GIF":
                ext = "gif"
            elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
                ext = "webp"

            filename = f"rt_manual_{uuid.uuid4().hex[:12]}.{ext}"
            upload_dir = PROJECT_ROOT / "uploads" / "rt"
            upload_dir.mkdir(parents=True, exist_ok=True)
            file_path = upload_dir / filename
            file_path.write_bytes(img_bytes)
            rel_path = str(file_path.relative_to(PROJECT_ROOT)).replace("\\", "/")
            return _json_bytes({"success": True, "path": rel_path})
        except Exception as e:
            return _json_bytes({"success": False, "error": str(e)})

    if path == "/api/health":
        return _json_bytes(
            {
                "ok": True,
                "service": "TrendRadar Console",
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "state_exists": STATE_PATH.exists(),
            }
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

    if path.startswith("/api/jobs/") and method == "GET":
        job_id = path.split("/api/jobs/", 1)[1].strip("/")
        job = _get_job(job_id)
        if not job:
            return _json_bytes({"success": False, "error": "任务不存在"}, 404)
        return _json_bytes({"success": True, "job": job})

    if path == "/api/articles" and method == "GET":
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except Exception:
            limit = 50
        return _json_bytes({"success": True, "items": _list_articles(limit)})

    if path == "/api/article" and method == "GET":
        rel = (query.get("path") or [""])[0]
        return _json_bytes(_read_article(rel))

    # ---------- 语料库 corpus（拆解 / CRUD / 再生成） ----------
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

    if path == "/api/create" and method == "POST":
        topic = str(body.get("topic") or "").strip()
        if not topic:
            return _json_bytes({"success": False, "error": "请填写主题或关键词"}, 400)
        requirements = str(body.get("prompt") or body.get("requirements") or "").strip()
        platform = str(body.get("platform") or "通用").strip() or "通用"
        content_type = str(body.get("type") or "技术文章").strip() or "技术文章"
        style = str(body.get("style") or "专业").strip() or "专业"
        try:
            words = int(body.get("words") or 2000)
        except Exception:
            words = 2000

        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from create.index import generate_article_by_topic

        result = generate_article_by_topic(
            topic=topic,
            requirements=requirements,
            platform=platform,
            content_type=content_type,
            word_count=words,
            style=style,
        )
        saved = ""
        if result.get("success") and result.get("content"):
            saved = _save_article(
                topic,
                result["content"],
                {"platform": platform, "style": style},
            )
            result["saved_path"] = saved
        return _json_bytes(result)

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

                cfg = gcfg()
                handles = body.get("handles") or cfg.get("kol_realtime_handles") or []
                result = run_kol_realtime_batch(
                    handles=handles if isinstance(handles, list) else [],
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

    return _json_bytes({"success": False, "error": f"未知接口: {path}"}, 404)


# 前端轮询接口 — 不在控制台打印每条 HTTP 访问
_QUIET_GET_PATHS = (
    "/api/health",
    "/api/crawl/tasks",
    "/api/publish/queue",
    "/api/posts/stats",
    "/api/corpus/stats",
    "/api/signals/config",
    "/api/signals/cards",
    "/api/signals/watch",
    "/api/signals/cycle",
    "/api/jobs/",
    "/api/v1/publish/jobs/",
)


class ConsoleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        try:
            msg = fmt % args
        except Exception:
            msg = str(fmt)
        # 成功的 GET（含静态资源、轮询）不打印；仅记录写操作与失败
        if '"GET ' in msg:
            if not re.search(r"\s(4\d\d|5\d\d)\s", msg):
                if any(p in msg for p in _QUIET_GET_PATHS):
                    return
                if any(ext in msg for ext in ('.js"', '.css"', '.html"', '.ico"', '.png"', '.svg"', '.woff"')):
                    return
                return
        if any(m in msg for m in ('"POST ', '"PUT ', '"PATCH ', '"DELETE ')):
            print(f"[console] {msg}", flush=True)
            return
        if re.search(r"\s(4\d\d|5\d\d)\s", msg):
            print(f"[console] {msg}", flush=True)

    def _send(self, payload: bytes, status: int, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 浏览器刷新、切 Tab 或前端 abort 时会断开，属正常情况
            pass

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-Publish-Token",
        )
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            body, status, ctype = handle_api(
                "GET", parsed.path, parse_qs(parsed.query), {}, headers=self.headers
            )
            self._send(body, status, ctype)
            return
        if parsed.path in ("/", "/index.html", "/taxonomy"):
            index = STATIC_DIR / "index.html"
            data = index.read_bytes()
            self._send(data, 200, "text/html; charset=utf-8")
            return
        super().do_GET()

    def do_POST(self) -> None:
        self._dispatch_api("POST")

    def do_PUT(self) -> None:
        self._dispatch_api("PUT")

    def _dispatch_api(self, method: str) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            try:
                req_body = _read_api_body(self) if method in ("POST", "PUT", "PATCH") else {}
                body, status, ctype = handle_api(
                    method,
                    parsed.path,
                    parse_qs(parsed.query),
                    req_body,
                    headers=self.headers,
                )
                self._send(body, status, ctype)
            except Exception as e:
                traceback.print_exc()
                self._send(*_json_bytes({"success": False, "error": str(e)}, 500))
            return
        self._send(*_json_bytes({"success": False, "error": "Not Found"}, 404))

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            body, status, ctype = handle_api(
                "DELETE", parsed.path, parse_qs(parsed.query), {}, headers=self.headers
            )
            self._send(body, status, ctype)
            return
        self._send(*_json_bytes({"success": False, "error": "Not Found"}, 404))


def _pids_listening_on_port(port: int) -> List[int]:
    """返回正在监听指定端口的进程 PID（排除当前进程）。"""
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return []
    my_pid = os.getpid()
    pids: List[int] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            pid = int(line)
        except ValueError:
            continue
        if pid != my_pid and pid not in pids:
            pids.append(pid)
    return pids


def _free_port(port: int, log=print) -> None:
    """启动前释放端口：先 SIGTERM，仍占用则 SIGKILL。"""
    pids = _pids_listening_on_port(port)
    if not pids:
        return
    log(f" 端口 {port} 已被占用，正在结束进程: {', '.join(map(str, pids))}")
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError as e:
            log(f" 无法结束进程 {pid}: {e}")
    deadline = time.time() + 2.0
    while time.time() < deadline:
        alive = _pids_listening_on_port(port)
        if not alive:
            log(f" 端口 {port} 已释放")
            return
        time.sleep(0.15)
    for pid in _pids_listening_on_port(port):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    time.sleep(0.2)
    still = _pids_listening_on_port(port)
    if still:
        raise OSError(f"端口 {port} 仍被占用: {', '.join(map(str, still))}")
    log(f" 端口 {port} 已强制释放")


def run_server(host: str = "127.0.0.1", port: int = 8787, open_browser: bool = False) -> None:
    from utils.stdio_encoding import ensure_utf8_stdio, safe_print
    from utils.fd_limits import raise_nofile_limit

    ensure_utf8_stdio()
    raise_nofile_limit(minimum=16384)
    if not os.environ.get("CARDS_API_KEY", "").strip():
        try:
            from signals.push import resolve_cards_api_key

            os.environ["CARDS_API_KEY"] = resolve_cards_api_key()
        except Exception:
            pass
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    restored = _load_crawl_tasks()
    queue_n = 0
    try:
        from console import publish_queue as pq

        queue_n = pq.init(
            PROJECT_ROOT / "output" / "publish_queue.json",
            cache_root=PROJECT_ROOT / "output" / "publish_cache",
        )
    except Exception as e:
        safe_print(f" 发布队列初始化跳过: {e}")
    try:
        from corpus.db import init_db as init_corpus_db

        init_corpus_db()
    except Exception as e:
        safe_print(f" 语料库初始化跳过: {e}")
    watch_on = False
    cycle_on = False
    bs_cycle_on = False
    try:
        from signals.cycle_watcher import start_cycle_watcher
        from signals.store import get_config as _sig_cfg
        from signals.watcher import start_watcher

        _sc = _sig_cfg() or {}
        watch_on = bool(_sc.get("watch_enabled"))
        cycle_on = bool(_sc.get("cycle_enabled"))
        if watch_on:
            start_watcher(force=True)
        if cycle_on:
            start_cycle_watcher(force=True)
    except Exception as e:
        safe_print(f" 列表信号监听初始化跳过: {e}")
    try:
        from signals.binance_square.cycle_watcher import start_cycle_watcher as start_bs_cycle
        from signals.binance_square.store import load_config as _bs_cfg

        _bc = _bs_cfg() or {}
        bs_cycle_on = bool(_bc.get("cycle_enabled"))
        if bs_cycle_on:
            start_bs_cycle(force=True)
    except Exception as e:
        safe_print(f" 币安 Square 周期抓取初始化跳过: {e}")
    bct_cycle_on = False
    try:
        from signals.binance_copy_trading.cycle_watcher import (
            start_cycle_watcher as start_bct_cycle,
        )
        from signals.binance_copy_trading.store import load_config as _bct_cfg

        _ct = _bct_cfg() or {}
        bct_cycle_on = bool(_ct.get("cycle_enabled"))
        if bct_cycle_on:
            start_bct_cycle(force=True)
    except Exception as e:
        safe_print(f" 币安带单周期抓取初始化跳过: {e}")
    kol_rt_on = False
    try:
        from signals.kol_realtime_watcher import start_kol_realtime_watcher
        from signals.store import get_config as _sig_cfg2

        _kr = _sig_cfg2() or {}
        kol_rt_on = bool(_kr.get("kol_realtime_enabled"))
        if kol_rt_on:
            start_kol_realtime_watcher(force=True)
    except Exception as e:
        safe_print(f" KOL 实时抓取初始化跳过: {e}")
    live_watch_sched = False
    try:
        from console import task_os_live_watch as tolw

        live_watch_sched = tolw.start_scheduler()
    except Exception as e:
        safe_print(f" task-os 实时关注调度跳过: {e}")
    _free_port(port, log=safe_print)
    max_http = default_max_request_threads()
    server = BoundedThreadingHTTPServer(
        (host, port), ConsoleHandler, max_request_threads=max_http
    )
    url = f"http://{host}:{port}/"
    safe_print("=" * 60)
    safe_print(" TrendRadar Console")
    safe_print("=" * 60)
    safe_print(f" 地址: {url}")
    safe_print(f" HTTP 并发上限: {max_http} 路（环境变量 CONSOLE_HTTP_MAX_THREADS 可调）")
    safe_print(" 功能: 列表信号(分时CDP) / 语料库 / Prompt 创作 / CDP 发布")
    try:
        from utils.crawl_cdp import resolve_crawl_debugger_url

        cdp_host = resolve_crawl_debugger_url()
    except Exception:
        cdp_host = "127.0.0.1:9223"
    safe_print(f" 抓取 CDP: {cdp_host}（可改 config crawler.x_cdp.debugger_url 或 CDP_DEBUGGER_URL）")
    safe_print(" 抓取日志: 列表信号 → [signals]（含发帖人/正文/时间/是否交易信号）")
    if restored:
        active = sum(1 for t in _CRAWL_TASKS.values() if t.get("enabled"))
        safe_print(f" 周期任务库: 已恢复 {restored} 条（运行中 {active}）")
    if queue_n:
        safe_print(f" 发布队列: 已恢复 {queue_n} 条（到点自动发）")
    if watch_on:
        safe_print(" 列表信号: 分时自动监听已开启（北京时间阶梯频率）")
    if cycle_on:
        safe_print(" 列表信号: 周期抓取已开启（5–15 分钟随机间隔，首次最多 8h）")
    if bs_cycle_on:
        safe_print(" 币安 Square: 周期抓取已开启（5–15 分钟随机间隔）")
    if bct_cycle_on:
        safe_print(" 币安带单: 周期抓取已开启（5–15 分钟随机间隔）")
    if kol_rt_on:
        safe_print(" KOL 实时: 周期抓取已开启（列表信号 Tab 配置间隔）")
    if live_watch_sched:
        safe_print(" task-os 实时关注: 整点调度已开启（0/8/12/16/20 · 默认 push GitHub）")
    safe_print(" 外部发布: POST /api/v1/publish  （文档 docs/cdp-publish-api.md）")
    safe_print(" 交易信号发布: POST /api/v1/trade-signal/publish  （AI+OI截图→发布）")
    safe_print(" 按 Ctrl+C 停止")
    safe_print("=" * 60)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        safe_print("")
        safe_print("=" * 60)
        safe_print(" 已停止控制台服务")
        safe_print("=" * 60)
    finally:
        server.server_close()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="TrendRadar 一体化控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--browser", action="store_true", help="启动后自动打开浏览器")
    parser.add_argument("--no-browser", action="store_true", help="（已默认不打开，可忽略）")
    args = parser.parse_args()
    open_browser = bool(args.browser) and not args.no_browser
    run_server(host=args.host, port=args.port, open_browser=open_browser)


if __name__ == "__main__":
    main()
