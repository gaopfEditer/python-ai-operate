# 模块地图（按路径）

Agent 改代码前先查表，避免改错文件。

## 控制台

| 路径 | 说明 |
|------|------|
| `console/app.py` | 所有 `/api/signals/*` 路由 |
| `console/static/index.html` | `#panel-signals`、Job 日志容器 `sig-run-log` |
| `console/static/app.js` | `sig*` 前缀函数、信号 Job 轮询 |
| `console/static/app.css` | `.sig-*` 样式 |

## 列表流水线（交易向）

| 路径 | 说明 |
|------|------|
| `signals/pipeline.py` | `run_list_signal_pipeline`、`run_user_signal_pipeline` |
| `signals/crawl.py` | X List / Profile 抓取 |
| `signals/analyze.py` | 推文 → 信号结构（含 LLM） |
| `signals/signal_parse_queue.py` | 后台解析队列；`_maybe_push_parsed_card` |
| `signals/filters.py` | 去重、币干预处理、跳过规则 |
| `signals/store.py` | `state.json`、`upsert_card`、窗口统计 |
| `signals/card_db.py` | SQLite CRUD、`db_list_cards`、合并 `source_modes` |
| `signals/push.py` | Cards API 批量/单卡 |
| `signals/control.py` | Job pause/resume/stop |
| `signals/cycle_watcher.py` | 周期 List 抓取 |
| `signals/accounts.py` | 多 X 账号 cookie |
| `signals/x_api_urls.py` | GraphQL 端点 |

## 价值回归

| 路径 | 说明 |
|------|------|
| `signals/value/pipeline.py` | `run_value_return_pipeline` |
| `signals/value/fetcher.py` | 拉 List 推文 |
| `signals/value/prefilter.py` / `deduplicator.py` | 预筛与语义去重 |
| `signals/value/evaluator.py` | LLM 打分 |
| `signals/value/threshold.py` / `store_policy.py` / `notifier.py` | 阈值、展示策略、推送 |

## 币安 Square / 带单

| 路径 | 说明 |
|------|------|
| `signals/binance_square/*` | 广场抓取、`run_binance_square_pipeline` |
| `signals/binance_copy_trading/*` | 带单员抓取、推荐理由卡片 |
| `signals/signal_parse_queue.py` | `_process_binance_square` 等 |

## 配置与输出

| 路径 | 说明 |
|------|------|
| `config/signals_channels.yaml` | Cards `channel_id` / `username` 映射 |
| `output/signals/cards.db` | 运行时生成 |
| `output/signals/state.json` | 运行时生成 |
| `.env` | `CARDS_API_URL`、`ALERT_LLM_*` 等 |

## 与列表信号弱相关（勿混入业务）

| 路径 | 说明 |
|------|------|
| `jobs/task_os/*` | Console「推送看板」任务，**不是** `GET /api/signals/cards` |
| `corpus/grok_web_automation.py` | 生图，与信号无关 |
| `docs/cdp-publish-api.md` | 对外发布 API |