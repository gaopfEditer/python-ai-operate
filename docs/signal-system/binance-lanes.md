# 币安 Square 与带单信道

与 X List **架构并列**，共用 `upsert_card` / `cards.db`，`source_mode` 区分。

## 币安 Square

| 项 | 说明 |
|----|------|
| 包路径 | `signals/binance_square/` |
| 运行 | `POST /api/signals/binance-square/run`（Job） |
| 解析 | `signal_parse_queue._process_binance_square` |
| 卡片 | `square_post_to_card` + `analyze_tweet_signal` |
| 前端 Tab | `data-sig-mode="binance"` |

抓取可能依赖 CDP（与 `debugger_url` 相关）。**改抓取先读 square 下 crawl/fetch 模块**。

## 带单 Copy Trading

| 项 | 说明 |
|----|------|
| 包路径 | `signals/binance_copy_trading/` |
| 运行 | `app.py` 中 copy 相关 `POST` |
| 前端 Tab | `data-sig-mode="copy"` / `copy_bf` |

卡片可能强调「推荐理由」而非逐币方向 — 字段在 `extra`。**改 UI 前先 `GET /api/signals/cards?source_mode=...` 看样例**。

## 推送规则

`_maybe_push_parsed_card` 对币安：`is_binance` 时 `allow = True`（不依赖 `push_enabled`）**CODE_CONFIRMED** `signal_parse_queue.py` ~152–153

## 与「币安回溯」文案

价值回归 Tab 误标「币安回溯」**不是**本信道；币安 Square 用 `binance` mode。

## Agent 注意

- 勿把 Square HTML 选择器改到 X `crawl.py`
- 新币安子产品 → 新 `source_mode` + 独立 pipeline 文件 + API 路由 + 文档本节