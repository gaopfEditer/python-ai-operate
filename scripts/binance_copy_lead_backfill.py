#!/usr/bin/env python3
# coding=utf-8
"""
单带单员深度回补：多轮 bapi 分页（错开限流）+ 可选 CDP 补滚，入库 cards.db。

用法（在 python-ai-operate 根目录）:
  python3 scripts/binance_copy_lead_backfill.py 5230099962881911809
  python3 scripts/binance_copy_lead_backfill.py 5230099962881911809 --range last_180d --passes 5
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_DB = ROOT / "output" / "signals" / "cards.db"


def _db_stats(lead_id: str, db_path: Path) -> Tuple[int, str, str]:
    if not db_path.is_file():
        return 0, "", ""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            """
            SELECT COUNT(*), MIN(created_at), MAX(created_at)
            FROM signal_cards
            WHERE list_id LIKE ? OR user_handle LIKE ?
            """,
            (f"%{lead_id}%", f"%{lead_id}%"),
        ).fetchone()
        if not row:
            return 0, "", ""
        return int(row[0] or 0), str(row[1] or ""), str(row[2] or "")
    finally:
        conn.close()


def _record_span(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    ms: List[int] = []
    for row in records:
        t = row.get("bapi_order_time") or row.get("published_iso")
        if not t:
            continue
        try:
            v = int(t)
            if v < 10_000_000_000:
                v *= 1000
            ms.append(v)
        except (TypeError, ValueError):
            s = str(t)[:19]
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                ms.append(int(dt.timestamp() * 1000))
            except ValueError:
                pass
    if not ms:
        return {"count": len(records), "oldest": "", "newest": "", "span_days": 0}
    oldest = datetime.fromtimestamp(min(ms) / 1000, tz=timezone.utc).astimezone()
    newest = datetime.fromtimestamp(max(ms) / 1000, tz=timezone.utc).astimezone()
    span = (max(ms) - min(ms)) / 86400000
    return {
        "count": len(records),
        "oldest": oldest.isoformat(timespec="seconds"),
        "newest": newest.isoformat(timespec="seconds"),
        "span_days": round(span, 2),
    }


def run_pass(
    lead_id: str,
    *,
    backfill_range: str,
    max_records: int,
    scroll_rounds: int,
    use_cdp: bool,
    persist: bool,
) -> Dict[str, Any]:
    from signals.binance_copy_trading.crawl import run_copy_trading_fetch

    if use_cdp:
        os.environ["BINANCE_COPY_USE_CDP"] = "1"
    else:
        os.environ.pop("BINANCE_COPY_USE_CDP", None)

    def _log(msg: str) -> None:
        print(msg, flush=True)

    return run_copy_trading_fetch(
        lead_ids=[lead_id],
        backfill_range=backfill_range,
        max_records_per_lead=max_records,
        scroll_rounds=scroll_rounds,
        persist_cards=persist,
        push_cards=False,
        realtime_incremental=False,
        progress=_log,
    )


def _enabled_lead_ids(config_path: Path, skip: set) -> List[str]:
    import yaml

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    out: List[str] = []
    for lead in raw.get("leads") or []:
        if not isinstance(lead, dict) or lead.get("enabled") is False:
            continue
        lid = str(lead.get("id") or "").strip()
        if lid and lid not in skip:
            out.append(lid)
    return out


def backfill_one_lead(lead_id: str, args: argparse.Namespace) -> int:
    lead_id = str(lead_id).strip()
    if not lead_id:
        return 1

    before = _db_stats(lead_id, args.db)
    print(
        f"\n=== {lead_id} · 库内 before: {before[0]} 条 · "
        f"{before[1] or '—'} → {before[2] or '—'} ===",
        flush=True,
    )

    passes: List[Dict[str, Any]] = []
    n_passes = max(1, int(args.passes))
    for i in range(1, n_passes + 1):
        print(f"\n===== bapi 轮次 {i}/{n_passes} =====", flush=True)
        try:
            result = run_pass(
                lead_id,
                backfill_range=args.range,
                max_records=args.max_records,
                scroll_rounds=min(12, args.cdp_rounds),
                use_cdp=False,
                persist=not args.no_persist,
            )
        except Exception as e:
            result = {"success": False, "error": str(e), "records": []}
        recs = result.get("records") if isinstance(result.get("records"), list) else []
        passes.append(
            {
                "kind": "bapi",
                "pass": i,
                **{k: result.get(k) for k in ("success", "total", "new_count", "message")},
                "span": _record_span(recs),
            }
        )
        if i < n_passes and args.pass_delay > 0:
            print(f"等待 {args.pass_delay}s 后继续…", flush=True)
            time.sleep(args.pass_delay)

    if args.cdp_after:
        print("\n===== CDP 补滚 =====", flush=True)
        try:
            cdp_result = run_pass(
                lead_id,
                backfill_range=args.range,
                max_records=args.max_records,
                scroll_rounds=args.cdp_rounds,
                use_cdp=True,
                persist=not args.no_persist,
            )
        except Exception as e:
            cdp_result = {"success": False, "error": str(e), "records": []}
        recs = cdp_result.get("records") if isinstance(cdp_result.get("records"), list) else []
        passes.append(
            {
                "kind": "cdp",
                **{k: cdp_result.get(k) for k in ("success", "total", "new_count", "message")},
                "span": _record_span(recs),
            }
        )

    after = _db_stats(lead_id, args.db)
    report = {
        "lead_id": lead_id,
        "backfill_range": args.range,
        "finished_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "db_before": {"count": before[0], "min": before[1], "max": before[2]},
        "db_after": {"count": after[0], "min": after[1], "max": after[2]},
        "passes": passes,
    }
    out = args.report
    if out is None:
        out_dir = ROOT / "output" / "backfill_reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = out_dir / f"copy_lead_{lead_id}_{stamp}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"\n库内 after: {after[0]} 条（+{after[0] - before[0]}）· "
        f"{after[1] or '—'} → {after[2] or '—'}",
        flush=True,
    )
    print(f"报告: {out}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="币安带单员深度回补（多轮）")
    ap.add_argument("lead_id", nargs="?", default="", help="portfolioId；省略时用 --all-enabled")
    ap.add_argument(
        "--range",
        default="last_180d",
        help="backfill_range：last_7d | last_30d | last_90d | last_180d",
    )
    ap.add_argument("--passes", type=int, default=4, help="bapi 多轮次数（错开限流）")
    ap.add_argument("--pass-delay", type=int, default=90, help="轮次间隔秒数")
    ap.add_argument("--max-records", type=int, default=800, help="每轮每员上限")
    ap.add_argument("--cdp-rounds", type=int, default=28, help="CDP 补滚轮数")
    ap.add_argument(
        "--cdp-after",
        action="store_true",
        help="bapi 多轮结束后再跑一轮 CDP",
    )
    ap.add_argument("--no-persist", action="store_true", help="仅预览不入库")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="cards.db 路径")
    ap.add_argument(
        "--report",
        type=Path,
        default=None,
        help="JSON 报告输出路径（默认 output/backfill_reports/<lead>_<ts>.json）",
    )
    ap.add_argument(
        "--all-enabled",
        action="store_true",
        help="按 config/binance_copy_trading_signals.yaml 依次回补全部 enabled",
    )
    ap.add_argument(
        "--config",
        type=Path,
        default=ROOT / "config" / "binance_copy_trading_signals.yaml",
    )
    ap.add_argument(
        "--skip-leads",
        default="",
        help="逗号分隔 portfolioId，批量时跳过",
    )
    ap.add_argument("--lead-delay", type=int, default=120, help="带单员之间的间隔秒数")
    ap.add_argument(
        "--skip-path",
        action="store_true",
        help="跳过 5m 路径统计（快速入库；榜单用开平盈亏）",
    )
    ap.add_argument(
        "--bapi-only",
        action="store_true",
        help="仅 bapi，不在未拉满时触发 CDP 补滚",
    )
    args = ap.parse_args()
    if args.skip_path:
        os.environ["BINANCE_COPY_SKIP_PATH"] = "1"
    else:
        os.environ.pop("BINANCE_COPY_SKIP_PATH", None)
    if args.bapi_only:
        os.environ["BINANCE_COPY_API_ONLY"] = "1"
    else:
        os.environ.pop("BINANCE_COPY_API_ONLY", None)
    skip = {x.strip() for x in str(args.skip_leads or "").split(",") if x.strip()}

    leads: List[str] = []
    if args.all_enabled:
        leads = _enabled_lead_ids(args.config, skip)
        if not leads:
            print("无 enabled 带单员", file=sys.stderr)
            return 1
    else:
        lead_id = str(args.lead_id or "").strip()
        if not lead_id:
            print("请指定 lead_id 或 --all-enabled", file=sys.stderr)
            return 1
        leads = [lead_id]

    rc = 0
    for i, lid in enumerate(leads):
        if backfill_one_lead(lid, args) != 0:
            rc = 1
        if i < len(leads) - 1 and args.lead_delay > 0:
            print(f"\n--- 间隔 {args.lead_delay}s 后下一位（{i + 2}/{len(leads)}）---\n", flush=True)
            time.sleep(args.lead_delay)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())