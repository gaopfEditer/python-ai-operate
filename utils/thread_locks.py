# coding=utf-8
"""带超时的锁辅助，避免 HTTP 处理线程在 RLock 上无限阻塞。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator, Optional, Union

LockLike = Union[threading.Lock, threading.RLock]


class LockTimeoutError(TimeoutError):
    """无法在限定时间内取得锁。"""


@contextmanager
def lock_timeout(
    lock: LockLike,
    timeout: float,
    *,
    name: str = "lock",
) -> Iterator[None]:
    acquired = lock.acquire(timeout=timeout)
    if not acquired:
        raise LockTimeoutError(f"{name} 繁忙（等待超过 {timeout:g}s）")
    try:
        yield
    finally:
        lock.release()