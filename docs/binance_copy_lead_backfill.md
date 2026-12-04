# 币安带单员深度回补

## 何时用

- 单频道要尽可能拉满 **order-history / 页面时间线**
- `/show/rank` 实时带单镜像落后于 `today-pnl` 或 Operate 控制台
- 新加入 `binance_copy_trading_signals.yaml` 的 `leads[]`，需一次性灌历史

## 数据源与上限

| 通道 | 说明 |
|------|------|
| **bapi** | `lead-portfolio/order-history`，分页约 50 条/页；易遇「系统正忙」，需多轮 + 间隔 |
| **CDP** | 详情页「最新操作记录」滚动；DOM 条数通常少于 bapi，作补全 |
| **过滤** | `backfill_range`：`last_7d` … `last_90d`、`last_180d`（`signals/backfill_range.py`） |

同一带单员在币安侧若无更长历史，**180 天窗口也只会保留实际存在的单子**。

## 推荐命令

```bash
cd python-ai-operate

# 默认：last_180d，4 轮 bapi（每轮间隔 90s），入库
python3 scripts/binance_copy_lead_backfill.py 5230099962881911809

# 加长：5 轮 + 结束后 CDP 补滚
python3 scripts/binance_copy_lead_backfill.py 5230099962881911809 \
  --range last_180d --passes 5 --pass-delay 120 --cdp-after

# 仅预览
python3 scripts/binance_copy_lead_backfill.py 5230099962881911809 --no-persist
```

Console 等价（单轮）：

```bash
curl -X POST http://127.0.0.1:8787/api/signals/binance-copy/run \
  -H 'Content-Type: application/json' \
  -d '{"lead_ids":["5230099962881911809"],"backfill_range":"last_180d","max_records_per_lead":800,"persist_cards":true}'
```

## 前置条件

1. Chrome 已开远程调试（默认 `127.0.0.1:9223`），并已登录币安
2. `config/binance_copy_trading_signals.yaml` 中该 `id` 的 `enabled: true`
3. `persist_cards: true`（脚本默认开启）

## 报告

每次运行写入 `output/backfill_reports/copy_lead_<id>_<timestamp>.json`：

- `db_before` / `db_after`：`cards.db` 条数与时间范围
- `passes[]`：每轮 `total`、`new_count`、原始单时间跨度

## 同步到 auto-script 看板

入库后在本机 collect:ui 执行（或等 15min 定时）：

```bash
curl -X POST http://127.0.0.1:3851/api/kolvip/sig/sync \
  -H 'Content-Type: application/json' \
  -d '{"sources":{"kolvip":false,"copy":true,"telegram":false}}'
```

Operate 周期抓取入库后会自动防抖触发上述 sync（`signals/taskos_live_feed.py`）。

## 环境变量

| 变量 | 作用 |
|------|------|
| `BINANCE_COPY_USE_CDP=1` | 强制整轮走页面滚动，不走 bapi |
| `BINANCE_COPY_API_ONLY=1` | 仅 bapi，失败不回退 CDP |

## 故障

- **第二页起「系统正忙」**：加大 `--passes` 与 `--pass-delay`；勿并发多 lead 抓取
- **CDP 仅十来条**：页面虚拟列表未加载更深，以多轮 bapi 为主
- **Console 未重启**：`last_180d` / bapi 退避等代码改动需重启 8787 进程后 API 作业才生效；CLI 脚本 `scripts/binance_copy_lead_backfill.py` 不依赖 Console 重启