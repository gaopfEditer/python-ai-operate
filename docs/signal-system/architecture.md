# 架构

## 分层

| 层 | 职责 | 主要位置 |
|----|------|----------|
| 展示 | Tab、筛选、卡片 UI、轮询 Job | `console/static/index.html`、`app.js`、`app.css` |
| API | 路由、Job、参数解析 | `console/app.py`（`handle_api` 内 `/api/signals/*`） |
| 领域 | 抓取、解析、入库、推送 | `signals/` |
| 存储 | SQLite 卡片 + JSON 状态 | `output/signals/cards.db`、`output/signals/state.json` |
| 配置 | 频道映射、Cards API | `config/signals_channels.yaml` + `state.json` 内 `config` |
| 外部 | Cards API 服务 | 默认 `http://127.0.0.1:3851/api/v1/cards` **CODE_CONFIRMED** |

## 数据存储双轨

1. **`cards.db`（主）**  
   表 `signal_cards`：推文/帖子结构化字段 + `signal_json` / `extra_json`。列表 API 声明 `storage: sqlite`。**CODE_CONFIRMED**（`console/app.py` `GET /api/signals/cards`）

2. **`state.json`（辅）**  
   - `config`：list_id、周期、KOL、CDP 端口等  
   - `windows[]`：每轮抓取统计  
   - `seen_tweet_ids` / `pushed_tweet_ids`：内存级去重辅助（有上限裁剪）**CODE_CONFIRMED**（`signals/store.py`）

历史 `state.cards[]` 仅迁移占位；新卡以 SQLite 为准。**CODE_CONFIRMED**（`upsert_card` 注释）

## 并发与 Job

- 长任务：`POST /api/signals/run` 等返回 `job_id`，轮询 `GET /api/jobs/{id}` **CODE_CONFIRMED**
- 运行控制：`signals/control.RunControl` 注册到 job_id；`POST /api/signals/control` 传 pause/resume/stop **CODE_CONFIRMED**
- 列表周期：`signals/cycle_watcher.py` 后台线程，5–15 分钟随机间隔调用 `run_list_signal_pipeline` **CODE_CONFIRMED**
- 发布锁：信号 push 与 CDP 发布使用不同路径；Cards 推送无全局重试队列 **CODE_CONFIRMED**（`push.post_card` 单次 HTTP）

## CDP / X API

- X 抓取默认 **Cookie + GraphQL API**，`SIGNALS_X_USE_CDP=1` 可走 CDP 回退 **CODE_CONFIRMED**（`signals/crawl.py`）
- `debugger_url` 存在 `state.config`，与发布/CDP 抓取可共用端口（常 `9223`）**CODE_CONFIRMED**
- 抓取路径审计：`logs/signals_fetch_routes.jsonl`（见 [signals_fetch_routes.md](../signals_fetch_routes.md)）

## 扩展信道（架构上并列）

币安 Square、带单、KOL 实时不与 `pipeline.run_list_signal_pipeline` 共用同一函数，但共用：

- `signals/store.upsert_card` → `card_db`
- `GET /api/signals/cards?source_mode=...`

详见 [binance-lanes.md](./binance-lanes.md)。

## 示意图

```text
  [Console UI]
       │ REST
       ▼
  console/app.py ──┬── signals/pipeline.py (X list/user/kol)
                   ├── signals/value/pipeline.py
                   ├── signals/binance_square/*
                   ├── signals/binance_copy_trading/*
                   └── signals/push.py ──► Cards API
       │
       ▼
  card_db (SQLite) ◄── state.json (config/windows/seen/pushed)
```