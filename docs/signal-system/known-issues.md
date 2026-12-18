# 已知问题与陷阱

## UI

### 价值 Tab 标题错标

- **现象**：`data-sig-mode="value"` 顶栏显示「币安回溯」，内容为价值回归
- **位置**：`console/static/index.html` `#panel-signals` 内 Tab 文案
- **CODE_CONFIRMED**
- **修复**：改文案为「价值回归」等；需 bump `index.html` 若动静态资源引用

## 推送

### List pipeline 默认不 batch push

- **现象**：周期/手动 List 跑完，Cards 无新卡
- **原因**：`run_list_signal_pipeline` 中 `do_push=False` 固定
- **补救**：开 `push_enabled` 靠异步解析后 `_maybe_push_parsed_card`，或 `POST /api/signals/push`
- **CODE_CONFIRMED**

### Cards HTTP 无重试

- push 失败只记日志/结果计数，无队列重试 **CODE_CONFIRMED**

## 概念混淆

| 名称 | 实际 |
|------|------|
| Console「推送看板」 | task-os，非 signals cards API |
| python-ai-operate | Cards `source` 应用名，仓库目录 TrendRadar |

## 数据

### source_modes 合并

重复 `tweet_id` 会合并来源数组；删某一来源需读 `card_db` 是否支持 — **UNKNOWN** 专用 API

### state.json 截断

`seen_tweet_ids` / `pushed_tweet_ids` 超长会裁剪，极端情况可能重复处理 — **CODE_CONFIRMED** `store.py`

## CDP

端口占用、Cookie 过期会导致抓取空跑；查 `signals_fetch_routes.jsonl` 与 Job 日志。

## UNKNOWN（待核实）

- Cards 服务端 card id 与 `tweet_id` 映射是否双向
- 价值回归与交易卡同一 `tweet_id` 时 UI 是否去重展示

`reparse` / `validate` / `backtest` 路径见 [api-contracts.md](./api-contracts.md) 完整清单；参数以 `console/app.py` 各分支为准。

核实后请更新本文件并改为 **CODE_CONFIRMED**。