# coding=utf-8
"""限制 ThreadingHTTPServer 并发请求线程，防止连接堆积拖垮进程。"""

from __future__ import annotations

import os
import socket
import socketserver
import threading
from http.server import ThreadingHTTPServer


def default_max_request_threads() -> int:
    raw = os.environ.get("CONSOLE_HTTP_MAX_THREADS", "").strip()
    if raw:
        try:
            return max(8, min(512, int(raw)))
        except ValueError:
            pass
    return 64


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """每连接一线程，但进程内同时处理的请求数有上限；超出时快速 503。"""

    daemon_threads = True
    max_request_threads = 64

    def __init__(self, *args, max_request_threads: int | None = None, **kwargs):
        self._threads_sem = threading.BoundedSemaphore(
            max_request_threads if max_request_threads is not None else self.max_request_threads
        )
        self._rejected_total = 0
        super().__init__(*args, **kwargs)

    def _reject_overload(self, request) -> None:
        self._rejected_total += 1
        body = '{"success":false,"error":"控制台并发已满，请稍后重试"}'.encode("utf-8")
        try:
            if hasattr(request, "sendall"):
                hdr = (
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n"
                    b"Cache-Control: no-store\r\n"
                    b"\r\n"
                )
                request.sendall(hdr + body)
        except OSError:
            pass
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.close_request(request)

    def process_request(self, request, client_address) -> None:
        if not self._threads_sem.acquire(blocking=False):
            self._reject_overload(request)
            return
        t = threading.Thread(
            target=self._bounded_process_request_thread,
            args=(request, client_address),
            name="process_request_thread",
            daemon=self.daemon_threads,
        )
        t.start()

    def _bounded_process_request_thread(self, request, client_address) -> None:
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            self._threads_sem.release()