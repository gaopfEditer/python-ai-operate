# coding=utf-8
from __future__ import annotations

import os
import time
from pathlib import Path


def write_text_atomic(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """原子写文本；EMFILE 时短暂重试。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    last_err: OSError | None = None
    for attempt in range(8):
        try:
            tmp.write_text(text, encoding=encoding)
            tmp.replace(path)
            return
        except OSError as exc:
            last_err = exc
            if exc.errno == 24 and attempt < 7:
                time.sleep(0.05 * (attempt + 1))
                continue
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise
    if last_err:
        raise last_err