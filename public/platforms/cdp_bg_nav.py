# coding=utf-8
"""发布用后台 CDP：对指定 target 做 Page.navigate / Runtime，不 activate、不 switch_to。"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_NAV_LOCK = threading.RLock()
_POOL: Dict[str, "CdpBackgroundNavigator"] = {}


def _http_base(debugger_url: str) -> str:
    base = (debugger_url or "").strip() or "127.0.0.1:9222"
    if not base.startswith("http"):
        base = f"http://{base}"
    return base.rstrip("/")


class _WsCdpClient:
    def __init__(self, ws_url: str):
        from websockets.sync.client import connect

        self._ws = connect(ws_url, max_size=8 * 1024 * 1024, open_timeout=12)
        self._next_id = 0
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._pending: Dict[int, dict] = {}
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, name="cdp-bg-nav", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                raw = self._ws.recv()
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                msg = json.loads(raw)
                mid = msg.get("id")
                if mid is None:
                    continue
                with self._cv:
                    self._pending[int(mid)] = msg
                    self._cv.notify_all()
        except Exception:
            with self._cv:
                self._closed = True
                self._cv.notify_all()

    def call(
        self,
        method: str,
        params: Optional[dict] = None,
        *,
        session_id: Optional[str] = None,
        timeout: float = 45.0,
    ) -> dict:
        with self._lock:
            if self._closed:
                raise RuntimeError("CDP 已关闭")
            self._next_id += 1
            msg_id = self._next_id
            payload: Dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
            if session_id:
                payload["sessionId"] = session_id
            self._ws.send(json.dumps(payload))
            deadline = time.time() + timeout
            while msg_id not in self._pending:
                if self._closed:
                    raise RuntimeError(f"CDP 断开: {method}")
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(f"CDP 超时: {method}")
                self._cv.wait(timeout=remaining)
            resp = self._pending.pop(msg_id)
        if "error" in resp:
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp.get("result") or {}

    def close(self) -> None:
        self._closed = True
        try:
            self._ws.close()
        except Exception:
            pass


class CdpBackgroundNavigator:
    def __init__(self, debugger_url: str):
        self.debugger_url = debugger_url.strip()
        self._client: Optional[_WsCdpClient] = None
        self._sessions: Dict[str, str] = {}
        self._lock = threading.Lock()

    def _ensure_client(self) -> _WsCdpClient:
        if self._client is not None:
            return self._client
        from signals.http_proxy import urlopen as local_urlopen

        url = f"{_http_base(self.debugger_url)}/json/version"
        with local_urlopen(url, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        ws = str((data or {}).get("webSocketDebuggerUrl") or "")
        if not ws:
            raise RuntimeError("CDP 未返回 webSocketDebuggerUrl")
        self._client = _WsCdpClient(ws)
        return self._client

    def _attach(self, target_id: str) -> str:
        tid = str(target_id or "").strip()
        if not tid:
            raise ValueError("缺少 targetId")
        with self._lock:
            if tid in self._sessions:
                return self._sessions[tid]
            client = self._ensure_client()
            attached = client.call(
                "Target.attachToTarget",
                {"targetId": tid, "flatten": True},
            )
            sid = str(attached.get("sessionId") or "")
            if not sid:
                raise RuntimeError("attachToTarget 无 sessionId")
            self._sessions[tid] = sid
            try:
                client.call("Page.enable", {}, session_id=sid)
            except Exception:
                pass
            return sid

    def navigate(self, target_id: str, url: str) -> None:
        target = (url or "").strip()
        if not target:
            return
        sid = self._attach(target_id)
        client = self._ensure_client()
        client.call("Page.navigate", {"url": target}, session_id=sid)

    def reload(self, target_id: str) -> None:
        tid = str(target_id or "").strip()
        if not tid:
            return
        sid = self._attach(tid)
        client = self._ensure_client()
        client.call("Page.reload", {}, session_id=sid)

    def eval_js(self, target_id: str, script: str, *, timeout: float = 20.0) -> Any:
        src = (script or "").strip()
        if not src:
            return None
        expression = src if src.startswith("(") or "return " in src[:12] else f"(() => {{ {src} }})()"
        sid = self._attach(target_id)
        client = self._ensure_client()
        result = client.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": False,
            },
            session_id=sid,
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            return None
        remote = result.get("result") or {}
        return remote.get("value")

    def href(self, target_id: str) -> str:
        val = self.eval_js(target_id, "return String(location.href||'')")
        return str(val or "")

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None
            self._sessions.clear()


def get_background_navigator(driver) -> Optional[CdpBackgroundNavigator]:
    """按 driver 调试地址复用后台导航器；无 websockets 或连不上时返回 None。"""
    addr = str(getattr(driver, "_cdp_debugger_url", None) or "").strip()
    if not addr:
        return None
    cached = getattr(driver, "_cdp_bg_nav", None)
    if isinstance(cached, CdpBackgroundNavigator):
        return cached
    with _NAV_LOCK:
        nav = _POOL.get(addr)
        if nav is None:
            try:
                nav = CdpBackgroundNavigator(addr)
                _POOL[addr] = nav
            except Exception as exc:
                logger.debug("后台 CDP 导航不可用: %s", exc)
                return None
        try:
            driver._cdp_bg_nav = nav  # type: ignore[attr-defined]
        except Exception:
            pass
        return nav


def invalidate_background_navigator(debugger_url: str) -> None:
    addr = (debugger_url or "").strip()
    if not addr:
        return
    with _NAV_LOCK:
        old = _POOL.pop(addr, None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass