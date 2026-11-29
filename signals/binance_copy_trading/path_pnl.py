# coding=utf-8
"""带单回合：5m K 线路径止盈止损统计（镜像 1% 风险单位）。"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

FAPI = "https://fapi.binance.com/fapi/v1/klines"
_KL_CACHE: Dict[Tuple[str, int, int], List] = {}
_DEFAULT_RISK_PCT = 0.01
_TP_R_MULTS = (1.0, 2.0, 3.0)


def fetch_klines(symbol: str, start_ms: int, end_ms: int) -> List:
    sym = str(symbol or "").upper().strip()
    if not sym.endswith("USDT"):
        sym = f"{sym}USDT" if sym else "BTCUSDT"
    start_ms = max(0, int(start_ms))
    end_ms = max(start_ms + 60_000, int(end_ms))
    key = (sym, start_ms // 300_000, end_ms // 300_000)
    if key in _KL_CACHE:
        return _KL_CACHE[key]
    out: List = []
    cursor = start_ms
    while cursor < end_ms:
        q = urllib.parse.urlencode(
            {
                "symbol": sym,
                "interval": "5m",
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1500,
            }
        )
        url = f"{FAPI}?{q}"
        with urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "TrendRadar/1.0"}),
            timeout=25,
        ) as resp:
            chunk = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not chunk:
            break
        out.extend(chunk)
        last_open = int(chunk[-1][0])
        cursor = last_open + 300_000
        if len(chunk) < 1500:
            break
        time.sleep(0.05)
    _KL_CACHE[key] = out
    return out


def path_stats_for_trip(
    trip: Dict[str, Any],
    *,
    risk_pct: float = _DEFAULT_RISK_PCT,
    margin_u: float = 5.0,
    fee_u: float = 0.35,
) -> Dict[str, Any]:
    side = str(trip.get("side") or "long")
    entry = float(trip.get("entry_px") or 0)
    exit_px = float(trip.get("exit_px") or 0)
    entry_ms = int(trip.get("entry_ms") or 0)
    exit_ms = int(trip.get("exit_ms") or 0)
    sym = str(trip.get("symbol") or "BTCUSDT")
    if entry <= 0 or exit_px <= 0 or not entry_ms or not exit_ms:
        return {"ok": False, "reason": "bad_prices"}

    is_long = side == "long"
    risk = entry * risk_pct
    sl = entry - risk if is_long else entry + risk
    tps = [entry + risk * m if is_long else entry - risk * m for m in _TP_R_MULTS]

    def r_mul(px: float) -> float:
        mv = (px - entry) if is_long else (entry - px)
        return mv / risk if risk > 0 else 0.0

    try:
        kl = fetch_klines(sym, entry_ms - 120_000, exit_ms + 3600_000)
    except Exception as e:
        return {"ok": False, "reason": f"kline_fail:{e}"}

    sl_hit = False
    tp_hits: List[int] = []
    mae_r = 0.0
    mfe_r = 0.0
    path_exit = ""

    for bar in kl:
        ts = int(bar[0])
        if ts < entry_ms:
            continue
        if ts > exit_ms:
            break
        hi, lo = float(bar[2]), float(bar[3])
        bar_r_hi = r_mul(hi)
        bar_r_lo = r_mul(lo)
        mfe_r = max(mfe_r, bar_r_hi, bar_r_lo)
        mae_r = min(mae_r, bar_r_hi, bar_r_lo)

        if is_long and lo <= sl:
            sl_hit = True
            path_exit = f"sl@{sl:.6g}"
            break
        if not is_long and hi >= sl:
            sl_hit = True
            path_exit = f"sl@{sl:.6g}"
            break
        for i, tp in enumerate(tps, 1):
            if i in tp_hits:
                continue
            if (is_long and hi >= tp) or (not is_long and lo <= tp):
                tp_hits.append(i)
        if len(tp_hits) >= len(tps):
            path_exit = f"tp{tp_hits[-1]}@{tps[tp_hits[-1] - 1]:.6g}"
            break

    if not path_exit:
        path_exit = f"actual_exit@{exit_px:.6g}"
    actual_r = round(r_mul(exit_px), 4)
    net_u = round(actual_r * margin_u - fee_u, 2)

    return {
        "ok": True,
        "symbol": sym,
        "side": side,
        "risk_pct": risk_pct,
        "sl_price": round(sl, 8),
        "tp_prices": [round(x, 8) for x in tps],
        "sl_hit_before_close": sl_hit,
        "tp_hits": tp_hits,
        "mae_r": round(mae_r, 4),
        "mfe_r": round(mfe_r, 4),
        "path_exit": path_exit,
        "actual_r": actual_r,
        "actual_pnl_pct": trip.get("actual_pnl_pct"),
        "net_u_5margin": net_u,
        "fee_u": fee_u,
        "margin_u": margin_u,
    }


def attach_path_stats_to_trips(
    trips: List[Dict[str, Any]], *, progress=None
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i, trip in enumerate(trips, 1):
        if progress and i % 10 == 0:
            progress(f"路径统计 {i}/{len(trips)}…")
        stats = path_stats_for_trip(trip)
        merged = dict(trip)
        merged["path_stats"] = stats
        out.append(merged)
    return out


def apply_path_to_close_records(trips: List[Dict[str, Any]]) -> None:
    """兼容旧名：写入开平结算块（含平仓 path_summary）。"""
    from signals.binance_copy_trading.settlement import apply_settlement_to_records

    apply_settlement_to_records(trips)