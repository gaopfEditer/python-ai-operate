# 开发指南（外部 Agent）

## 启动

```bash
cd d:\frontend\main\python\TrendRadar
python console.py
```

改 `console/app.py` 或 `signals/*` 后 **重启** console；避免多进程占 8787。

## 修改影响面（速查）

| 你想改… | 必读 |
|---------|------|
| 卡片字段 | `card_db.py`、`store.py`、`push.py`、`app.js` render |
| 抓取 | `crawl.py`、`x_api_urls.py`、`.env` cookie |
| LLM 提示 | `analyze.py`、`value/evaluator.py` |
| 推送 | `push.py`、`signals_channels.yaml`、`push_enabled` 系列 |
| 新来源 | 新 pipeline + `source_mode` + API + `sigSourceLabel` |
| 列表排序/过滤 | `db_list_cards` only |
| 周期 | `cycle_watcher.py` |

## 测试建议（无强制测试套件）

1. `POST /api/signals/run` + 轮询 Job 至 `done`
2. `GET /api/signals/cards?limit=5` 检查 JSON
3. Console 信号页目视
4. 推送：Cards 服务本地起否 + `test-channel`

## 日志

| 路径 | 内容 |
|------|------|
| `logs/signals_fetch_routes.jsonl` | X 抓路 |
| Job log | API 返回 / UI `sig-run-log` |

## 代码风格

- 跟现有 `signals/` 同步风格；少抽象
- 不写无关 refactor
- 中文用户可见文案在 `index.html` / `app.js`

## Cursor 规则

改 API/Job：`console-backend.mdc`  
改 UI：`console-frontend.mdc`  
归属：`console-domain-map.mdc`

## 禁止事项

- 不要引入 webpack/vite
- 不要把 `corpus` 生图耦进 `pipeline`
- 不要在没有 bump 的情况下只改 `app.js`
- 不要假设 List pipeline 会自动 batch push（默认不推）

## 文档维护

行为变更时同步更新本目录对应 md，并保留 **CODE_CONFIRMED** / **UNKNOWN** 标注。