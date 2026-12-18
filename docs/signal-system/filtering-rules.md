# 过滤与排序规则

## 抓取后过滤（pipeline）

| 规则 | 位置 |
|------|------|
| 新鲜度 `pick_fresh_tweets` | `signals/filters.py` / pipeline |
| 无文本 / 过短跳过 | pipeline 内循环 |
| 非信号类跳过（NT 等） | `skip_nt` 等标志；user 回溯常 `skip_nt=False` **CODE_CONFIRMED** |
| 币安相关预处理 | `signals/filters.py` |

改「什么进 LLM」优先改 `pipeline.py` 主循环，其次 `filters.py`。

## 解析结果过滤

- `direction` 空或 `neutral` 仍可能入库（用于浏览）；推送时可能按 channel 规则跳过 **INFERRED** 查 `push.py`
- `trade_cards` vs `cards`：KOL 路径 `skip_nt` 时推送子集 **CODE_CONFIRMED** `pipeline.py` ~1002

## DB 列表过滤（`db_list_cards`）

| 参数 | 行为 |
|------|------|
| `source_mode` | 匹配 `source_mode` 或 `source_modes` 含该值 |
| `merge_sources` | 展示层合并逻辑（相关函数在 `card_db.py`） |
| `hide_expired` | 排除 `is_expired_card` |
| `author` / `direction` / `list_id` | SQL WHERE |

排序：默认多按 `created_at` DESC — **改排序只改 `card_db.db_list_cards`**。

## 价值回归过滤

独立模块：

- `prefilter.py`：规则/关键词
- `deduplicator.py`：语义或指纹去重
- `threshold.py`：分数阈值决定是否推荐/展示

**勿**在 `analyze.py` 里混价值逻辑。

## 去重键总结

| 层 | 键 |
|----|-----|
| SQLite | `tweet_id` |
| 语义去重（价值） | 见 `value/deduplicator.py` |
| push 去重 | `pushed_tweet_ids` + DB `pushed` 字段 |

## Agent 修改检查清单

1. 新 `source_mode` → `db_list_cards` 过滤 + 前端 `sigSourceLabel` + `merge source_modes`
2. 新跳过规则 → 是否影响 `windows.parsed` 统计
3. 推送子集 → `push_cards_batch` 入参列表