# API 契约

基址：运行 `python console.py` 后的 host（默认 `http://127.0.0.1:8787`）。  
实现：**CODE_CONFIRMED** 均在 `console/app.py` `handle_api` 分支。

## 卡片查询

### `GET /api/signals/cards`

| Query | 说明 |
|-------|------|
| `list_id` | 过滤列表 |
| `source_mode` | `list`、`user`、`value_return`、`binance_square` 等 |
| `author` | 博主 |
| `direction` | long / short / neutral |
| `hide_expired` | 1 隐藏过期 |
| `limit` / `offset` | 分页 |

响应含 `storage: "sqlite"`、`items[]`。

### `GET /api/signals/status`

周期 watcher、最近窗口、配置摘要。

### `GET /api/signals/config` / `POST`（或 PUT）

读写 `state.config`；具体方法名以 `app.py` 为准。

## 运行与 Job

### `POST /api/signals/run`

| Body 字段 | 说明 |
|-----------|------|
| （空） | 默认 List 抓取 |
| `mode: "user"` | 博主回溯 |
| `handle` | @ 名 |
| `weeks` / `backfill_range` | 回溯范围 |
| `kol_realtime: true` | KOL 实时；可推送 |

返回 `{ job_id }` → `GET /api/jobs/{job_id}` 日志在 `sig-run-log` 或通用 Job UI。

### `POST /api/signals/control`

`{ job_id, action: "pause"|"resume"|"stop" }`

### `POST /api/signals/push`

手动推送未推送卡片到 Cards API（可带筛选 body，以 `app.py` 实现为准）。

## 价值回归

| 方法 | 路径 |
|------|------|
| POST | `/api/signals/value/run` |
| GET/POST | `/api/signals/value/config` |
| POST | `/api/signals/value/archive`（若存在） |

## 币安

| 方法 | 路径 |
|------|------|
| POST | `/api/signals/binance-square/run` |
| GET | `/api/signals/binance-square/status`（若有） |
| POST | `/api/signals/binance-copy/run` 或类似路径 |

**Agent**：新增路由时应在本文档与 `frontend-interactions.md` 同步；搜索 `app.py` 中 `signals/binance`。

## 完整路由清单（CODE_CONFIRMED `console/app.py`）

| 方法 | 路径 |
|------|------|
| GET/POST | `/api/signals/config` |
| GET/POST | `/api/signals/kol-realtime` |
| POST | `/api/signals/kol-realtime/run` |
| GET/POST | `/api/signals/cycle` |
| GET/POST | `/api/signals/watch` |
| GET | `/api/signals/channels` |
| POST | `/api/signals/push` |
| POST | `/api/signals/push-test` |
| GET | `/api/signals/cards` |
| GET | `/api/signals/cards/ws-config` |
| GET | `/api/signals/cards/remote` |
| POST | `/api/signals/cards/validate` |
| GET | `/api/signals/cards/validate/{job_id}` |
| POST | `/api/signals/cards/backtest` |
| POST | `/api/signals/cards/reparse` |
| GET/POST | `/api/signals/value/config` |
| POST | `/api/signals/value/archive` |
| POST | `/api/signals/value/run` |
| POST | `/api/signals/run` |
| POST | `/api/signals/user/run` |
| POST | `/api/signals/user/clear-cache` |
| GET/POST | `/api/signals/binance-square/config` |
| GET/POST | `/api/signals/binance-square/cycle` |
| POST | `/api/signals/binance-square/sync-cards` |
| GET | `/api/signals/binance-square/posts` |
| POST | `/api/signals/binance-square/clear-cache` |
| POST | `/api/signals/binance-square/run` |
| GET/POST | `/api/signals/binance-copy/config` |
| GET | `/api/signals/binance-copy/excursions` |
| GET/POST | `/api/signals/binance-copy/cycle` |
| POST | `/api/signals/binance-copy/run` |
| POST | `/api/signals/control` |
| GET | `/api/signals/media` |

## Cards API（外部）

配置：`CARDS_API_URL`（默认 `http://127.0.0.1:3851/api/v1/cards`）  
频道映射：`config/signals_channels.yaml`  
Payload 字段见 `signals/push.py` `_card_payload`。

## 错误约定

- Job 失败：`job.status === "failed"`，`error` 字符串
- 同步 API：`{ success: false, error: "..." }` 常见
- HTTP 4xx/5xx：控制台 `fetch` 在 `app.js` 中需统一提示 — **INFERRED** 改 API 时检查 `app.js` catch