# 信号生命周期

## 状态（概念）

```text
discovered → parsed (ok|error) → stored → [pushed]
                ↘ skipped (duplicate / filter)
```

| 阶段 | 说明 |
|------|------|
| discovered | 抓取到 `raw_items`，可能有 `tweet_id` |
| parsed | `analyze_tweet_signal` 或队列 worker 完成 |
| stored | `upsert_card` 写入 SQLite |
| pushed | `mark_pushed` + Cards API 201/200 |

**无**独立 `status` 枚举表；由 `parsed`、`parse_error`、`pushed` 组合推断。**CODE_CONFIRMED**

## List 周期 vs 推送

| 路径 | 自动推送 |
|------|----------|
| `cycle_watcher` → `run_list_signal_pipeline` | **否**（`do_push=False`） |
| 异步解析完成 + `push_enabled` | **可能**（`_maybe_push_parsed_card`） |
| `POST /api/signals/push` | **是**（运维手动） |
| KOL 实时 pipeline | **可**（`kol_realtime_push_enabled`） |
| 博主回溯 | **否**（`do_push=False`） |
| 价值回归 `notifier` | **可**（`value_push_enabled`） |

## seen / fresh

- `seen_tweet_ids`：避免重复解析（配合 `pick_fresh_tweets`）
- DB 层仍 upsert：同一帖更新字段或合并 `source_modes`
- `reparse` API（若有）：强制重跑 analyze **需查 app.py**

## 过期

过期卡可在列表 API 层过滤（`hide_expired`）。过期后不一定删除 DB 行。**CODE_CONFIRMED** `is_expired_card`

## 终止与暂停

长任务持有 `RunControl`：

- `stop`：pipeline 检查 `control.is_stopped()`，返回 `aborted: true`
- `pause`：`_wait_if_paused` 阻塞直到 resume 或 stop

前端需在 Job 结束或 abort 后仍 `loadSignalCards()` 刷新部分结果。

## 与 Cards 侧生命周期

本仓库只负责 **创建/更新推送**；Cards 服务端的归档、展示排序 **不在** `signals/` 内。**UNKNOWN** Cards 服务契约需读对端文档。