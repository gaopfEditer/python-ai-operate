# coding=utf-8
import socket
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler

from console.bounded_http import BoundedThreadingHTTPServer


class _SlowHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: D401
        return

    def do_GET(self) -> None:
        time.sleep(0.35)
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestBoundedThreadingHTTPServer(unittest.TestCase):
    def test_rejects_when_at_capacity(self) -> None:
        server = BoundedThreadingHTTPServer(
            ("127.0.0.1", 0),
            _SlowHandler,
            max_request_threads=2,
        )
        host, port = server.server_address
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def _fetch() -> bytes:
                with socket.create_connection((host, port), timeout=2) as sock:
                    sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                    return sock.recv(4096)

            holders = [threading.Thread(target=_fetch) for _ in range(2)]
            for t in holders:
                t.start()
            time.sleep(0.08)
            overload = _fetch()
            self.assertIn(b"503", overload)
            self.assertIn(b"success", overload)
            for t in holders:
                t.join(timeout=3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class TestCrawlSessionLock(unittest.TestCase):
    def test_acquire_list_page_navigate_outside_session_lock(self) -> None:
        import signals.crawl as crawl

        lock_held = {"nav": False}

        class FakePage:
            def silent_navigate(self, url: str) -> None:
                lock_held["nav"] = crawl._SESSION_LOCK.acquire(blocking=False)
                if lock_held["nav"]:
                    crawl._SESSION_LOCK.release()

        fake = {
            "client": object(),
            "page": FakePage(),
            "target_id": "t1",
            "created_new": False,
        }
        crawl._SESSION = fake
        try:
            with mock.patch.object(crawl, "_session_alive", return_value=True):
                crawl._acquire_list_page("https://x.com/i/lists/1")
        finally:
            crawl._SESSION = None

        self.assertTrue(lock_held["nav"], "navigate 期间 _SESSION_LOCK 应可被其它线程取得")


if __name__ == "__main__":
    unittest.main()