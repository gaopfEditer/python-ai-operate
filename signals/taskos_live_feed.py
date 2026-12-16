# coding=utf-8
"""Operate 信号卡 → 本机 taskos live-feed（:3852）实时 WebSocket 扇出。"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

DEFAULT_BASE = "http://127.0.0.1:3852"
TIMEOUT_S = 4.0
COPY_AUTOTRADE_TIMEOUT_S = 45.0
_COLLECT_UI_BASE = ""
_COLLECT_DEBOUNCE_S = 45.0


def _feed_timeout_seconds(batch_len: int) -> float:
    raw = os.environ.get("TASKOS_LIVE_FEED_TIMEOUT", "").strip()
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            pass
    # 大批量映射 priority_card 时 4s 易超时，按条数放宽（封顶 120s）
    return min(120.0, max(TIMEOUT_S, TIMEOUT_S + int(batch_len or 0) * 0.2))
_collect_sync_lock = threading.Lock()
_collect_sync_scheduled = False


def _feed_base() -> str:
    raw = (
        os.environ.get("TASKOS_LIVE_FEED_URL", "").strip()
        or os.environ.get("AUTOSCRIPT_LIVE_FEED_URL", "").strip()
        or DEFAULT_BASE
    )
    return raw.rstrip("/") or DEFAULT_BASE


def _collect_ui_base() -> str:
    global _COLLECT_UI_BASE
    if not _COLLECT_UI_BASE:
        _COLLECT_UI_BASE = (
            os.environ.get("COLLECTOR_UI_BASE_URL", "").strip()
            or f"http://127.0.0.1:{os.environ.get('COLLECTOR_UI_PORT', '3851').strip() or '3851'}"
        ).rstrip("/")
    return _COLLECT_UI_BASE


def _copy_autotrade_direct_enabled() -> bool:
    raw = os.environ.get("COPY_AUTOTRADE_DIRECT", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _copy_cards_archive_direct_enabled() -> bool:
    raw = os.environ.get("COPY_CARDS_ARCHIVE_DIRECT", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _copy_cards_for_archive(batch: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    try:
        from signals.labels import is_trade_signal
    except ImportError:
        is_trade_signal = None  # type: ignore[assignment]
    out: List[Dict[str, Any]] = []
    for card in batch:
        if not isinstance(card, dict):
            continue
        sm = str(card.get("source_mode") or "").lower()
        modes = card.get("source_modes") if isinstance(card.get("source_modes"), list) else []
        if sm != "binance_copy_trading" and "binance_copy_trading" not in modes:
            continue
        sig = card.get("signal") if isinstance(card.get("signal"), dict) else {}
        if is_trade_signal and not is_trade_signal(sig):
            continue
        out.append(card)
    return out


def _post_copy_cards_archive_sync(batch: List[Dict[str, Any]]) -> Dict[str, Any]:
    """带单交易卡 → collect:ui /cards 归档（与气泡同源 operate 卡）。"""
    trade_cards = _copy_cards_for_archive(batch)
    if not trade_cards:
        return {"ok": True, "skipped": True, "reason": "no_copy_trade_cards"}
    url = f"{_collect_ui_base()}/api/internal/copy-cards-archive"
    body = json.dumps({"cards": trade_cards}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=COPY_AUTOTRADE_TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw) if raw.strip() else {"ok": True}
            except json.JSONDecodeError:
                return {"ok": True, "raw": raw[:200]}
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read().decode("utf-8", errors="replace")[:200]
        except OSError:
            pass
        return {"ok": False, "error": f"HTTP {e.code}", "body": snippet}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _card_needs_immediate_copy_autotrade(card: Dict[str, Any]) -> bool:
    if not card.get("autotrade"):
        return False
    sig = card.get("signal") if isinstance(card.get("signal"), dict) else {}
    st = sig.get("copy_settlement") if isinstance(sig.get("copy_settlement"), dict) else {}
    raw = str(sig.get("raw_action") or card.get("raw_text") or "")
    if st.get("role") == "close" or "【平仓】" in raw or ("平" in raw and "开" not in raw):
        return st.get("status") != "open"
    if st.get("status") == "settled":
        return False
    if "平" in raw and st.get("status") != "open":
        return False
    if st.get("status") == "open" or "开" in raw:
        return True
    return False


def _post_copy_autotrade_sync(batch: List[Dict[str, Any]]) -> Dict[str, Any]:
    """带单开仓 autotrade 优先：直打 collect:ui，不经过 live-feed 排队。"""
    trade_cards = [c for c in batch if _card_needs_immediate_copy_autotrade(c)]
    if not trade_cards:
        return {"ok": True, "skipped": True, "reason": "no_autotrade_open"}
    url = f"{_collect_ui_base()}/api/internal/copy-autotrade"
    body = json.dumps({"cards": trade_cards}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=COPY_AUTOTRADE_TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw) if raw.strip() else {"ok": True}
            except json.JSONDecodeError:
                return {"ok": True, "raw": raw[:200]}
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read().decode("utf-8", errors="replace")[:200]
        except OSError:
            pass
        return {"ok": False, "error": f"HTTP {e.code}", "body": snippet}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _schedule_collect_copy_sig_sync() -> None:
    """Operate 新带单卡后防抖刷新 collect:ui → binance-copy-sig（show/rank）。"""
    global _collect_sync_scheduled

    def _post() -> None:
        global _collect_sync_scheduled
        url = f"{_collect_ui_base()}/api/kolvip/sig/sync"
        body = json.dumps(
            {"sources": {"kolvip": False, "copy": True, "telegram": False}},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp.read()
        except Exception:
            pass
        with _collect_sync_lock:
            _collect_sync_scheduled = False

    with _collect_sync_lock:
        if _collect_sync_scheduled:
            return
        _collect_sync_scheduled = True
    threading.Timer(_COLLECT_DEBOUNCE_S, _post).start()


def _feed_token() -> str:
    return (
        os.environ.get("TASKOS_LIVE_FEED_TOKEN", "").strip()
        or os.environ.get("PRIORITY_QUEUE_SECRET", "").strip()
    )


def _post_sync(batch: List[Dict[str, Any]]) -> Dict[str, Any]:
    base = _feed_base()
    token = _feed_token()
    url = f"{base}/queue/priority/push"
    body = json.dumps({"cards": batch}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Relay-Secret"] = token
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        tout = _feed_timeout_seconds(len(batch))
        with urllib.request.urlopen(req, timeout=tout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw) if raw.strip() else {"ok": True}
            except json.JSONDecodeError:
                return {"ok": True, "raw": raw[:200]}
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read().decode("utf-8", errors="replace")[:200]
        except OSError:
            pass
        return {"ok": False, "error": f"HTTP {e.code}", "body": snippet}
    except Exception as e:
        err = str(e)
        if "timed out" in err.lower():
            return {"ok": False, "error": f"timed out after {_feed_timeout_seconds(len(batch)):.0f}s"}
        return {"ok": False, "error": err}


def _post_background(batch: List[Dict[str, Any]]) -> None:
    try:
        result = _post_sync(batch)
        if result.get("ok") is False:
            logger.warning(
                "taskos live-feed 推送失败（%d 张卡，入库不受影响）: %s",
                len(batch),
                result.get("error") or result,
            )
    except Exception:
        logger.warning(
            "taskos live-feed 推送异常（%d 张卡，入库不受影响）",
            len(batch),
            exc_info=True,
        )


def push_operate_cards(
    cards: List[Dict[str, Any]],
    *,
    background: bool = True,
) -> Dict[str, Any]:
    """POST /queue/priority/push，由 live-feed 映射 priority_card 并 WS 广播；cards 为空时 no-op。"""
    batch = [c for c in (cards or []) if isinstance(c, dict) and c]
    if not batch:
        return {"ok": True, "skipped": True, "reason": "empty"}

    autotrade_out: Dict[str, Any] = {"ok": True, "skipped": True}
    archive_out: Dict[str, Any] = {"ok": True, "skipped": True}
    if _copy_autotrade_direct_enabled():
        try:
            autotrade_out = _post_copy_autotrade_sync(batch)
            if autotrade_out.get("ok") is False:
                logger.warning(
                    "带单 autotrade 直连失败（%d 张开仓卡，将仍尝试 live-feed）: %s",
                    len(batch),
                    autotrade_out.get("error") or autotrade_out,
                )
        except Exception:
            logger.warning("带单 autotrade 直连异常", exc_info=True)
    if _copy_cards_archive_direct_enabled():
        try:
            archive_out = _post_copy_cards_archive_sync(batch)
            if archive_out.get("ok") is False:
                logger.warning(
                    "带单 /cards 归档直连失败（%d 张卡，入库与 live-feed 不受影响）: %s",
                    len(batch),
                    archive_out.get("error") or archive_out,
                )
        except Exception:
            logger.warning("带单 /cards 归档直连异常", exc_info=True)

    if background:
        threading.Thread(
            target=_post_background,
            args=(batch,),
            name="taskos-live-feed-push",
            daemon=True,
        ).start()
        _schedule_collect_copy_sig_sync()
        out: Dict[str, Any] = {"ok": True, "queued": len(batch)}
        if isinstance(autotrade_out, dict) and not autotrade_out.get("skipped"):
            out["autotrade"] = autotrade_out
        if isinstance(archive_out, dict) and not archive_out.get("skipped"):
            out["cardsArchive"] = archive_out
        return out
    out = _post_sync(batch)
    _schedule_collect_copy_sig_sync()
    if isinstance(autotrade_out, dict) and not autotrade_out.get("skipped"):
        out["autotrade"] = autotrade_out
    if isinstance(archive_out, dict) and not archive_out.get("skipped"):
        out["cardsArchive"] = archive_out
    return out