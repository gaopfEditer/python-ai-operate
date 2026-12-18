# 价值回归子系统

与 **交易向 List 解析** 并行，共用同一 `list_id` 配置与 `cards.db`，`source_mode=value_return`。

## 入口

- API：`POST /api/signals/value/run`（Job）
- 前端：`runValueReturnCrawl()`，`data-sig-mode="value"` 面板
- 配置：`value_*` 键在 `state.config`（`GET/POST /api/signals/value/config`）

## 流水线

**CODE_CONFIRMED** 模块在 `signals/value/`：

| 步骤 | 文件 |
|------|------|
| 编排 | `pipeline.py` → `run_value_return_pipeline` |
| 拉取 | `fetcher.py` |
| 预筛 | `prefilter.py` |
| 去重 | `deduplicator.py` |
| 评分 | `evaluator.py`（LLM） |
| 阈值 | `threshold.py` |
| 入库策略 | `store_policy.py` |
| 通知/推送 | `notifier.py` |

## 与交易卡的关系

- 同一推文可同时出现在交易解析与价值卡中；`source_modes` 可能含 `list` 与 `value_return`
- UI Tab 分开筛选 `source_mode=value_return`
- 价值分存在 `extra` 或专用字段 — 改展示读 `store_policy` + `app.js` 价值卡模板

## 配置项（常见）

以 `get_config()` 为准，文档中常见键：

- `value_eval_model` / LLM 相关 env（`ALERT_LLM_*` 族可能与预警共用 — **改前 grep**）
- `value_push_enabled`
- 阈值、每轮上限 — 见 `threshold.py`、`pipeline.py`

## 归档

若存在 `POST /api/signals/value/archive`：用于清理或迁移价值卡 — **实现以 app.py 为准**。

## 前端陷阱

`index.html` 中 `data-sig-mode="value"` 的顶栏标题文案误为「币安回溯」；面板内容是价值回归。**CODE_CONFIRMED** 见 [known-issues.md](./known-issues.md)

## 修改指南

1. 改评分提示词 → `evaluator.py`
2. 改「什么值得看」→ `threshold.py` + `store_policy.py`
3. 改列表展示 → `db_list_cards` 不过滤错 mode；前端 `loadSignalCards` 传 `source_mode=value_return`