# coding=utf-8
"""币安带单「最新操作记录」：Cookie + bapi（lead-portfolio/order-history）。"""
from __future__ import annotations

import logging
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
    notional = avg * qty
    ts = row.get("orderUpdateTime") or row.get("orderTime")
    body = (
        f"以均价为{avg}USDT {verb}{sym}永续合约 ，"
        f"成交数量为 {qty:g}{base}，总价值为 {notional:.8g}USDT 。"
    )
    out: Dict[str, Any] = {
        "time_label": ms_to_time_label(ts),
        "action_type": action,
        "body": body,
        "fetch_source": FETCH_COOKIE_API,
        "bapi_order_time": ts,
        "bapi_symbol": sym,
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
    page = 1
    index_value = None
    page_size = min(50, max(20, min(50, int(max_items))))
    max_pages = max(8, min(80, (int(max_items) + page_size - 1) // page_size + 2))
    since_ms = 0
    if since is not None:
        dt = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        since_ms = int(dt.timestamp() * 1000)
    while len(merged) < max_items and page <= max_pages:
        try:
            chunk, index_value, total = fetch_order_history_page(
                pid,
                page_number=page,
                page_size=page_size,
                index_value=index_value if page > 1 else None,
                referer=ref,
            )
        except Exception as e:
            if merged:
                _log(progress, f"  bapi 分页中断（已 {len(merged)} 条）: {e}")
                break
            raise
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
        if len(chunk) < page_size:
            break
        page += 1
    _log(progress, f"  bapi 订单历史 {len(merged)} 条（portfolioId={pid}）")
    return merged[:max_items]


def ensure_binance_session(*, debugger_url: str = "", progress: ProgressCb = None) -> bool:
    from signals.cdp_session_loader import refresh_binance_session_from_cdp

    sess = refresh_binance_session_from_cdp(debugger_url=debugger_url, progress=progress)
    return bool(sess and session_ready(sess))