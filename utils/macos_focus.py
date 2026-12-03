# coding=utf-8
"""macOS 前台应用：探测/还原，避免 CDP 发布时 Chrome 反复置顶。"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional

_CHROME_NAMES = frozenset(
    {
        "Google Chrome",
        "Google Chrome for Testing",
        "Chromium",
    }
)


def _run_osascript(script: str) -> str:
    try:
        out = subprocess.run(
            ["osascript", "-e", script],
            check=True,
            capture_output=True,
            text=True,
            timeout=8,
        )
        return (out.stdout or "").strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def frontmost_unix_pid() -> Optional[int]:
    if sys.platform != "darwin":
        return None
    raw = _run_osascript(
        'tell application "System Events" to get unix id of first process whose frontmost is true'
    )
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def frontmost_process_name() -> str:
    if sys.platform != "darwin":
        return ""
    return _run_osascript(
        'tell application "System Events" to get name of first process whose frontmost is true'
    )


def activate_unix_pid(pid: int) -> None:
    if sys.platform != "darwin" or not pid:
        return
    _run_osascript(
        f'tell application "System Events" to set frontmost of first process whose unix id is {int(pid)} to true'
    )


def chrome_is_frontmost() -> bool:
    name = frontmost_process_name()
    return bool(name) and name in _CHROME_NAMES


def yield_focus_if_chrome_stolen(preferred_pid: int) -> None:
    """Chrome 抢到前台且 preferred 不是 Chrome 时，还焦点。"""
    if sys.platform != "darwin" or not preferred_pid:
        return
    try:
        if not chrome_is_frontmost():
            return
        cur = frontmost_unix_pid()
        if cur == preferred_pid:
            return
        activate_unix_pid(preferred_pid)
    except Exception:
        pass


class ForegroundGuardThread:
    """发布过程中：Chrome 再抢焦点就立刻还回用户应用（不最小化 Chrome）。"""

    def __init__(self, preferred_pid: int = 0, interval: float = 0.05):
        self.preferred_pid = int(preferred_pid or frontmost_unix_pid() or 0)
        self.interval = max(0.03, float(interval))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if sys.platform != "darwin":
            return
        if not self.preferred_pid:
            self.preferred_pid = int(frontmost_unix_pid() or 0)
        if self._thread and self._thread.is_alive():
            return

        def _loop() -> None:
            while not self._stop.is_set():
                try:
                    yield_focus_if_chrome_stolen(self.preferred_pid)
                except Exception:
                    pass
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=_loop, name="macos-fg-guard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        yield_focus_if_chrome_stolen(self.preferred_pid)


@contextmanager
def preserve_foreground(enabled: bool = True) -> Iterator[Optional[int]]:
    if not enabled or sys.platform != "darwin":
        yield None
        return
    prev = frontmost_unix_pid()
    guard = ForegroundGuardThread(preferred_pid=prev or 0)
    guard.start()
    try:
        yield prev
    finally:
        guard.stop()