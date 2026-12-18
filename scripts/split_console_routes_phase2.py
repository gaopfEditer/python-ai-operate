# Split posts/crawl and tweet-cards from console/app.py
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "console"
APP = ROOT / "app.py"
lines = APP.read_text(encoding="utf-8").splitlines()

POSTS_CRAWL_IMPORT = '''# coding=utf-8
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
        _load_crawl_tasks,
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

'''

TWEET_CARDS_IMPORT = '''# coding=utf-8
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

'''

FOOTER = "\n    return None\n"

# 0-based line indices in current app.py
PC_START, PC_END = 1428, 1810
TC_START, TC_END = 1895, 1998

(ROOT / "posts_crawl_api.py").write_text(
    POSTS_CRAWL_IMPORT + "\n".join(lines[PC_START : PC_END + 1]) + FOOTER,
    encoding="utf-8",
)
(ROOT / "tweet_cards_api.py").write_text(
    TWEET_CARDS_IMPORT + "\n".join(lines[TC_START : TC_END + 1]) + FOOTER,
    encoding="utf-8",
)

# Rebuild handle_api body: health..(before platforms) + delegates + jobs+articles + corpus..(before tweet) + delegates + 404
health_end = PC_START  # exclusive: lines[:1428]
jobs_articles = lines[1811:1830]  # jobs + articles block

corpus_idx = next(i for i, ln in enumerate(lines) if 'startswith("/api/corpus/")' in ln)
signals_idx = next(i for i, ln in enumerate(lines) if 'startswith("/api/signals/")' in ln)

middle_delegates = lines[corpus_idx:signals_idx + 5]  # corpus through signals hit return
# signals block ends before tweet comment at TC_START
tail_start = TC_END + 1  # final 404 return
tail = lines[tail_start:]

delegates_pc = [
    "",
    '    if (',
    '        path.startswith("/api/platforms/")',
    '        or path.startswith("/api/posts")',
    '        or path == "/api/crawl"',
    '        or path.startswith("/api/crawl/")',
    '        or path == "/api/keywords/expand"',
    '    ):',
    "        from console.posts_crawl_api import handle as handle_posts_crawl_api",
    "",
    "        hit = handle_posts_crawl_api(method, path, query, body or {}, headers)",
    "        if hit is not None:",
    "            return hit",
    "",
]

delegates_tc = [
    "",
    '    if path.startswith("/api/tweet-cards"):',
    "        from console.tweet_cards_api import handle as handle_tweet_cards_api",
    "",
    "        hit = handle_tweet_cards_api(method, path, query, body or {}, headers)",
    "        if hit is not None:",
    "            return hit",
    "",
]

# middle_delegates includes tweet cards inline - strip from after signals to before 404
sig_end = next(i for i, ln in enumerate(lines) if i > signals_idx and ln.strip().startswith("if path.startswith(\"/api/tweet-cards"))
middle_clean = lines[corpus_idx:sig_end - 1]  # through signals delegate blank after return hit

new_lines = (
    lines[:health_end]
    + delegates_pc
    + jobs_articles
    + middle_clean
    + delegates_tc
    + tail
)
APP.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
print(
    "posts_crawl",
    len((ROOT / "posts_crawl_api.py").read_text(encoding="utf-8").splitlines()),
    "tweet_cards",
    len((ROOT / "tweet_cards_api.py").read_text(encoding="utf-8").splitlines()),
    "app",
    len(new_lines),
)
