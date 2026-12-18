# 数据模型

## 主键与去重

| 概念 | 规则 | 位置 |
|------|------|------|
| 推文 ID | `tweet_id` 字符串，X 为数字 id；币安帖可为合成 id | `card_db` upsert |
| 合并 | 同一 `tweet_id` 再次写入时 **合并** `source_modes` 数组（集合去重）**CODE_CONFIRMED** `card_db.py` ~179–188、`merge_sources` ~826 |
| List 作用域 | `list_id`：X List UUID 或 user scope（`user:handle`） | pipeline |

## 卡片核心字段（API 与 DB）

前端与 `GET /api/signals/cards` 项常见字段：

| 字段 | 说明 |
|------|------|
| `tweet_id` | 主键 |
| `author` | @handle 或显示名 |
| `text` / `content` | 原文 |
| `created_at` | ISO 时间 |
| `list_id` | 来源列表或 scope |
| `source_mode` | 主来源：`list`、`user`、`kol_realtime`、`value_return`、`binance_square` 等 |
| `source_modes` | 多来源合并 |
| `signal` | 交易解析：`direction`（long/short/neutral）、`coins[]`、`summary` |
| `direction` | 有时拍平在顶层（UI 筛选用） |
| `coins` | 币种列表 |
| `parsed` / `parse_error` | 解析状态 |
| `pushed` | 是否已推送 Cards API |
| `url` | 原文链接 |
| `extra` / `extra_json` | 价值分、币安元数据等 |

**改字段时**：同时检查 `card_db.db_row_to_card`、`upsert` 映射、`app.js` 渲染模板、`push._card_payload`。

## signal 结构（交易）

**CODE_CONFIRMED** 来自 `analyze.py` 与 pipeline 日志：

- `direction`: `long` | `short` | `neutral` | 空
- `coins`: 大写符号列表
- `summary`: 短摘要
- `categories` / 标签：影响 `resolve_channel`

## 价值回归扩展

存于 `extra` 或专用列（以 `value/store_policy` 为准）：

- 评分、`recommended`、`reason` 类字段
- `source_mode=value_return` 与交易卡可同 `tweet_id` 并存于 `source_modes` **INFERRED** 需改价值逻辑时再读 `value/store_policy.py`

## 过期与隐藏

`GET /api/signals/cards?hide_expired=1`（默认行为以 API 为准）：

- `db_list_cards` 调用 `is_expired_card` 过滤 **CODE_CONFIRMED** ~716–809
- 过期规则与 `signal` 方向、时间有关 — 改规则读 `signals/card_db.py` / `filters.py`

## state.json 结构（摘要）

```json
{
  "config": { "list_id", "cycle_enabled", "push_enabled", "debugger_url", ... },
  "windows": [ { "list_id", "window_from", "window_to", "fetched", "parsed", ... } ],
  "seen_tweet_ids": ["..."],
  "pushed_tweet_ids": ["..."]
}
```

`seen_*` / `pushed_*` 有长度上限，满则截断旧项。**CODE_CONFIRMED** `store.py`

## SQLite

- 路径：`output/signals/cards.db`
- 初始化：`signals/card_db.py` `init_db`
- Agent 本地调试可直接 SQL，但应以 `upsert_card` / API 保持一致