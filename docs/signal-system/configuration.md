# 配置

## 文件

| 文件 | 内容 |
|------|------|
| `config/signals_channels.yaml` | Cards 频道：`channel_id`、`username`、匹配规则 |
| `output/signals/state.json` | 运行时 `config` + `windows` + seen/pushed |
| `.env` | 密钥与 URL |

## state.config 常见键

（以 `GET /api/signals/config` 返回为准）

| 键 | 说明 |
|----|------|
| `list_id` | X List UUID |
| `cycle_enabled` | 周期抓取 |
| `push_enabled` | List 异步解析后增量推送 |
| `user_profile_url` / `user_backfill_range` | 博主回溯 |
| `kol_realtime_push_enabled` | KOL 实时 pipeline 末尾推送 |
| `user_max_tweets` / `kol_realtime_max_tweets` | 条数上限 |
| `debugger_url` | CDP WebSocket（抓取/部分币安） |
| `value_*` | 价值回归 |

`save_config` 合并写入 `state.json`，勿手改坏 JSON。

## 环境变量

| 变量 | 说明 |
|------|------|
| `CARDS_API_URL` | Cards 服务 |
| `SIGNALS_X_USE_CDP` | X 抓取走 CDP |
| `ALERT_LLM_*` / 模型相关 | 分析与价值 LLM（grep `signals/` 确认引用） |

X Cookie：多账号见 `signals/accounts.py` 与 Console 账号 UI/API。

## 周期 watcher

`cycle_enabled` 为真时 `cycle_watcher` 线程调用 List pipeline。  
改间隔读 `cycle_watcher.py`（随机 5–15 分钟）**CODE_CONFIRMED**

## Agent 规则

- 新配置键：默认值写在 `get_config()` 或 pipeline 读取处 + 前端表单（若有）+ 本文档
- 频道映射改 YAML 后可用 `POST /api/signals/test-channel` 验证