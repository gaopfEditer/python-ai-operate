# 高价值 · 信息研究中心 接口文档

这份文档约定「信息研究中心」的数据结构和 HTTP 接口，供其他 agent 写入概要，以及 task-os 顶栏「高价值」读取和打状态标记。

**实现状态：文档约定，接口尚未在本仓库实现。** 当前 task-os 页面读的是仓库快照 `task-os/data/high-value/research-center.json`，其中 `items` 和 `tasks` 为空，页面计数为 0。下面示例里的 BTC 条目只说明字段，不是已入库数据。

本机 Console 默认地址：`http://127.0.0.1:8787`

线上通信计划走 frp，形态参考 auto-script 的 `taskos-live-feed`（本机 `3852`，frp 远端 `39137`）。当前 frp 配置没有把 Console `8787` 映射出去，所以本文不写线上公网地址。

---

## 流程

1. 信息收集和后处理
2. 其他 agent 解析并生成概要
3. 通过本接口存入 python-ai-operate
4. task-os 读取这些概要，并在前端打标记状态
5. 概要分散到各主题池，之后从池子里实际研究

---

## 两套状态

写入返回里的 `status: "created"` 是**本次写入结果**，不是处理队列状态。

处理队列状态（task-os 前端打标记用）：

| id | 名称 |
|---|---|
| `pending_extract` | 待提取 |
| `pending_review` | 待复核 |
| `pending_research` | 待研究 |
| `practiced` | 已实践 |

新写入且未指定处理状态的条目，默认 `pending_extract`。

---

## 主题池

`topic_id` 表示大主题池，不是池下面的细分条目。

| topic_id | 页面名称 | 示例目录里的名称 |
|---|---|---|
| `crypto_trading` | 币圈运营与交易 | 币圈操作与交易 |
| `automated_trading` | 自动化交易与 Agent | 自动化交易 |
| `online_monetization` | 网络赚钱与商业模式 | （示例未给出） |
| `website_demand_dev` | 网站需求发现与软件开发 | （示例未给出） |

`online_monetization` 和 `website_demand_dev` 是为另外两个池补的标识，用户给的目录示例只列了前两个。

池内细分（页面左侧子项，例如「KOL 信号收集与交叉验证」）用 `subtopic_id`。它不在用户给的写入示例里，写入时可选。

---

## 1. 写入概要

```http
POST /api/high-value/items
Content-Type: application/json
```

### 请求

```json
{
  "agent_id": "crypto_researcher",
  "items": [
    {
      "source_url": "https://x.com/example/status/123",
      "platform": "twitter",
      "title": "BTC 大周期反转策略",
      "author": "example",
      "raw_content": "原始抓取内容……",
      "topic_id": "crypto_trading",
      "tags": ["BTC", "反转策略"],
      "summary": "研究 BTC 大周期超跌后的反转机会。",
      "key_points": [
        "日线判断趋势",
        "4小时寻找入场形态"
      ],
      "value_score": 85,
      "related_task_ids": ["task_001"]
    }
  ]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | string | 是 | 写入方 agent |
| `items` | object[] | 是 | 本批概要，至少 1 条 |
| `items[].source_url` | string | 否 | 原文链接 |
| `items[].platform` | string | 否 | 来源平台，例如 `twitter` |
| `items[].title` | string | 是 | 标题 |
| `items[].author` | string | 否 | 作者 |
| `items[].raw_content` | string | 否 | 原始抓取内容 |
| `items[].topic_id` | string | 是 | 大主题池 |
| `items[].subtopic_id` | string | 否 | 池内细分，页面导航用 |
| `items[].tags` | string[] | 否 | 标签 |
| `items[].summary` | string | 否 | 概要 |
| `items[].key_points` | string[] | 否 | 要点 |
| `items[].value_score` | number | 否 | 价值分 |
| `items[].related_task_ids` | string[] | 否 | 关联任务 |
| `items[].status` | string | 否 | 处理队列状态。省略时为 `pending_extract` |

### 响应

```json
{
  "success": true,
  "results": [
    {
      "item_id": "item_001",
      "status": "created"
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `success` | 整批是否成功 |
| `results[].item_id` | 服务端分配的条目标识，之后读取和打标记都用它 |
| `results[].status` | 写入结果。新建为 `created` |

`results` 与请求 `items` 按下标一一对应。

---

## 2. 读取目录

```http
GET /api/high-value/catalog
```

```json
{
  "topics": [
    {
      "topic_id": "crypto_trading",
      "name": "币圈操作与交易"
    },
    {
      "topic_id": "automated_trading",
      "name": "自动化交易"
    }
  ],
  "tasks": [
    {
      "task_id": "task_001",
      "title": "研究大周期反转策略"
    }
  ]
}
```

实际目录应包含四个主题池。示例只列了两个，用来说明 `topic_id` 和 `name`。`tasks` 目前为空，上面的 `task_001` 同样是结构示例。

页面展示名采用「币圈运营与交易」「自动化交易与 Agent」。目录里若返回示例中的短名称，可用别名对应到同一个 `topic_id`。

---

## 3. 读取概要

供 task-os「高价值」信息研究中心拉取。

```http
GET /api/high-value/items
GET /api/high-value/items?topic_id=crypto_trading
GET /api/high-value/items?status=pending_research
```

| 查询参数 | 说明 |
|---|---|
| `topic_id` | 只返回该主题池 |
| `status` | 只返回该处理队列状态 |

响应中的每条概要在写入字段之外带上 `item_id` 和处理状态：

```json
{
  "success": true,
  "items": [
    {
      "item_id": "item_001",
      "agent_id": "crypto_researcher",
      "source_url": "https://x.com/example/status/123",
      "platform": "twitter",
      "title": "BTC 大周期反转策略",
      "author": "example",
      "raw_content": "原始抓取内容……",
      "topic_id": "crypto_trading",
      "tags": ["BTC", "反转策略"],
      "summary": "研究 BTC 大周期超跌后的反转机会。",
      "key_points": ["日线判断趋势", "4小时寻找入场形态"],
      "value_score": 85,
      "related_task_ids": ["task_001"],
      "status": "pending_extract"
    }
  ]
}
```

没有入库条目时，`items` 为 `[]`。不要用界面示意数字（128、16、32 等）填充。

---

## 4. 更新处理状态

task-os 前端给一条概要打标记。

```http
PATCH /api/high-value/items/{item_id}
Content-Type: application/json
```

```json
{
  "status": "pending_research"
}
```

`status` 只能是 `pending_extract`、`pending_review`、`pending_research`、`practiced`。

```json
{
  "success": true,
  "item_id": "item_001",
  "status": "pending_research"
}
```

这里的 `status` 是处理队列状态，不是写入返回里的 `created`。

---

## 错误

```json
{
  "success": false,
  "error": "缺少 items"
}
```

| HTTP | 情况 |
|---|---|
| 400 | 请求体不是对象、`items` 为空、`topic_id` 不在目录中、处理状态不合法 |
| 404 | `item_id` 不存在 |
