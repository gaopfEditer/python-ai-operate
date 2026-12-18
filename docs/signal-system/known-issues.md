# 已知问题与陷阱

## UI

### 价值 Tab 标题错标（已修复 2025-12-18）

- **现象**：`data-sig-mode="value"` 顶栏曾显示「币安回溯」，内容为价值回归
- **位置**：`console/static/index.html` `#panel-signals` 内 Tab 文案
- **修复**：文案已改为「价值回归」

## 推送

### List pipeline 默认不 batch push（已调整 2025-12-18）

- **现象**：周期/手动 List 跑完，Cards 无新卡（在 `push_enabled` 关闭时仍会出现）
- **原因**：此前 `run_list_signal_pipeline` 中 `do_push` 恒为 `False`
- **现状**：`do_push = bool(cfg.get("push_enabled", False))`；开启推送配置后 pipeline 末尾会 `push_cards_batch`
- 关闭 `push_enabled` 时仍可用 `POST /api/signals/push` 或异步 `_maybe_push_parsed_card`

### Cards HTTP 重试（已部分改进 2025-12-18）

- **`post_card`**：`cards_api.max_retries`（默认 2）对 5xx/429/超时等可重试；仍无持久化失败队列，batch 失败后需手动 `POST /api/signals/push`

## 概念混淆

| 名称 | 实际 |
|------|------|
| Console「推送看板」 | task-os，非 signals cards API |
| python-ai-operate | Cards `source` 应用名，仓库目录 TrendRadar |

## 数据

### source_modes 合并

重复 `tweet_id` 会合并来源数组；删某一来源需读 `card_db` 是否支持 — **UNKNOWN** 专用 API

### state.json 截断（已缓解 2025-12-18）

- `seen_tweet_ids` 裁剪为最近 **8000** 条；列表去重已用 **`is_stored_tweet`**（含 SQLite），已入库 tweet 不会因 seen 列表截断而重复爬取
- `pushed_tweet_ids` 仍裁剪为 8000 — **CODE_CONFIRMED** `store.py`

## CDP

端口占用、Cookie 过期会导致抓取空跑；查 `signals_fetch_routes.jsonl` 与 Job 日志。

## UNKNOWN（待核实）

- Cards 服务端 card id 与 `tweet_id` 映射是否双向
- 价值回归与交易卡同一 `tweet_id` 时 UI 是否去重展示

`reparse` / `validate` / `backtest` 路径见 [api-contracts.md](./api-contracts.md) 完整清单；信号 HTTP 路由见 `console/signals_api.py`（由 `console/app.py` 转发）。

核实后请更新本文件并改为 **CODE_CONFIRMED**。