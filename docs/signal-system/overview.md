# 概述

## 解决什么问题

**列表信号系统**把多来源的社交/交易相关内容聚合成**统一「信号卡片」**，在 Console 的 **信号列表**（`#panel-signals`）中浏览、筛选、回溯，并可选推送到外部 **Cards API**（见 `config/signals_channels.yaml`）。**CODE_CONFIRMED**

用户目标大致包括：

1. 盯 X List / 博主 / KOL 实时流里的**可交易观点**（币种 + 方向）
2. 对 List 内容做**价值回归**（非交易向的 LLM 评分与推荐）
3. 盯**币安广场**、**跟单**等平行信道（与 X 列表共用卡片库）
4. 运维：周期抓取、暂停/终止 Job、频道映射测试、卡片校验/重解析

## 子系统划分

```text
A. 列表交易信号（X）
   crawl → pipeline → analyze → SQLite + 可选 push

B. 价值回归（X List，同一 list_id 配置）
   value/fetcher → prefilter → dedup → evaluator → threshold → SQLite

C. 扩展信道（共用 cards.db，不同 source_mode）
   binance_square / binance_copy_trading / kol_realtime / user_backfill
```

**CODE_CONFIRMED**：`source_mode` 与 `source_modes` 出现在 `signals/card_db.py` 合并与筛选逻辑中。

## 控制台入口

- HTML：`console/static/index.html` → `#panel-signals`
- JS：`console/static/app.js` → `sig*`、`loadSignalsPanel`、`loadSignalCards`、`runSignalsCrawl`、`runValueReturnCrawl`
- API 前缀：`/api/signals/*`（实现在 `console/app.py` 的 `handle_api`）

## 与「python-ai-operate」名称

对外 Cards API 的 `source` 字段形如 `python-ai-operate:x`（`signals/push.py` 中 `CARDS_SOURCE_APP`）。**CODE_CONFIRMED** 本仓库目录名为 TrendRadar，逻辑一致。

## 成功标准（改代码时）

- API 契约保持稳定（见 [api-contracts.md](./api-contracts.md)）
- 卡片写入 `output/signals/cards.db` 后，`GET /api/signals/cards` 能读出且前端能渲染
- 周期/Job 可暂停终止（`signals/control.py` + `POST /api/signals/control`）
- 勿把 CDP 发布、文生图、语料实验室逻辑耦进 `signals/` 流水线