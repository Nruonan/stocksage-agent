# 数据缓存与限流治理设计方案

> 状态：P0 / P1 已实施，P2 起待排期
> 范围：`backend/app/services/akshare_service.py`、`mx_timed_cache.py`、`redis_cache.py`、`stock_file_cache.py`、`dashboard_warmup.py`、`config.py`、`docker-compose.yml`
> 目标：在**不新增数据源**的前提下，把 akshare 远端请求量压到限流阈值以下，并让日K/分时线在多进程、重启后仍能复用缓存。

---

## 1. 背景：当前限流的真实成因

排查结论按影响权重排序如下，**三条都是代码层面可确认的事实，不是推测**。

### 1.1 限速器已被摘除（最高优先级）

`backend/app/services/akshare_service.py:204`

```python
def _throttled_call(group: str, fn, args, kwargs):
    """在 akshare 专用线程池里先限速再执行远端调用。"""
    return fn(*args, **kwargs)
```

`git log -S"_throttle.wait"` 显示这一行在提交 `aaa9598`（阶段4：脱妙想收尾）中被删除，文档字符串未同步修改。连带后果：

| 符号 | 位置 | 现状 |
|---|---|---|
| `_GROUP_INTERVAL` | 50-61 | 死代码，无引用 |
| `_Throttle` 类 | 110-135 | 死代码，无实例调用 |
| `_throttle` 实例 | 135 | 死代码 |
| `AKSHARE_THROTTLE_MAX_WAIT` | 78 | 死配置，`.env.example` 仍在文档中列出 |

`_AKSHARE_MAX_WORKERS` 默认 8，意味着**零间隔的 8 路并发**直打 push2。东财按接口维度限流，这个并发度足以在数秒内触发 `Push2RateLimitError`，随后 `_breaker` 按接口名熔断 300 秒，整份深度报告缺章。

### 1.2 日K 缓存键设计导致命中率接近零

`akshare_service.py:826`

```python
cache_key = f"{target}:{start}:{end}:{adjust}"
```

`start` 由调用方传入的 `days` 反推（`start = today - days`），因此：

- 同一只股票，`days=30` 与 `days=60` 生成两个不同的 key；
- 跨零点后 `end` 变化，前一天写入的缓存**全部失效**，即使其中 99% 的历史 K 线完全相同；
- 前端图表切换周期（近 1 月 / 3 月 / 1 年）即产生三次远端全量拉取。

分钟线同理，key 含 `days`（`1311` 行）。

### 1.3 进程内缓存容量与形态不匹配

`mx_timed_cache.py` 的 `MXTimedCache(max_entries=400)`：

- 淘汰策略是**按写入顺序 FIFO**（`_order.pop(0)`），不是 LRU，热数据会被冷数据挤掉；
- 400 条对日K来说严重不足。单只股票 10 年日K约 2400 行，序列化后 400~600 KB，400 条即 200 MB 级内存占用；
- 纯进程内，**多 worker 不共享、重启即清零**。当前 `uvicorn` 若起多进程，每个进程各拉一份。

### 1.4 启动期港美名称预热

`dashboard_warmup.py` 的 `_warm_market_names()` 在启动时调用 `market_name_index.warm_in_background()`，后者通过 `stock_hk_spot_em` / `stock_us_spot_em` **全市场分页抓取**名称索引。东财美股快照实测 40 s 以上，新浪美股 900+ 页。启动即打满限流池，且与首屏 A 股请求争抢配额。

---

## 2. 设计原则

1. **先减请求，再加缓存**。缓存解决的是重复请求，限速器解决的是并发尖峰，两者不能互相替代。
2. **Redis 是可选增强，不是硬依赖**。`CACHE_BACKEND=memory` 时行为与当前完全一致，Redis 挂掉必须自动降级而非抛错。
3. **TTL 由交易日历决定，不由固定秒数决定**。收盘后的日K是终态数据，没有理由 1 小时后重新拉。
4. **不引入新数据源**。复用现有东财 / 腾讯 / 新浪链路，只改变"什么时候去打"。
5. **拒绝过度设计**。不引入消息队列、不做全市场日K预热、不搞多级一致性协议。

---

## 3. 缓存分层架构

```
请求
  │
  ├─ L1  进程内 MXTimedCache（保留，热路径零 IO）
  │     命中 → 返回
  │
  ├─ L2  Redis（新增，跨进程 / 跨重启共享）
  │     命中 → 回填 L1 → 返回
  │
  ├─ L3  磁盘快照（stock_file_cache / spot_all.json / akshare_fixture）
  │     命中 → 返回并标注 stale，后台刷新
  │
  └─ 远端拉取（经限速器 + 分布式锁）
        成功 → 写 L2 + L1 → 返回
```

### 3.1 为什么保留 L1

日K的读取热点集中在少量自选股上，L1 命中可避免每次请求都走 Redis 网络往返 + JSON 反序列化。L1 TTL 取 `min(L2 剩余 TTL, 60s)`，避免 L1 与 L2 数据版本长期分叉。

### 3.2 L2 实现边界

新增 `backend/app/services/redis_cache.py`，**只暴露四个方法**：

```python
class RedisCache:
    def get(self, key: str) -> Optional[Any]: ...
    def set(self, key: str, payload: Any, ttl: float) -> None: ...
    def delete(self, key: str) -> None: ...
    def try_lock(self, key: str, ttl: float) -> bool: ...   # SET NX EX
```

约束：

- 序列化用 **JSON**（现有数据已是 `list[dict]`，天然可序列化），不使用 pickle（安全 + 可跨语言排查）。
- 单值超过 `CACHE_COMPRESS_THRESHOLD`（默认 64 KB）时用 `zlib` 压缩，key 加 `:z` 后缀标识。
- 所有方法内部 `try/except`，Redis 异常一律 `logger.warning` 后返回 `None`/`False`，**不向上抛**。
- 连接池 `ConnectionPool(max_connections=16)`，`socket_timeout=0.2s`，`socket_connect_timeout=0.2s`。超时必须短——缓存拖慢请求比缓存失效更糟。

---

## 4. 键设计与 TTL 策略

### 4.1 键格式

```
stocksage : ak:{dataset}:v1 : {sha256(payload)[:32]}
└─ 前缀 ─┘ └── L1 内部 key ──┘
```

- `stocksage`：`CACHE_KEY_PREFIX`，只加在 L2，用来与同一 Redis 实例的其它业务隔离。
- `dataset`：`hist` / `hist_min` / `spot_all` / `financial` / `profile` / `holders` / `news` / `notice` / `research` 等 30 余个。
- `v1`：`_CACHE_SCHEMA_VERSION`。字段口径变更时递增，一次性让旧结构失效，避免新旧混读。
- `payload`：参与唯一性判定的规范化参数，例如 `hist` 为 `{code}:{adjust}`（见 4.3）。

L1 与 L2 共用同一个内部 key，因此 L2 回填 L1 无需二次映射。

不使用 hash tag，当前为单实例部署，无集群跨槽需求。

### 4.2 TTL 矩阵（已实施值）

全部 akshare 数据集都写 L2，TTL 沿用原有分级：

| 类别 | 数据集 | TTL |
|---|---|---|
| 实时行情 | `spot_all` 全市场快照 | 240 s |
| 指数 / 板块 | `index_spot`、`sector_all` | 300 s |
| 个股日K | `hist` | **300 s**（`TTL_HIST_STOCK`） |
| 指数日线 | `index_daily` | 3600 s |
| 分时线 | `hist_min`、`index_min` | **120 s**（`TTL_MIN` 由 600 下调） |
| 资讯 | `news`、`market_news`、`board_summary` | 600 s |
| 公告 / 研报 / 机构评级 | `notice`、`research`、`institute` | 1800~3600 s |
| 财务 | `financial`、`earnings_*`、`margin`、`hold_change` | 6 h |
| 三大报表 | `statement` | 12 h |
| 分红 / 限售 / 基金持仓 / 主营 | `dividend`、`restricted`、`fund_hold`、`main_biz` | 12 h |
| 档案 / 股东 / 代码表 / 同业 / 宏观 | `profile`、`holders`、`code_list`、`*_cons`、`macro` | 24 h |
| 资金流 / 龙虎榜 / 净值 | `fund_flow`、`lhb`、`fund_nav` | 1800~21600 s |

两处调整的原因：

- 日K从 3600 s 降到 300 s：盘中当日 K 线仍在变化，1 小时滞后不可接受；5 分钟配合增量拉取后，远端代价只有 1~2 天数据。
- 分时线从 600 s 降到 120 s：分时图刷新频率最高，10 分钟明显卡顿。

**P2 待做**：收盘后日K是终态，应延长至次日 09:15 而不是每 5 分钟重拉一次。这需要交易日历判定，当前未实现。

### 4.3 日K键与增量拉取（已实施）

key 由 `{code}:{start}:{end}:{adjust}` 改为 **`{code}:{adjust}`**，`stock_hist` 忽略 `start_date`、始终从 `_FULL_HIST_START=19900101` 拉全量。调用方的 `days` 差异由上层 `rows[-hold:]` 切片消化。

- 首次请求某只股票，后续所有 `days=30/60/250` 请求**本地切片命中**，零远端调用。
- 首次 payload 较大（10 年约 500 KB，压缩后约 120 KB），对 Redis 完全可接受。

**增量更新**：缓存过期（300 s）后不再全量重拉，而是以过期快照的最后一个交易日为起点：

```python
base = _cache_stale("hist", cache_key)      # L1 中的过期快照
start = base[-1]["日期"] if base else _FULL_HIST_START
rows = _merge_series(base, fetch(start, end), "日期")   # 新值覆盖同日旧值
```

从最后一条开始（含该日）而非其后一天，是为了覆盖盘中当日 K 线的持续变动。快照不存在时（首次 / 进程重启且 Redis 已过期）退回全量。

### 4.4 分钟线增量拉取（已实施）

key 保持 `{code}:{period}:{adjust}:{days}`，增量逻辑与日K一致，字段为 `时间`：

```python
base = _cache_stale("hist_min", cache_key)
tail = fetch(start=base[-1]["时间"], end=今日15:30, period=period)
```

增量请求失败或返回空时**静默退回全量**，不让优化路径影响可用性。

未做按 `trade_date` 分片（原计划的 4.4）：单日 1 分钟线仅 240 行，分片带来的复杂度大于收益。

**关于增量的真实收益**：东财限流按请求频率而非数据量，所以增量不减少请求次数——请求次数由 TTL 控制。增量的价值在于把单次拉取从数千行降到 1~2 天，缩短响应时间与服务端处理开销。

---

## 5. 防穿透 / 防击穿 / 防雪崩

### 5.1 防击穿：分布式单飞

现有 `_single_flight`（`akshare_service.py:1556`）是**进程内** `threading.Event` 合并，多 worker 下每个进程各拉一份。

方案：L2 未命中时先抢 Redis 锁：

```
SET stocksage:lock:{cache_key} 1 NX EX 15
  成功 → 拉远端 → 写 L2 → 释放锁
  失败 → 轮询 L2（100ms × 最多 20 次，共 2s）
         命中则返回；超时则读取过期快照（stale）返回，不重复拉取
```

锁 TTL 必须小于 `_AKSHARE_CALL_TIMEOUT`（45 s）对应的实际耗时上界，取 15 s 并在 `finally` 中主动 `DEL`。抢锁失败且无 stale 可读时，返回明确的 `rate_limited` 错误，由上层降级——**不允许等待超过 2 s**。

### 5.2 防雪崩：TTL 抖动

同一批预热或同一时刻过期的 key 会形成尖峰。写入 Redis 时 TTL 加 ±10% 随机抖动：

```python
ttl = int(ttl * random.uniform(0.9, 1.1))
```

### 5.3 防穿透：空结果短缓存

`not_found` 结果（退市、错误代码）当前不写缓存，导致每次请求都打远端。改为写入 60 s 的哨兵值 `{"__empty__": true}`，读取时识别并直接抛 `not_found`。

### 5.4 熔断改造

现有 `_breaker` 固定 300 s 一刀切。改为指数递增：

| 连续限流次数 | 熔断时长 |
|---|---|
| 1 | 120 s |
| 2 | 300 s |
| 3 | 900 s |
| ≥4 | 1800 s |

成功一次即清零。按**接口名**（`stock_zh_a_hist_em` 等）而非分组判定，与东财实际阈值维度对齐——这一点现有代码注释已写明，只是限速分组仍是域名粒度，需要同步细化。

---

## 6. 限速器恢复

### 6.1 恢复调用

`_throttled_call` 内恢复 `_throttle.wait(group)`，一行改动。

### 6.2 分组粒度细化

`_GROUP_INTERVAL` 从域名组改为**接口名**为主键，域名组作为兜底：

```python
_INTERVAL_BY_SOURCE = {
    "stock_zh_a_hist_em": 2.0,        # push2his
    "stock_zh_a_hist_min_em": 2.0,    # push2，最严
    "stock_zh_a_spot_em": 2.0,
    "stock_individual_fund_flow": 0.8,
    "stock_individual_notice_report": 0.6,
}
```

理由：同一域名下不同接口的阈值差异极大，按域名统一 2 s 会让 datacenter 类接口白白变慢 3 倍。

### 6.3 线程池与间隔的匹配

push2 间隔 2 s、池 8 worker 时，8 个 push2 任务实际被串行化到 0.5 QPS，多余线程只在 `wait()` 里排队，等待超过 `_THROTTLE_MAX_WAIT=30s` 直接被拒。

建议 `AKSHARE_MAX_WORKERS` 默认降到 **4**，让排队更早暴露为 `rate_limited`，而不是堆到 30 s 才拒绝。间隔 2 s × 4 worker ≈ 2 QPS 上界，配合缓存命中率，可稳定运行。

---

## 7. 美股 / 港股下线（已实施：完全删除）

### 7.1 处置原则

**整体删除，不留能力**。港美逻辑的唯一价值是覆盖境外标的，而它是启动期全市场分页抓取的唯一来源——即限流的主因。保留解析层只会让"支持哪些市场"在代码里存在两套事实来源。

### 7.2 已删除的模块

| 文件 | 原职责 | 处理 |
|---|---|---|
| `services/akshare_market_service.py` | 港美按标的行情/日K/分钟线/财务 | 删除 |
| `services/market_name_index.py` | 港美全市场名称索引（启动预热来源） | 删除 |
| `services/market_code.py` | `cn/hk/us` 三元组解析与 `storage_code` | 删除 |
| `tests/test_market_code.py` | 上述解析的单元测试 | 删除 |

### 7.3 连带改动

| 位置 | 改动 |
|---|---|
| `dashboard_warmup.py` | 删除 `_warm_market_names()` 及其线程，启动不再拉取全市场美股名称 |
| `market_service.py` | `_hist_rows_for` 删除（调用方直接走 `stock_hist`）；`_load_quote` / `_load_financial` / `get_stock_minute` 去掉市场分支；`search_stocks` 删除 `market` 参数与港美联想，返回项简化为 `{code, name}` |
| `watchlist_service.py` | `_quote_for` / `_fetch_quote_map` / `_name_from_spot` / `_resolve_stock` 去掉市场维度，`_resolve_stock` 返回 `(code, name)` |
| `simulation_service.py` | `_fetch_quote` / `_quote_map` 去掉市场维度，下单入口改为校验 6 位 A 股代码 |
| `report_service.py` | `_fetch_kline` 直接用 `code`，不再经 `parse_market_code` |
| `session_insight_service.py` | 删除 `_PREFIXED_CODE_RE`，仅提取 6 位 A 股代码 |
| `akshare_service.py` | `_SLOW_SOURCES` 置为空集（港美是唯一慢源）；`_GROUP_INTERVAL` 删除 `hk_*` / `us_*` 分组 |
| `api/market.py` | `/search` 去掉 `market` 查询参数 |
| `api/simulation.py` | 下单请求的代码描述改为 6 位 A 股 |
| `models/watchlist.py`、`models/simulation.py` | 删除 `market` 列；唯一约束改为 `(user_id, code)`；`WatchlistItem.to_dict` 去掉 `market` 字段 |
| `simulation_service.py`（第二次） | 删除 `market=` 写入、`SimulationPosition.market ==` 条件与持仓/委托返回的 `market` 字段 |
| 前端三处 | `StockAnalysis.vue` 删除市场下拉与港美解析、热门股去掉港美；`ChatAssistant.vue` 删除市场标签与 ticker 识别；`Simulation.vue` 文案 |

### 7.4 存量数据与列删除

`market` 列**已删除**，唯一约束回落为 `(user_id, code)`：

| 表 | 处理 |
|---|---|
| `watchlist_items` | 删列；`uq_watchlist_user_market_code` → `uq_watchlist_user_code` |
| `simulation_positions` | 删列；`uq_simulation_position_user_market_code` → `uq_simulation_position_user_code` |
| `simulation_orders` / `simulation_trades` | 删列（无唯一约束） |

项目无 alembic，`Base.metadata.create_all` 不改已有表，因此存量库需执行一次
`python backend/scripts/drop_market_column.py`。脚本行为：

1. 先检测 `(user_id, code)` 是否重复——原约束含 market，理论上可能存在同码跨市场两行；
2. 有重复则**中止并列出明细**，不自动删数据；
3. 删旧约束 → 删列 → 建新约束，全部 `IF EXISTS` / `IF NOT EXISTS`，可重复执行。

正向脚本 `migrate_market_column.py` 已删除，避免被误执行重新加列。

**兼容性**：旧库即使不跑迁移脚本，代码也能正常运行——ORM 不再读写 `market`，该列 `NOT NULL DEFAULT 'cn'` 会自动填充。迁移脚本只用于清理 schema。

存量港美自选股 / 持仓数据不删除，读取时因行情取不到而显示为空值，不做不可逆的数据操作。

---

## 8. 配置项

```bash
# 缓存后端：memory（默认，行为与现状一致）| redis
CACHE_BACKEND=memory

# Redis（config.py 已存在，仅补依赖与使用）
REDIS_HOST=localhost
REDIS_PORT=6379
REDIS_DB=0
REDIS_PASSWORD=
CACHE_KEY_PREFIX=stocksage
CACHE_LOCK_TTL=15
CACHE_COMPRESS_THRESHOLD=65536

# 限流（恢复生效）
AKSHARE_MAX_WORKERS=4
AKSHARE_THROTTLE_MAX_WAIT=15
```

依赖新增：`backend/requirements.txt` 加 `redis>=5.0.0`（根 `requirements.txt` 以 `-r` 引用，无需重复）。

---

## 9. 分阶段实施

| 阶段 | 内容 | 状态 |
|---|---|---|
| **P0** | 恢复 `_throttle.wait`；`AKSHARE_MAX_WORKERS` 8→4；`AKSHARE_THROTTLE_MAX_WAIT` 30→15；港美能力整体下线 | ✅ 已实施 |
| **P1** | 新增 `redis_cache.py`；**全部 akshare 数据集**接入 L2；日K键改为 `{代码}:{复权}` 全量模式；**日K/分时线增量拉取**；`docker-compose` 加 redis 服务 | ✅ 已实施 |
| **P2** | 交易日历 TTL（收盘后延长至次日 09:15）；分布式锁；TTL 抖动；空结果短缓存 | ⬜ 待排期 |
| **P3** | 熔断指数退避（120/300/900/1800s）；限速分组按接口名细化 | ⬜ 待排期 |
| **P4** | 收盘后预热（仅自选股 + 当日访问过的标的） | ⬜ 待排期 |

### P1 实施与原计划的差异

| 项 | 原计划 | 实际 | 原因 |
|---|---|---|---|
| L2 覆盖范围 | 全数据集 | 全数据集 | 一度按"分钟级 TTL 不值得一次往返"收窄到 `hist` / `hist_min`，后按实际需求放开；`_cache_set` 的 `ttl` 改为必填，漏传会直接 `TypeError` 而非静默不写 |
| 增量拉取 | 未规划 | 日K + 分时线均已实现 | 以 L1 过期快照为基线，从最后一条时间重拉并合并去重；快照缺失时退回全量 |
| 分布式锁 | Redis `SET NX` | 未实施 | `backend/Dockerfile` 的 uvicorn 未指定 `--workers`，单进程部署，进程内 `_single_flight` 已够。**扩副本时必须补上**（`RedisCache.try_lock` 已备好） |
| 日K TTL | 按交易日分档 | 统一 300s（`TTL_HIST_STOCK`） | 交易日历判定属 P2；当前先用固定值，5 分钟内盘中 K 线滞后可接受 |
| 分时线 TTL | 盘中 60s | 120s（`TTL_MIN` 由 600 改 120） | 兼顾实时性与请求量 |
| 分钟线按日分片 | 4.4 节原计划 | 未实施 | 单日 1 分钟线仅 240 行，分片复杂度大于收益 |

P0 与 P1 均已落地。P2 起为增强项，不阻塞当前使用。

---

## 10. 验收标准

1. 启动日志中不再出现 `stock_us_spot_em` / `stock_hk_spot_em` 相关调用。
2. 同一股票连续请求 `days=30` / `days=60` / `days=250` 日K，远端调用次数为 **1**（首次），其余走缓存。
3. 同一 uvicorn 进程内并发请求同一只股票日K，远端调用次数为 **1**（`_single_flight` 合并）；清空 L1 后再次请求仍为 1（Redis 命中）。
4. 停掉 Redis 进程后，全部接口仍可正常返回，日志仅有 warning，无 5xx。
5. `CACHE_BACKEND=memory` 时行为与接入 Redis 前一致，`get_redis_cache()` 返回 `None`。
6. `git grep "_throttle.wait"` 有命中；`AKSHARE_THROTTLE_MAX_WAIT` 有实际读取点。

---

## 11. 明确不做的事

- **不做全市场日K预热**。6000 只 × 1 次请求 = 必然封禁，与目标相反。
- **不引入二级缓存一致性协议**。L1 TTL 上限 60 s，容忍短暂不一致。
- **不改造为异步 Redis 客户端**。现有调用链是同步线程池模型，`redis-py` 同步客户端与之一致；混入 async 需要穿透整个 service 层，收益不匹配成本。
- **不做多数据源抽象层**。当前东财→腾讯→新浪的 if-else 已够用，抽象层属于过度设计。
- **不引入迁移框架**。删列只需一次性脚本 `scripts/drop_market_column.py`，为单次 schema 变更引入 alembic 属过度设计。

---

## 12. 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| Redis 不可用 | 缓存全失效，请求全打远端 | 自动降级 L1；`socket_timeout=0.2s` 保证不拖慢 |
| 日K `full` 首次 payload 大 | 首次请求慢、Redis 内存增长 | zlib 压缩；仅对实际请求过的股票写入，不预热全市场 |
| 交易日历接口本身被限流 | TTL 计算失败 | 缓存 24 h；失败时回退固定 TTL（盘中 300 s / 收盘后 6 h） |
| 多实例时钟偏差 | 跨零点失效判断错误 | 全部 TTL 使用 Redis 服务端 `EX`，不使用本地时间戳 |
| 港美功能下线影响存量用户 | 自选股列表出现不可用条目 | 保留数据不删除，读取时行情为空值显示，不做不可逆操作 |
