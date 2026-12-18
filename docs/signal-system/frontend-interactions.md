# 前端交互（信号列表）

文件：`console/static/index.html`、`console/static/app.js`、`console/static/app.css`。  
修改 JS/CSS 后 **必须** bump `index.html` 中 `app.js?v=` / `app.css?v=`。

## 面板 DOM

- 主面板：`#panel-signals`
- 子模式：`[data-sig-mode]` → `list` | `user` | `binance` | `value` | `copy` | `copy_bf`
- 日志：`#sig-run-log`（或类名 `sig-run-log`，以 HTML 为准）

## 关键 JS 函数（搜索名）

| 函数 | 作用 |
|------|------|
| `loadSignalsPanel` | 进入面板时加载配置/状态 |
| `loadSignalCards` | `GET /api/signals/cards` 渲染 |
| `runSignalsCrawl` | List 抓取 Job |
| `runUserSignalsCrawl` | 博主/KOL |
| `runValueReturnCrawl` | 价值回归 |
| `runBinanceSquareCrawl` | 币安广场（名以 app.js 为准） |
| `sigSourceLabel` | `source_mode` → 中文标签 |
| `renderSignalCards` | DOM 构建 |

筛选器：方向、作者、列表 ID — 改筛选同步 query string 与 `loadSignalCards` 参数。

## Tab ↔ API 映射

| data-sig-mode | 典型 source_mode / API |
|---------------|------------------------|
| list | 默认 cards |
| user | user / kol |
| binance | binance_square |
| value | value_return + `/api/signals/value/run` |
| copy* | binance_copy_trading |

## Job 轮询

信号抓取多用通用 Job API（`POST` 返回 `job_id`）。成功后调用 `loadSignalCards()`。  
周期状态：定时或进入面板时 `GET /api/signals/status`。

## 样式

类名前缀 `.sig-`、卡片列布局。看板全屏问题属于 **任务台** `.tsk-*`，勿与 `.sig-*` 混改。

## Console「推送看板」

属于 **task-os** 任务面板，**不是** 信号卡片 API。Agent 不要假设推送看板数据来自 `cards.db`。**CODE_CONFIRMED** 域地图说明