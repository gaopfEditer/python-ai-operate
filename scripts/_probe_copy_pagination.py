#!/usr/bin/env python3
import time
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from signals.binance_copy_trading.bapi import fetch_order_history_page, ensure_binance_session

def main():
    ensure_binance_session(debugger_url="127.0.0.1:9223")
    pid = "5230099962881911809"
    idx = None
    merged = 0
    page = 1
    while merged < 900 and page <= 30:
        time.sleep(3)
        pn = 1 if page == 1 else 2
        iv = None if page == 1 else idx
        chunk, idx_new, total = fetch_order_history_page(
            pid, page_number=pn, page_size=50, index_value=iv
        )
        n = len(chunk)
        print(f"page {page} pn={pn} n={n} idx={idx_new} merged={merged} total={total}")
        if not chunk:
            # fallback: last row cursor
            if idx is not None:
                for alt_pn in (2, 3, page + 1):
                    time.sleep(2)
                    try:
                        chunk, idx_new, _ = fetch_order_history_page(
                            pid, page_number=alt_pn, page_size=50, index_value=idx
                        )
                        if chunk:
                            print(f"  recovered pn={alt_pn} n={len(chunk)}")
                            break
                    except Exception as e:
                        print(f"  alt pn={alt_pn} err {e}")
            if not chunk:
                break
        else:
            idx = idx_new
        merged += len(chunk)
        page += 1
    print("done merged", merged)

if __name__ == "__main__":
    main()