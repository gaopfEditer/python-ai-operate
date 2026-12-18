# one-off: split corpus / publish / realtime from console/app.py
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "console"
APP = ROOT / "app.py"
lines = APP.read_text(encoding="utf-8").splitlines()

HEADER = '''# coding=utf-8
"""{title}（自 app.py 拆分）。"""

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

'''
FOOTER = "\n    return None\n"


def write_module(name: str, title: str, start: int, end: int) -> int:
    chunk = "\n".join(lines[start : end + 1])
    path = ROOT / f"{name}.py"
    path.write_text(HEADER.format(title=title) + chunk + FOOTER, encoding="utf-8")
    return len(path.read_text(encoding="utf-8").splitlines())


corpus_n = write_module("corpus_api", "语料库 corpus API", 1831, 2623)
publish_n = write_module("publish_console_api", "控制台发布 /api/publish API", 2660, 3061)
realtime_n = write_module("realtime_api", "实时发送 /api/realtime API", 3063, 3433)

sig_line = next(i for i, ln in enumerate(lines) if 'startswith("/api/signals/")' in ln)
before = lines[:1830]  # through /api/article
CREATE_START, CREATE_END = 2625, 2659
middle = lines[sig_line - 1 :]  # blank before signals + signals delegate + rest

delegates = [
    "",
    '    if path.startswith("/api/corpus/"):',
    "        from console.corpus_api import handle as handle_corpus_api",
    "",
    "        hit = handle_corpus_api(method, path, query, body or {}, headers)",
    "        if hit is not None:",
    "            return hit",
    "",
] + lines[CREATE_START : CREATE_END + 1] + [
    "",
    '    if path == "/api/publish" or path.startswith("/api/publish/"):',
    "        from console.publish_console_api import handle as handle_publish_console_api",
    "",
    "        hit = handle_publish_console_api(method, path, query, body or {}, headers)",
    "        if hit is not None:",
    "            return hit",
    "",
    '    if path.startswith("/api/realtime/") or path == "/api/cdp/goto":',
    "        from console.realtime_api import handle as handle_realtime_api",
    "",
    "        hit = handle_realtime_api(method, path, query, body or {}, headers)",
    "        if hit is not None:",
    "            return hit",
    "",
] + middle[1:]  # skip duplicate blank; middle[0] is blank before signals

new_app = "\n".join(before + delegates) + "\n"
APP.write_text(new_app, encoding="utf-8")
app_n = len(new_app.splitlines())
print(f"corpus={corpus_n} publish={publish_n} realtime={realtime_n} app={app_n}")
