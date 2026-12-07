# coding=utf-8
"""带单卡片：开平配对 · 结算状态与盈亏展示。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from signals.binance_copy_trading.round_trips import (
    _CLOSE,
    _OPEN,
    _symbol,
    normalize_pair_action,
    pair_round_trips,
)


def _settlement_from_trip(trip: Dict[str, Any], *, role: str) -> Dict[str, Any]:
    ps = trip.get("path_stats") if isinstance(trip.get("path_stats"), dict) else {}
    pnl = trip.get("actual_pnl_pct")
    try:
        pnl_f = float(pnl) if pnl is not None else None
    except (TypeError, ValueError):
        pnl_f = None
    block: Dict[str, Any] = {
        "symbol": str(trip.get("symbol") or "").strip(),
        "status": "settled",
        "role": role,
        "side": trip.get("side"),
        "entry_px": trip.get("entry_px"),
        "exit_px": trip.get("exit_px"),
        "pnl_pct": pnl_f,
        "open_time": trip.get("open_time_label"),
        "close_time": trip.get("close_time_label"),
        "open_content_id": trip.get("open_content_id"),
        "close_content_id": trip.get("close_content_id"),
    }
    if ps.get("ok"):
        block["actual_r"] = ps.get("actual_r")
        block["net_u_5"] = ps.get("net_u_5margin")
        block["path_exit"] = ps.get("path_exit")
    return block


def _write_signal_block(rec: Dict[str, Any], block: Dict[str, Any]) -> None:
    sig = dict(rec.get("signal") or {})
    sig["copy_settlement"] = block
    rec["signal"] = sig


def _mark_open_pending(rec: Dict[str, Any]) -> None:
    sym = _symbol(rec)
    sig = dict(rec.get("signal") or {})
    act = str(rec.get("action_type") or sig.get("raw_action") or "")
    side = str(sig.get("direction") or "")
    _write_signal_block(
        rec,
        {
            "symbol": sym,
            "status": "open",
            "role": "open" if act in _OPEN or ("开" in act and act not in _CLOSE) else "close",
            "side": side,
            "pnl_pct": None,
        },
    )



def _preserve_path_excursion(prev_sig: Dict[str, Any], new_path: Dict[str, Any]) -> Dict[str, Any]:
    """结算重写 copy_path 时保留已算好的 MFE/MAE excursion，避免被无 excursion 的 path_stats 覆盖。"""
    path = dict(new_path) if isinstance(new_path, dict) else {}
    cur = path.get("excursion") if isinstance(path.get("excursion"), dict) else None
    if cur and cur.get("ok") and cur.get("mfe_pct") is not None:
        return path
    prev_path = prev_sig.get("copy_path") if isinstance(prev_sig.get("copy_path"), dict) else {}
    prev_ex = prev_path.get("excursion") if isinstance(prev_path.get("excursion"), dict) else None
    if not (prev_ex and prev_ex.get("ok") and prev_ex.get("mfe_pct") is not None):
        alt = prev_sig.get("path_excursion") if isinstance(prev_sig.get("path_excursion"), dict) else None
        if alt and alt.get("ok") and alt.get("mfe_pct") is not None:
            prev_ex = alt
    if prev_ex and prev_ex.get("ok") and prev_ex.get("mfe_pct") is not None:
        path["excursion"] = dict(prev_ex)
    return path


def apply_settlement_to_records(
    trips: List[Dict[str, Any]],
    records: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """把回合盈亏写入开仓/平仓记录的 signal.copy_settlement；平仓保留 path_summary。"""
    settled_ids: set[str] = set()
    for trip in trips:
        ps = trip.get("path_stats") if isinstance(trip.get("path_stats"), dict) else {}
        for rec, role in (
            (trip.get("open_record"), "open"),
            (trip.get("close_record"), "close"),
        ):
            if not isinstance(rec, dict):
                continue
            prev_sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
            sig = dict(prev_sig or {})
            sig["copy_settlement"] = _settlement_from_trip(trip, role=role)
            if role == "close":
                sig["round_trip"] = {
                    "symbol": trip.get("symbol"),
                    "side": trip.get("side"),
                    "entry_px": trip.get("entry_px"),
                    "exit_px": trip.get("exit_px"),
                    "actual_pnl_pct": trip.get("actual_pnl_pct"),
                    "open_time": trip.get("open_time_label"),
                    "close_time": trip.get("close_time_label"),
                }
                path_block = dict(ps) if isinstance(ps, dict) else {}
                # path_stats 上若已挂 excursion（include_excursion），优先用
                trip_ex = trip.get("path_excursion") if isinstance(trip.get("path_excursion"), dict) else None
                if trip_ex and trip_ex.get("ok") and trip_ex.get("mfe_pct") is not None:
                    path_block["excursion"] = dict(trip_ex)
                elif isinstance(path_block.get("excursion"), dict) and path_block["excursion"].get("ok"):
                    pass
                sig["copy_path"] = _preserve_path_excursion(prev_sig, path_block)
                if isinstance(sig["copy_path"].get("excursion"), dict) and sig["copy_path"]["excursion"].get("ok"):
                    sig["path_excursion"] = dict(sig["copy_path"]["excursion"])
                if ps.get("ok"):
                    lines = [
                        f"实际 {ps.get('actual_r')}R · 路径 {ps.get('path_exit')}",
                        f"SL先触: {'是' if ps.get('sl_hit_before_close') else '否'} · "
                        f"TP触达: {ps.get('tp_hits') or '无'}",
                        f"MAE {ps.get('mae_r')}R / MFE {ps.get('mfe_r')}R · "
                        f"净 U(5U){ps.get('net_u_5margin')}",
                    ]
                    sig["path_summary"] = "\n".join(lines)
            rec["signal"] = sig
            cid = str(rec.get("content_id") or "")
            if cid:
                settled_ids.add(cid)
        for key in ("open_content_id", "close_content_id"):
            cid = str(trip.get(key) or "")
            if cid:
                settled_ids.add(cid)

    if not records:
        return
    for rec in records:
        if not isinstance(rec, dict):
            continue
        cid = str(rec.get("content_id") or "")
        if cid and cid in settled_ids:
            continue
        act = str(rec.get("action_type") or "")
        sig = rec.get("signal") if isinstance(rec.get("signal"), dict) else {}
        act = act or str(sig.get("raw_action") or "")
        if act in _OPEN or ("开" in act and act not in _CLOSE):
            _mark_open_pending(rec)


_HUMAN_RAW_ACTIONS = frozenset({"加仓", "减仓", "新开仓"})


def card_to_pair_record(card: Dict[str, Any]) -> Dict[str, Any]:
    sig = card.get("signal") if isinstance(card.get("signal"), dict) else {}
    raw = str(card.get("raw_text") or card.get("text") or "")
    action = str(sig.get("raw_action") or "").strip()
    if action in _HUMAN_RAW_ACTIONS and raw:
        head = raw.split(None, 1)[0] if raw.split() else ""
        if head and (head in _OPEN or head in _CLOSE or "开" in head or "平" in head):
            action = head
    if not action and raw:
        action = raw.split(None, 1)[0] if raw.split() else ""
    lead_id = ""
    h = str(card.get("user_handle") or "")
    if h.startswith("copy-"):
        lead_id = h[5:]
    else:
        lid = str(card.get("list_id") or "")
        if lid.startswith("binance:copy:"):
            lead_id = lid.split(":", 2)[-1]
    rec = {
        "content_id": str(card.get("tweet_id") or ""),
        "lead_id": lead_id,
        "kol_name": str(card.get("author") or ""),
        "action_type": action,
        "time_label": str(card.get("time_label") or card.get("display_time") or ""),
        "published_iso": card.get("created_at"),
        "signal": dict(sig),
    }
    rec["action_type"] = normalize_pair_action(rec)
    return rec


def _is_copy_card(c: Dict[str, Any]) -> bool:
    return c.get("source_mode") == "binance_copy_trading" or "binance_copy_trading" in (
        c.get("source_modes") or []
    )


def _attach_settlement_from_rec(
    card: Dict[str, Any], rec: Dict[str, Any]
) -> None:
    st = (rec.get("signal") or {}).get("copy_settlement")
    if not st:
        return
    sig = dict(card.get("signal") or {})
    sig["copy_settlement"] = st
    if (rec.get("signal") or {}).get("round_trip"):
        sig["round_trip"] = rec["signal"]["round_trip"]
    if (rec.get("signal") or {}).get("path_summary"):
        sig["path_summary"] = rec["signal"]["path_summary"]
    card["signal"] = sig


def enrich_copy_cards_with_settlement(
    items: List[Dict[str, Any]],
    *,
    pairing_pool: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """SQLite 读出的带单卡片补算开平配对（不落库、不拉 K 线）。"""
    if not items:
        return items
    shown = [c for c in items if isinstance(c, dict) and _is_copy_card(c)]
    if not shown:
        return items
    pool = pairing_pool if pairing_pool is not None else shown
    pool_copy = [c for c in pool if isinstance(c, dict) and _is_copy_card(c)]
    if len(pool_copy) < 2:
        for c in shown:
            rec = card_to_pair_record(c)
            _mark_open_pending(rec)
            _attach_settlement_from_rec(c, rec)
        return items
    records = [card_to_pair_record(c) for c in pool_copy]
    trips = pair_round_trips(records)
    apply_settlement_to_records(trips, records=records)
    by_cid = {str(r.get("content_id") or ""): r for r in records if r.get("content_id")}
    for c in shown:
        cid = str(c.get("tweet_id") or "")
        row = by_cid.get(cid)
        if row:
            _attach_settlement_from_rec(c, row)
        else:
            rec = card_to_pair_record(c)
            act = str(rec.get("action_type") or "")
            if act in _CLOSE or "平" in act:
                sym = _symbol(rec)
                _write_signal_block(
                    rec,
                    {
                        "symbol": sym,
                        "status": "unpaired",
                        "role": "close",
                        "pnl_pct": None,
                    },
                )
            else:
                _mark_open_pending(rec)
            _attach_settlement_from_rec(c, rec)
    return items


def _lead_id_from_card(card: Dict[str, Any]) -> str:
    h = str(card.get("user_handle") or "")
    if h.startswith("copy-"):
        return h[5:]
    lid = str(card.get("list_id") or "")
    if lid.startswith("binance:copy:"):
        return lid.split(":", 2)[-1]
    return ""


def trips_for_state_summary(cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    榜单/round_trip_summary 用回合：折叠开平后每张结算卡一条，避免加减仓栈配对虚增笔数。
    """
    copy_cards = [dict(c) for c in cards if isinstance(c, dict) and _is_copy_card(c)]
    if not copy_cards:
        return []
    enriched = enrich_copy_cards_with_settlement(copy_cards, pairing_pool=copy_cards)
    collapsed = collapse_copy_settled_round_cards(enriched, lookup_pool=copy_cards)
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for c in collapsed:
        st = (c.get("signal") or {}).get("copy_settlement") or {}
        if not isinstance(st, dict) or st.get("status") != "settled":
            continue
        if str(st.get("role") or "") == "open":
            continue
        lid = _lead_id_from_card(c)
        if not lid:
            continue
        tid = str(c.get("tweet_id") or "")
        key = tid or f"{st.get('open_content_id')}:{st.get('close_content_id')}"
        if key in seen:
            continue
        seen.add(key)
        sig = c.get("signal") if isinstance(c.get("signal"), dict) else {}
        legs = sig.get("copy_round_legs") if isinstance(sig.get("copy_round_legs"), dict) else {}
        path = sig.get("copy_path") if isinstance(sig.get("copy_path"), dict) else {}
        pnl = st.get("pnl_pct")
        if pnl is None:
            pnl = legs.get("pnl_pct")
        ps: Dict[str, Any] = {}
        if path.get("ok"):
            ps = {
                "ok": True,
                "actual_r": path.get("actual_r"),
                "net_u_5margin": path.get("net_u_5margin"),
            }
        elif st.get("actual_r") is not None:
            ps = {"ok": True, "actual_r": st.get("actual_r"), "net_u_5margin": st.get("net_u_5")}
        out.append(
            {
                "lead_id": lid,
                "kol_name": str(c.get("author") or ""),
                "symbol": str(st.get("symbol") or legs.get("symbol") or _symbol(card_to_pair_record(c))),
                "side": st.get("side"),
                "entry_px": st.get("entry_px") or legs.get("entry_px"),
                "exit_px": st.get("exit_px") or legs.get("exit_px"),
                "actual_pnl_pct": pnl,
                "open_time_label": str(st.get("open_time") or legs.get("open_time") or ""),
                "close_time_label": str(st.get("close_time") or legs.get("close_time") or ""),
                "path_stats": ps,
                "open_content_id": st.get("open_content_id"),
                "close_content_id": st.get("close_content_id") or tid,
            }
        )
    return out


def collapse_copy_settled_round_cards(
    items: List[Dict[str, Any]],
    *,
    lookup_pool: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """已结算回合只保留一张卡（平仓卡），摘要合并开/平价与时间。"""
    if not items:
        return items
    index: Dict[str, Dict[str, Any]] = {}
    for c in list(lookup_pool or []) + list(items):
        if isinstance(c, dict):
            tid = str(c.get("tweet_id") or "")
            if tid:
                index[tid] = c

    hide: set[str] = set()
    for c in items:
        if not _is_copy_card(c):
            continue
        st = (c.get("signal") or {}).get("copy_settlement") or {}
        if st.get("status") == "settled" and st.get("role") == "close":
            oid = str(st.get("open_content_id") or "")
            if oid:
                hide.add(oid)

    out: List[Dict[str, Any]] = []
    for c in items:
        if not isinstance(c, dict):
            continue
        if not _is_copy_card(c):
            out.append(c)
            continue
        tid = str(c.get("tweet_id") or "")
        if tid in hide:
            continue
        st = (c.get("signal") or {}).get("copy_settlement") or {}
        if st.get("status") == "settled" and st.get("role") == "open":
            continue
        if st.get("status") != "settled" or st.get("role") != "close":
            out.append(c)
            continue

        oid = str(st.get("open_content_id") or "")
        open_c = index.get(oid) if oid else None
        card = dict(c)
        sig = dict(card.get("signal") or {})
        legs: Dict[str, Any] = {
            "symbol": st.get("symbol") or _symbol(card_to_pair_record(card)),
            "open_time": st.get("open_time"),
            "close_time": st.get("close_time"),
            "open_content_id": oid,
            "close_content_id": tid,
            "entry_px": st.get("entry_px"),
            "exit_px": st.get("exit_px"),
            "pnl_pct": st.get("pnl_pct"),
            "actual_r": st.get("actual_r"),
            "net_u_5": st.get("net_u_5"),
        }
        if open_c:
            osig = open_c.get("signal") if isinstance(open_c.get("signal"), dict) else {}
            legs["open_notional_usdt"] = osig.get("notional_usdt")
            try:
                legs["open_entry_px"] = float(
                    osig.get("entry") or (osig.get("entries") or [0])[0] or 0
                ) or legs.get("entry_px")
            except (TypeError, ValueError):
                legs["open_entry_px"] = legs.get("entry_px")
        csig = card.get("signal") if isinstance(card.get("signal"), dict) else {}
        try:
            legs["close_exit_px"] = float(
                csig.get("entry") or (csig.get("entries") or [0])[0] or 0
            ) or legs.get("exit_px")
        except (TypeError, ValueError):
            legs["close_exit_px"] = legs.get("exit_px")
        legs["close_notional_usdt"] = csig.get("notional_usdt")
        sig["copy_round_legs"] = legs
        side = str(st.get("side") or "long")
        sym = str(legs.get("symbol") or "—")
        direction = "做多" if side == "long" else "做空" if side == "short" else ""
        head = f"{'📈' if side == 'long' else '📉' if side == 'short' else '📌'} {sym} {direction}"
        entry_o = legs.get("open_entry_px") or legs.get("entry_px") or ""
        entry_c = legs.get("close_exit_px") or legs.get("exit_px") or ""
        pnl = legs.get("pnl_pct")
        pnl_s = f"{pnl:+.2f}%" if isinstance(pnl, (int, float)) else ""
        sig["summary"] = "\n".join(
            x
            for x in (
                head,
                f"开仓 {legs.get('open_time') or '—'} · 入场 {entry_o} USDT",
                f"平仓 {legs.get('close_time') or '—'} · 平仓均价 {entry_c} USDT",
                f"回合盈亏 {pnl_s}" if pnl_s else "",
            )
            if x
        )
        st2 = dict(st)
        st2["role"] = "round"
        sig["copy_settlement"] = st2
        card["signal"] = sig
        card["text"] = sig["summary"]
        out.append(card)
    return out