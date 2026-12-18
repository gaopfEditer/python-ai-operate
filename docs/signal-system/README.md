# 信号列表系统文档（Agent 入口）

本目录描述 TrendRadar Console 的 **列表信号** 子系统，供 Cursor / GrokBot / 其他 Agent 在**只改信号相关代码**时快速建立上下文。

仓库入口：`python console.py`（默认 `http://127.0.0.1:8787`）。前端零构建：`console/static/` + `console/app.py` 的 `handle_api`。

## 阅读顺序（推荐）

| 顺序 | 文件 | 用途 |
|------|------|------|
| 1 | [overview.md](./overview.md) | 解决什么问题、子系统边界 |
| 2 | [architecture.md](./architecture.md) | 前后端组成与存储 |
| 3 | [data-flow.md](./data-flow.md) | 采集→处理→入库→推送→展示 |
| 4 | [data-model.md](./data-model.md) | 字段、去重键、状态 |
| 5 | [api-contracts.md](./api-contracts.md) | HTTP 接口与 Job |
| 6 | [frontend-interactions.md](./frontend-interactions.md) | `#panel-signals` 与 API 映射 |
| 7 | [value-return.md](./value-return.md) | 价值回归流水线 |
| 8 | [binance-lanes.md](./binance-lanes.md) | 币安 Square / 带单（扩展信道） |
| 9 | [filtering-rules.md](./filtering-rules.md) | 去重、过滤、排序 |
| 10 | [signal-lifecycle.md](./signal-lifecycle.md) | 生命周期与推送策略 |
| 11 | [configuration.md](./configuration.md) | YAML 与 env |
| 12 | [development-guide.md](./development-guide.md) | 改字段影响面、约定 |
| 13 | [module-map.md](./module-map.md) | 文件归属速查 |
| 14 | [known-issues.md](./known-issues.md) | 已知问题与陷阱 |

## 证据等级（全文通用）

| 标记 | 含义 |
|------|------|
| **CODE_CONFIRMED** | 已对照当前源码 |
| **VERIFIED** | 有运行/测试记录（本目录多数为 CODE_CONFIRMED） |
| **INFERRED** | 合理推断，改代码前请再核实 |
| **UNKNOWN** | 尚未确认，文档中显式保留 |
| **OBSOLETE** | 已废弃路径 |

## 与仓库其他规则的关系

- 总览：仓库根 [AGENTS.md](../../AGENTS.md)
- Cursor 域地图：`.cursor/rules/console-domain-map.mdc`（列表信号一节）
- 抓路日志说明：[docs/signals_fetch_routes.md](../signals_fetch_routes.md)
- **CDP 对外发布**（`/api/v1/publish`）与信号采集无关，见 [docs/cdp-publish-api.md](../cdp-publish-api.md)

## 不在本目录范围

- 语料实验室、Memos、任务台、实时资讯预警（除与信号共用 Chrome CDP 配置外）
- 修改信号功能时 **不要** 顺带改无关面板；**不要** 引入前端构建链