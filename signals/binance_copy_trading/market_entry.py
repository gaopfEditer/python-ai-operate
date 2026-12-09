# coding=utf-8
"""跟单信号缺成交均价时，补上信号时刻的价格（成交数量反推 → 信号时刻 1m K 线开盘价）。"""
from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from signals.binance_copy_trading.parse import (
    _format_entry_px,
    _positive_float,
    format_copy_trade_blurb,
)
from signals.binance_copy_trading.store import record_publish_dt

logger = logging.getLogger(__name__)

BINANCE_FAPI_KLINES = "https://fapi.binance.com/fapi/v1/klines"
BYBIT_KLINE = "https://api.bybit.com/v5/market/kline"
_UA = {"User-Agent": "TrendRadar/1.0"}
_MINUTE_MS = 60_000
_QTY_RE = re.compile(r"成交数量为\s*([\d,]+(?:\.\d+)?)\s*[A-Z0-9]*", re.I)

KIND_DERIVED = "derived_notional_qty"
KIND_KLINE = "market_kline_1m"

# (symbol, minute_open_ms) -> open price
_PRICE_CACHE: Dict[Tuple[str, int], float] = {}

KlineFetch = Callable[[str, int, int], List[List[Any]]]


def _http_json(url: str, timeout: float = 10.0) -> Any:
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=_UA), timeout=timeout
    ) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _fetch_binance_1m(sym: str, start_ms: int, end_ms: int) -> List[List[Any]]:
    out: List[List[Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        q = urllib.parse.urlencode(
            {
                "symbol": sym,
                "interval": "1m",
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1500,
            }
        )
        chunk = _http_json(f"{BINANCE_FAPI_KLINES}?{q}")
        if not isinstance(chunk, list) or not chunk:
            break
        out.extend(chunk)
        cursor = int(chunk[-1][0]) + _MINUTE_MS
        if len(chunk) < 1500:
            break
    return out


def _fetch_bybit_1m(sym: str, start_ms: int, end_ms: int) -> List[List[Any]]:
    out: List[List[Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        q = urllib.parse.urlencode(
            {
                "category": "linear",
                "symbol": sym,
                "interval": "1",
                "start": cursor,
                "end": end_ms,
                "limit": 1000,
            }
        )
        data = _http_json(f"{BYBIT_KLINE}?{q}")
        if int(data.get("retCode") or 0) != 0:
            raise RuntimeError(f"Bybit klines {data.get('retMsg') or ''}")
        rows = ((data.get("result") or {}).get("list") or [])
        if not rows:
            break
        chunk = [[int(r[0]), r[1], r[2], r[3], r[4]] for r in reversed(rows)]
        out.extend(chunk)
        cursor = int(chunk[-1][0]) + _MINUTE_MS
        if len(rows) < 1000:
            break
    return out


def fetch_1m_klines(sym: str, start_ms: int, end_ms: int) -> List[List[Any]]:
    """1m K 线：Binance 合约优先，失败回退 Bybit linear（与 path_pnl 同源）。"""
    try:
        out = _fetch_binance_1m(sym, start_ms, end_ms)
        if out:
            return out
    except Exception as e:  # noqa: BLE001
        logger.info("binance 1m klines 失败 %s: %s", sym, e)
    return _fetch_bybit_1m(sym, start_ms, end_ms)


def _signal(rec: Dict[str, Any]) -> Dict[str, Any]:
    sig = rec.get("signal")
    return sig if isinstance(sig, dict) else {}


def record_missing_entry(rec: Dict[str, Any]) -> bool:
    sig = _signal(rec)
    if _positive_float(sig.get("entry")) is not None:
        return False
    for e in sig.get("entries") or []:
        if _positive_float(e) is not None:
            return False
    return True


def _record_symbol(rec: Dict[str, Any]) -> str:
    sig = _signal(rec)
    sym = str(sig.get("symbol_pair") or rec.get("bapi_symbol") or "").strip().upper()
    if not sym:
        coins = sig.get("coins") or []
        if coins:
            sym = str(coins[0]).strip().upper()
    if sym and not sym.endswith("USDT"):
        sym = f"{sym}USDT"
    return sym


def record_signal_ms(rec: Dict[str, Any]) -> Optional[int]:
    raw = rec.get("bapi_order_time")
    try:
        if raw is not None and str(raw).strip() != "":
            n = int(raw)
            return n * 1000 if n < 10_000_000_000 else n
    except (TypeError, ValueError):
        pass
    dt = record_publish_dt(rec)
    if dt is not None:
        return int(dt.timestamp() * 1000)
    return None


def derived_price_from_notional(rec: Dict[str, Any]) -> Optional[float]:
    """成交均价 = 总价值 / 成交数量（来自 bapi 字段或正文）。"""
    sig = _signal(rec)
    body = str(rec.get("body") or rec.get("raw_body") or "")
    qty = _positive_float(rec.get("bapi_executed_qty"))
    if qty is None:
        qty = _positive_float(sig.get("fill_executed_qty"))
    if qty is None:
        m = _QTY_RE.search(body)
        if m:
            qty = _positive_float(m.group(1).replace(",", ""))
    notional = _positive_float(sig.get("notional_usdt"))
    if qty is None or notional is None:
        return None
    return notional / qty


def _apply_price(rec: Dict[str, Any], px: float, kind: str) -> None:
    sig = dict(_signal(rec))
    text = _format_entry_px(px)
    sig["entry"] = text
    sig["entries"] = [text]
    sig["entry_px_kind"] = kind
    rec["signal"] = sig
    # 只重算展示文案；refresh_record_signal 会从正文重建 signal 而丢掉补的价格
    blurb = format_copy_trade_blurb(rec)
    rec["display_blurb"] = blurb
    rec["signal"]["summary"] = blurb


def _minute_open(ms: int) -> int:
    return ms - (ms % _MINUTE_MS)


def _load_symbol_minutes(
    sym: str,
    minutes: List[int],
    fetch: KlineFetch,
) -> None:
    need = [m for m in minutes if (sym, m) not in _PRICE_CACHE]
    if not need:
        return
    start = min(need) - _MINUTE_MS
    end = max(need) + 2 * _MINUTE_MS
    try:
        rows = fetch(sym, start, end)
    except Exception as e:  # noqa: BLE001
        logger.warning("信号时刻价格：%s K 线获取失败: %s", sym, e)
        return
    for row in rows or []:
        try:
            ot = int(row[0])
            px = float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if px > 0:
            _PRICE_CACHE[(sym, _minute_open(ot))] = px


def fill_missing_signal_prices(
    records: List[Dict[str, Any]],
    *,
    fetch: Optional[KlineFetch] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, int]:
    """
    对缺入场价的跟单记录（开仓、平仓都处理）补价格：
    1) 总价值 / 成交数量；2) 信号时刻所在 1m K 线的开盘价。
    已有成交均价的记录不动。返回统计。
    """
    fetch = fetch or fetch_1m_klines
    stats = {"missing": 0, "derived": 0, "kline": 0, "unresolved": 0}
    seen_ids: set = set()
    pending: List[Tuple[Dict[str, Any], str, int]] = []
    for rec in records or []:
        if not isinstance(rec, dict) or id(rec) in seen_ids:
            continue
        seen_ids.add(id(rec))
        if not record_missing_entry(rec):
            continue
        stats["missing"] += 1
        px = derived_price_from_notional(rec)
        if px is not None and px > 0:
            _apply_price(rec, px, KIND_DERIVED)
            stats["derived"] += 1
            continue
        sym = _record_symbol(rec)
        ms = record_signal_ms(rec)
        if not sym or ms is None:
            stats["unresolved"] += 1
            continue
        pending.append((rec, sym, ms))

    by_sym: Dict[str, List[int]] = {}
    for _rec, sym, ms in pending:
        by_sym.setdefault(sym, []).append(_minute_open(ms))
    for sym, minutes in by_sym.items():
        _load_symbol_minutes(sym, sorted(set(minutes)), fetch)

    for rec, sym, ms in pending:
        px = _PRICE_CACHE.get((sym, _minute_open(ms)))
        if px is None:
            stats["unresolved"] += 1
            continue
        _apply_price(rec, px, KIND_KLINE)
        stats["kline"] += 1

    if stats["missing"] and progress:
        try:
            progress(
                f"补信号时刻价格：缺价 {stats['missing']} 条 · 成交数量反推 {stats['derived']}"
                f" · 1m K线 {stats['kline']} · 仍缺 {stats['unresolved']}"
            )
        except Exception:
            pass
    return stats
