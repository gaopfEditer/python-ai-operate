# coding=utf-8
"""进程启动时尽量抬高打开文件数上限（缓解 Console 多线程 + CDP 时 EMFILE）。"""

from __future__ import annotations


def raise_nofile_limit(*, minimum: int = 8192) -> None:
    try:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = min(hard, max(int(minimum), int(soft)))
        if target > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception:
        pass