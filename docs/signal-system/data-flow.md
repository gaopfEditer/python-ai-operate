# 数据流

## A. X List 交易信号（`source_mode=list` 默认）

**触发**

| 来源 | 入口 | 后端 |
|------|------|------|
| 周期 | `cycle_watcher` | `run_list_signal_pipeline` |
| 手动 | `POST /api/signals/run` body `{}` | 同上 |
| 前端 | 「抓取」按钮 → `runSignalsCrawl()` | 同上 |

**CODE_CONFIRMED**：`run_list_signal_pipeline` 入口处 `do_push = False` 且不再改为 `True`。

**步骤**

1. `get_config()` / `resolve_list_id`
2. `crawl_list_tweets` → `raw_items`
3. 解析：`pick_fresh_tweets`、异步 `enqueue_list_card_parses` 或同步 `analyze_tweet_signal`
4. `pipeline` 内 `signal` 含 `direction`、`coins` 等 → `upsert_card`
5. **不**在 pipeline 末尾 batch push（`do_push` 恒 false）
6. 增量推送：若 `push_enabled` 且走异步解析完成 → `signal_parse_queue._maybe_push_parsed_card` → `push_card_if_needed` **CODE_CONFIRMED**
7. 手动：`POST /api/signals/push` 将 DB 中未推送卡批量送出

**读路径**

`GET /api/signals/cards` → `db_list_cards` → 前端 `renderSignalCards`

## B. 博主回溯 / KOL 实时

**博主** `POST /api/signals/run`：`handle`、`backfill_range`/`weeks`、`mode: user` → `run_user_signal_pipeline`  
- 回溯：`do_push = False` **CODE_CONFIRMED**  
- KOL 实时（`kol_realtime: true`）：`do_push` 由 `kol_realtime_push_enabled` 决定，可在 pipeline 末尾 `push_cards_batch` **CODE_CONFIRMED**

**读路径**：`source_mode=user` 或 kol 标记在 `source_modes` 中；合并键见 [data-model.md](./data-model.md)

## C. 价值回归（`source_mode=value_return`）

**触发**：`POST /api/signals/value/run` → Job → `run_value_return_pipeline`

**步骤（简化）**

1. `value/fetcher` 拉 List
2. `prefilter` → `deduplicator`（与交易解析独立）
3. `evaluator`（LLM，`value_eval_model` 等）
4. `threshold` / `store_policy` 写卡
5. 可选 `notifier`（`value_push_enabled`）

**读路径**：`GET /api/signals/cards?source_mode=value_return`

**注意**：前端 Tab `data-sig-mode="value"` 顶栏文案误显示为「币安回溯」——见 [known-issues.md](./known-issues.md)

## D. 币安 Square

**触发**：`POST /api/signals/binance-square/run`（及周期 Job，若配置开启）

**步骤**：CDP/API 抓帖 → `_process_binance_square` → `analyze_tweet_signal` + `square_post_to_card` → `upsert_card`

**读路径**：`source_mode=binance_square`（或 filter 参数见 API）

## E. 带单 copy trading

独立 pipeline，卡片带 `binance_copy_trading` / `recommendation` 类字段（见 `binance_copy_trading/pipeline.py`）

## F. 推送（Cards API）

```text
push_cards_batch / push_card_if_needed
  → resolve_channel(author, categories, extra)
  → POST {CARDS_API_URL}
  → mark_pushed(tweet_id)
```

无 HTTP 失败重试队列。**CODE_CONFIRMED** `signals/push.py`

## G. 前端轮询

典型：`runJobAndLog` / 信号专用 Job 完成后 `loadSignalCards()` 刷新列表；周期状态 `GET /api/signals/status`