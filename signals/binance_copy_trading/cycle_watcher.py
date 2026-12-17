# coding=utf-8
"""币安带单周期抓取。"""

from __future__ import annotations

import random
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from signals.binance_copy_trading.store import load_config, save_config

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD: Optional[threading.Thread] = None
_RUNNING_JOB = False
_STATUS: Dict[str, Any] = {
    "cycle_enabled": False,
    "alive": False,
    "last_run_at": None,
    "last_status": None,
    "last_message": "",
    "next_wait_seconds": None,
    "next_run_at": None,
    "active_job_id": "",
}


def _set_status(**kwargs: Any) -> None:
    with _LOCK:
        _STATUS.update(kwargs)


def next_cycle_wait_seconds(cfg: Optional[Dict[str, Any]] = None) -> int:
    cfg = cfg or load_config(lock_timeout_sec=0)
    lo = max(1, int(cfg.get("cycle_min_minutes") or 5))
    hi = max(lo, int(cfg.get("cycle_max_minutes") or 15))
    return random.randint(lo * 60, hi * 60)


def status() -> Dict[str, Any]:
    cfg = load_config()
    with _LOCK:
        snap = dict(_STATUS)
    snap.update(
        {
            "cycle_enabled": bool(cfg.get("cycle_enabled")),
            "last_crawl_at": cfg.get("last_crawl_at"),
            "cycle_cutoff_hours": int(cfg.get("cycle_cutoff_hours") or 24),
            "alive": bool(_THREAD and _THREAD.is_alive()),
            "running": _RUNNING_JOB,
        }
    )
    return snap


def _run_once() -> Dict[str, Any]:
    global _RUNNING_JOB
    from signals.binance_copy_trading.crawl import run_copy_trading_fetch
    from signals.control import RunControl, register, unregister

    cfg = load_config(lock_timeout_sec=0)
    with _LOCK:
        if _RUNNING_JOB:
            return {"success": False, "error": "已有一轮在跑"}
        _RUNNING_JOB = True

    cycle_h = max(1, min(int(cfg.get("cycle_cutoff_hours") or 24), 48))
    job_id = f"bct_cycle_{int(time.time())}"
    ctl = register(job_id, RunControl(job_id))
    _set_status(active_job_id=job_id)
    print(f"[copy-trade-cycle] 开始增量 · 时间窗≤{cycle_h}h", flush=True)
    try:
        result = run_copy_trading_fetch(
            debugger_url=str(cfg.get("debugger_url") or "").strip() or None,
            cutoff_hours=cycle_h,
            progress=lambda m: print(f"[copy-trade-cycle] {m}", flush=True),
            control=ctl,
            realtime_incremental=True,
        )
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        if result.get("success"):
            save_config({**load_config(lock_timeout_sec=0), "last_crawl_at": now})
        _set_status(
            last_run_at=now,
            last_status="ok" if result.get("success") else "error",
            last_message=str(result.get("message") or result.get("error") or ""),
        )
        return result
    except Exception as e:
        traceback.print_exc()
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        _set_status(last_run_at=now, last_status="error", last_message=str(e))
        return {"success": False, "error": str(e)}
    finally:
        unregister(job_id)
        with _LOCK:
            _RUNNING_JOB = False
            _STATUS["active_job_id"] = ""


def _loop() -> None:
    print("[copy-trade-cycle] 周期抓取已启动", flush=True)
    while not _STOP.is_set():
        cfg = load_config(lock_timeout_sec=0)
        if not cfg.get("cycle_enabled"):
            _set_status(cycle_enabled=False, alive=True, next_wait_seconds=None, active_job_id="")
            if _STOP.wait(5.0):
                break
            continue
        _run_once()
        if _STOP.is_set() or not load_config(lock_timeout_sec=0).get("cycle_enabled"):
            continue
        wait = next_cycle_wait_seconds()
        next_run = (datetime.now(timezone.utc).astimezone() + timedelta(seconds=wait)).isoformat(
            timespec="seconds"
        )
        _set_status(cycle_enabled=True, alive=True, next_wait_seconds=wait, next_run_at=next_run)
        end = time.time() + wait
        while time.time() < end and not _STOP.is_set():
            if not load_config(lock_timeout_sec=0).get("cycle_enabled"):
                break
            chunk = min(15.0, max(1.0, end - time.time()))
            if _STOP.wait(chunk):
                break
    _set_status(alive=False, active_job_id="")
    print("[copy-trade-cycle] 已停止", flush=True)


def start_cycle_watcher(*, force: bool = False) -> Dict[str, Any]:
    global _THREAD
    cfg = load_config(lock_timeout_sec=0)
    if not force and not cfg.get("cycle_enabled"):
        return status()
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return status()
        _STOP.clear()
        _THREAD = threading.Thread(target=_loop, name="copy-trade-cycle", daemon=True)
        _THREAD.start()
    return status()


def stop_cycle_watcher() -> None:
    _STOP.set()


def set_cycle(enabled: bool) -> Dict[str, Any]:
    cfg = load_config(lock_timeout_sec=0)
    cfg["cycle_enabled"] = bool(enabled)
    save_config(cfg)
    if enabled:
        start_cycle_watcher(force=True)
    else:
        stop_cycle_watcher()
    return status()