# coding=utf-8
"""币安带单「最新操作记录」：Cookie + bapi（lead-portfolio/order-history）。"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional
from typing import Any, Callable, Dict, List, Optional, Tuple

from signals.binance_square.bapi import _bapi_envelope_ok, _bapi_error_message, _http_json
from signals.binance_square.session import get_active_binance_session_for_http, session_ready
from signals.binance_copy_trading.parse import enrich_record, lead_id_from_url
from signals.fetch_source import FETCH_COOKIE_API

logger = logging.getLogger(__name__)

ORDER_HISTORY_URL = (
    "https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade/"
    "lead-portfolio/order-history"
)
POSITION_HISTORY_URL = (
    "https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade/"
    "lead-portfolio/position-history"
)
_LOCALE = "zh-CN"
ProgressCb = Optional[Callable[[str], None]]


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        try:
            cb(msg)
            return
        except Exception:
            pass
    logger.debug(msg)


def _lead_portfolio_id(lead: Dict[str, Any]) -> str:
    lid = str(lead.get("id") or lead_id_from_url(str(lead.get("url") or ""))).strip()
    return lid


def _lead_referer(lead: Dict[str, Any]) -> str:
    pid = _lead_portfolio_id(lead)
    return (
        str(lead.get("url") or "").strip()
        or f"https://www.binance.com/{_LOCALE}/copy-trading/lead-details/{pid}"
    )


def _ms_to_dt(ms: Any) -> Optional[datetime]:
    try:
        n = int(ms)
    except (TypeError, ValueError):
        return None
    if n < 10_000_000_000:
        n *= 1000
    return datetime.fromtimestamp(n / 1000.0, tz=timezone.utc)


def ms_to_time_label(ms: Any) -> str:
    dt = _ms_to_dt(ms)
    if dt is None:
        return ""
    return dt.astimezone().strftime("%m-%d, %H:%M:%S")


def action_labels(side: str, position_side: str) -> Tuple[str, str]:
    """返回 (短标签 action_type, 正文动词短语)。"""
    s = str(side or "").upper()
    ps = str(position_side or "").upper()
    if s == "BUY" and ps == "LONG":
        return "开多", "买入开多"
    if s == "SELL" and ps == "SHORT":
        return "开空", "卖出开空"
    if s == "SELL" and ps == "LONG":
        return "平多", "卖出平多"
    if s == "BUY" and ps == "SHORT":
        return "平空", "买入平空"
    if s == "BUY":
        return "买入", "买入"
    return "卖出", "卖出"


def order_row_to_raw_record(row: Dict[str, Any]) -> Dict[str, Any]:
    sym = str(row.get("symbol") or "").strip()
    base = str(row.get("baseAsset") or sym.replace("USDT", "")).strip()
    side = str(row.get("side") or "")
    ps = str(row.get("positionSide") or "")
    action, verb = action_labels(side, ps)
    try:
        avg = float(row.get("avgPrice") or 0)
    except (TypeError, ValueError):
        avg = 0.0
    try:
        qty = float(row.get("executedQty") or 0)
    except (TypeError, ValueError):
        qty = 0.0
    notional = avg * qty if avg > 0 and qty > 0 else 0.0
    ts = row.get("orderUpdateTime") or row.get("orderTime")
    if avg > 0:
        body = (
            f"以均价为{avg}USDT {verb}{sym}永续合约 ，"
            f"成交数量为 {qty:g}{base}，总价值为 {notional:.8g}USDT 。"
        )
    else:
        body = f"{verb}{sym}永续合约 ，成交数量为 {qty:g}{base} 。"
        if notional > 0:
            body = (
                f"{verb}{sym}永续合约 ，"
                f"成交数量为 {qty:g}{base}，总价值为 {notional:.8g}USDT 。"
            )
    out: Dict[str, Any] = {
        "time_label": ms_to_time_label(ts),
        "action_type": action,
        "body": body,
        "fetch_source": FETCH_COOKIE_API,
        "bapi_order_time": ts,
        "bapi_symbol": sym,
        "bapi_avg_price": avg,
        "bapi_executed_qty": qty,
    }
    if row.get("totalPnl") not in (None, ""):
        out["bapi_total_pnl"] = row.get("totalPnl")
    return out


def fetch_order_history_page(
    portfolio_id: str,
    *,
    page_number: int = 1,
    page_size: int = 20,
    index_value: Any = None,
    referer: str = "",
) -> Tuple[List[Dict[str, Any]], Any, int]:
    pid = str(portfolio_id or "").strip()
    if not pid:
        return [], None, 0
    body: Dict[str, Any] = {
        "portfolioId": pid,
        "pageSize": max(1, min(int(page_size), 50)),
        "pageNumber": max(1, int(page_number)),
    }
    if index_value is not None:
        body["indexValue"] = index_value
    ref = referer or f"https://www.binance.com/{_LOCALE}/copy-trading/lead-details/{pid}"
    data = _http_json(ORDER_HISTORY_URL, method="POST", body=body, referer=ref)
    if not _bapi_envelope_ok(data):
        raise RuntimeError(_bapi_error_message(data))
    blob = data.get("data") if isinstance(data.get("data"), dict) else {}
    items = blob.get("list") if isinstance(blob.get("list"), list) else []
    nxt = blob.get("indexValue")
    total = int(blob.get("total") or 0)
    out = [x for x in items if isinstance(x, dict)]
    return out, nxt, total


def fetch_lead_records_bapi(
    lead: Dict[str, Any],
    *,
    max_items: int = 50,
    since: Optional[datetime] = None,
    progress: ProgressCb = None,
) -> List[Dict[str, Any]]:
    if not session_ready(get_active_binance_session_for_http()):
        raise RuntimeError("Binance 会话未就绪（需 CDP Cookie 或本地 session）")
    pid = _lead_portfolio_id(lead)
    ref = _lead_referer(lead)
    merged: List[Dict[str, Any]] = []
    step = 0
    index_value = None
    api_total = 0
    page_size = min(50, max(20, min(50, int(max_items))))
    want_pages = (int(max_items) + page_size - 1) // page_size + 2
    # 200 pages * 50 = 10000, enough for current API totals (~3000).
    max_pages = max(8, min(200, want_pages))
    since_ms = 0
    if since is not None:
        dt = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        since_ms = int(dt.timestamp() * 1000)

    def _is_rate_limited(exc: Exception) -> bool:
        msg = str(exc)
        low = msg.lower()
        return (
            "正忙" in msg
            or "busy" in low
            or "try again" in low
            or "too many" in low
            or "429" in msg
            or "connection refused" in low
            or "connection reset" in low
            or "timed out" in low
        )

    while len(merged) < max_items and step < max_pages:
        step += 1
        # 该接口用递增 pageNumber、不带 indexValue 才能翻到后续页。
        # 使用 indexValue 且固定 pageNumber=2 时，部分账号第二页会返回空列表，
        # 导致未达 API total 就提前结束。
        page_number = step
        chunk: List[Dict[str, Any]] = []
        last_err: Optional[Exception] = None
        prev_index = index_value
        for attempt in range(12):
            try:
                chunk, new_index, total = fetch_order_history_page(
                    pid,
                    page_number=page_number,
                    page_size=page_size,
                    index_value=None,
                    referer=ref,
                )
                if total > 0:
                    api_total = max(api_total, int(total))
                    cap = (api_total + page_size - 1) // page_size + 1
                    max_pages = max(max_pages, min(200, cap))
                if new_index is not None:
                    index_value = new_index
                last_err = None
                break
            except Exception as e:
                last_err = e
                if _is_rate_limited(e) and attempt < 11:
                    wait = 3.0 + attempt * 2.5
                    _log(
                        progress,
                        f"  bapi 限流，{wait:.0f}s 后重试游标页 {step}"
                        f"（{attempt + 1}/12，已 {len(merged)} 条"
                        f"{f' / 共约 {api_total}' if api_total else ''}）…",
                    )
                    time.sleep(wait)
                    continue
                if merged and _is_rate_limited(e):
                    _log(
                        progress,
                        f"  bapi 游标页 {step} 仍限流，暂停 20s 后再试（已 {len(merged)} 条）…",
                    )
                    time.sleep(20.0)
                    continue
                if merged:
                    _log(progress, f"  bapi 分页中断（已 {len(merged)} 条）: {e}")
                    chunk = []
                    break
                raise
        if last_err and not chunk:
            break
        if not chunk:
            if step > 1 and merged and step < max_pages:
                for empty_try in range(3):
                    time.sleep(5.0 + empty_try * 2.0)
                    for alt_pn in (page_number,):
                        try:
                            chunk, new_index, total = fetch_order_history_page(
                                pid,
                                page_number=alt_pn,
                                page_size=page_size,
                                index_value=None,
                                referer=ref,
                            )
                            if chunk:
                                if new_index is not None:
                                    index_value = new_index
                                _log(
                                    progress,
                                    f"  bapi 空页恢复 · pn={alt_pn} +{len(chunk)} 条",
                                )
                                break
                        except Exception:
                            continue
                    if chunk:
                        break
            if not chunk:
                break
        oldest_ms = 0
        for row in chunk:
            raw = order_row_to_raw_record(row)
            ts = raw.get("bapi_order_time")
            try:
                tms = int(ts)
                if tms < 10_000_000_000:
                    tms *= 1000
                oldest_ms = tms if not oldest_ms else min(oldest_ms, tms)
            except (TypeError, ValueError):
                pass
            merged.append(enrich_record(lead, raw))
            if len(merged) >= max_items:
                break
        if since_ms and oldest_ms and oldest_ms < since_ms:
            break
        if len(chunk) < page_size and step > 1 and index_value == prev_index:
            break
        time.sleep(3.0)
    extra = f" · API total≈{api_total}" if api_total else ""
    _log(progress, f"  bapi 订单历史 {len(merged)} 条（portfolioId={pid}{extra}）")
    return merged[:max_items]


def _position_rows_from_bapi_data(data: Any) -> List[Dict[str, Any]]:
    if not _bapi_envelope_ok(data):
        return []
    blob = data.get("data")
    if isinstance(blob, list):
        return [x for x in blob if isinstance(x, dict)]
    if isinstance(blob, dict):
        for key in ("list", "positions", "positionList"):
            lst = blob.get(key)
            if isinstance(lst, list):
                return [x for x in lst if isinstance(x, dict)]
    return []


def fetch_position_history_page(
    portfolio_id: str,
    *,
    page_number: int = 1,
    page_size: int = 50,
    referer: str = "",
) -> Tuple[List[Dict[str, Any]], int]:
    pid = str(portfolio_id or "").strip()
    if not pid:
        return [], 0
    ref = referer or f"https://www.binance.com/{_LOCALE}/copy-trading/lead-details/{pid}"
    body: Dict[str, Any] = {
        "portfolioId": pid,
        "pageNumber": max(1, int(page_number)),
        "pageSize": max(1, min(int(page_size), 50)),
    }
    data = _http_json(POSITION_HISTORY_URL, method="POST", body=body, referer=ref)
    if not _bapi_envelope_ok(data):
        raise RuntimeError(_bapi_error_message(data))
    blob = data.get("data") if isinstance(data.get("data"), dict) else {}
    items = blob.get("list") if isinstance(blob.get("list"), list) else []
    total = int(blob.get("total") or 0)
    out = [x for x in items if isinstance(x, dict)]
    return out, total


def fetch_lead_position_rows(
    portfolio_id: str,
    *,
    referer: str = "",
    max_pages: int = 40,
) -> List[Dict[str, Any]]:
    """lead-portfolio/position-history（含 Partially Closed 的 avgCost）。需 Cookie。"""
    pid = str(portfolio_id or "").strip()
    if not pid:
        return []
    merged: List[Dict[str, Any]] = []
    total = 0
    pages = max(1, min(int(max_pages), 80))
    for step in range(1, pages + 1):
        chunk, api_total = fetch_position_history_page(
            pid, page_number=step, page_size=50, referer=referer
        )
        if api_total:
            total = api_total
        if not chunk:
            break
        merged.extend(chunk)
        if len(chunk) < 50:
            break
        if total > 0 and len(merged) >= total:
            break
    return merged


def ensure_binance_session(*, debugger_url: str = "", progress: ProgressCb = None) -> bool:
    from signals.cdp_session_loader import refresh_binance_session_from_cdp

    sess = refresh_binance_session_from_cdp(debugger_url=debugger_url, progress=progress)
    return bool(sess and session_ready(sess))