# TrendRadar Agent 提示

本仓库控制台为 **零构建** 的 `console/` 单页 + `console/app.py` 入口；大块 API 已拆分：`signals_api.py`、`corpus_api.py`、`publish_console_api.py`、`realtime_api.py`、`posts_crawl_api.py`、`tweet_cards_api.py`，另见 `publish_api.py`（`/api/v1/publish`）。

优化前端或其配套后端时：

1. 优先阅读 `.cursor/rules/console-overview.mdc`
2. 改 UI → `console-frontend.mdc`
3. 改 API/Job → `console-backend.mdc`
4. 找文件归属 → `console-domain-map.mdc`

**仅改信号列表 / 价值回归 / 币安信道**：先读 [docs/signal-system/README.md](docs/signal-system/README.md)。

入口：`python console.py`（默认端口 8787）。改 `app.js`/`app.css` 都必须 bump `index.html` 中的 `?v=`（JS 和 CSS 各有自己的版本号，缺一不可，只改其中一个会导致浏览器用旧缓存）。改 Python 后重启 console，并避免多进程占用同端口。
