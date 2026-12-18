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


    if (
        path.startswith("/api/platforms/")
        or path.startswith("/api/posts")
        or path == "/api/crawl"
        or path.startswith("/api/crawl/")
        or path == "/api/keywords/expand"
    ):
        from console.posts_crawl_api import handle as handle_posts_crawl_api

        hit = handle_posts_crawl_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit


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

    if path.startswith("/api/corpus/"):
        from console.corpus_api import handle as handle_corpus_api

        hit = handle_corpus_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit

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


    if path == "/api/publish" or path.startswith("/api/publish/"):
        from console.publish_console_api import handle as handle_publish_console_api

        hit = handle_publish_console_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit

    if path.startswith("/api/realtime/") or path == "/api/cdp/goto":
        from console.realtime_api import handle as handle_realtime_api

        hit = handle_realtime_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit

    if path.startswith("/api/signals/") or path.startswith("/api/whisper/") or path.startswith("/api/task-os/live-watch"):
        from console.signals_api import handle as handle_signals_api

        hit = handle_signals_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit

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

    if path.startswith("/api/tweet-cards"):
        from console.tweet_cards_api import handle as handle_tweet_cards_api

        hit = handle_tweet_cards_api(method, path, query, body or {}, headers)
        if hit is not None:
            return hit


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
