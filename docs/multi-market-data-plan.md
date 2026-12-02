# 港股 / 美股数据接入改造方案

## 1. 目标与范围

在不破坏现有 A 股主链路的前提下，新增**港股（HK）与美股（US）**的只读数据能力。

**首期（P0）范围：**

- 个股实时行情、历史日 K、分钟线、财务指标
- 前端「个股分析」页可输入港股 / 美股代码并完成全链路查询

**明确不在首期范围（避免过度设计）：**

- 港股 / 美股选股、智能选股、舆情、巴菲特评估（依赖语言模型与数据源差异较大）
- 自选股、模拟交易的多市场交易（列为 P1，作为可选项）
- 通用聊天工具 `structured_market_data` 的跨市场扩展（列为 P2）

## 2. 核心设计决策

### 2.1 引入市场维度

新增 `market ∈ {cn, hk, us}`，贯穿解析、服务、缓存三层。现有代码全部按 `cn` 处理，缺省行为不变。

### 2.2 代码标识规范（兼容存量）

| 市场 | 内部代码（存储 / URL / 缓存 key） | 数据源代码（传给 akshare） | 说明 |
|---|---|---|---|
| cn | `600519`（裸码，6 位数字） | `600519` | 完全兼容现有数据与路由 |
| hk | `hk00700` | `00700`（5 位数字） | 前缀 `hk`，东财接口不认 `hk` 前缀 |
| us | `usAAPL` | `AAPL` / `105.AAPL` | 前缀 `us`，ticker 大写 |

设计理由：

- cn 保持裸码，**存量 DB 数据、URL、正则、自选股唯一键全部零迁移**。
- hk / us 用前缀避免与 cn 6 位数字碰撞；`hk00700` 与 `600519` 在 `watchlist.user_id + code` 唯一键上天然互斥。
- `String(16)` 的 DB 列全部够用（`usBRK.B` 仅 6 字符）；P0 只读不落库，P1 标的实体表调整见「数据库调整说明」。

### 2.3 数据源策略：东财主 + 新浪兜底 + 独立限流池

港股 / 美股**不使用全市场快照接口**。东财 `stock_hk_spot_em` / `stock_us_spot_em` 与新浪 `stock_us_spot_sina` 都是全市场分页抓取（美股实测 40s 以上、新浪 900+ 页），单只股票查询的代价完全不可接受。改为**按标的**取数，并保持限流分组与 A 股 push2 隔离。

| 数据 | 主源 | 兜底 | 限流分组 |
|---|---|---|---|
| 港股行情 | `stock_hk_hist_sina` 最后两根日线推导 | — | `default` |
| 港股日 K | `stock_hk_hist_em` | `stock_hk_hist_sina` | `hk_push2` |
| 港股分钟 | `stock_hk_hist_min_em` | 降级返回错误（暂无新浪分钟兜底） | `hk_push2` |
| 港股财务 | `stock_hk_financial_indicator_em` | 妙想兜底 | `hk_datacenter` |
| 美股行情 | `stock_us_hist_sina` 最后两根日线推导 | — | `default` |
| 美股日 K | `stock_us_hist_sina` | — | `default` |
| 美股分钟 | `stock_us_hist_min_em`（105/106/107 内部码依次试探） | 降级返回错误 | `us_push2` |
| 美股财务 | `stock_financial_us_analysis_indicator_em` | 妙想兜底 | `us_datacenter` |

实测结论（akshare 1.20.73，本机）：

- 单标的行情（新浪日线推导）：美股冷启 4.5s、港股 0.8s，命中缓存 0ms；对比全市场快照 40s+。
- `stock_hk_financial_indicator_em("00700")`、`stock_financial_us_analysis_indicator_em("AAPL")` 正常返回。
- `stock_individual_spot_xq` 需要雪球 token，`stock_us_name_sina` 抓取过慢（>180s），均不可用；港股 / 美股名称改由**离线名称索引**提供（见 2.4）。
- 东财 push2 行情类接口当前 IP 易触发 `Push2RateLimitError`，故美股日 K 直接用新浪，不再依赖东财内部码映射。

### 2.4 港股 / 美股名称索引（离线预热）

名称唯一来源是东财全市场快照（`stock_hk_spot_em` / `stock_us_spot_em`），单次数十秒且极易限流，
因此 `market_name_index.py` 做成**离线索引**：

- 后台预热一次 → 落盘 `data/cache/market_names_{hk,us}.json`，默认 24h 有效；
- 请求路径（搜索、行情补名称、自选股列表）只读内存 / 磁盘，**不发起远端调用**；
- 抓取失败保留旧索引，并按 10 分钟退避重试，避免反复撞 `Push2RateLimitError`；
- 启动时在 `dashboard_warmup` 里串行预热（先港股后美股），不同时打 push2。

字段说明：港股快照的 `代码` 是 5 位纯码；美股快照的 `代码` 是 `105.AAPL` 形式，索引统一剥成纯 ticker。

### 2.5 新服务文件隔离

**不改 `akshare_service.py` 里的任何 A 股函数**。新增 `akshare_market_service.py` 复用其模块级基础设施（`_call` / `_records` / `_cache_get` / `_cache_set` / `_pick` / `_Throttle` / 熔断），把港股 / 美股接口的字段统一映射成现有前端认识的中文列名。

## 3. 代码解析规范

新增统一解析函数（建议放 `backend/app/services/market_code.py`）：

```python
@dataclass(frozen=True)
class MarketCode:
    market: str      # cn / hk / us
    symbol: str      # 传给 akshare 的代码
    storage_code: str  # 存储 / 缓存 key / 前端 URL 使用的代码
```

解析规则（顺序匹配）：

1. `(?i)^hk(\d{1,5})$` → `hk`，symbol 为数字部分，storage_code 为小写 `hk` + 数字
2. `(?i)^us([a-z0-9.\-]+)$` → `us`，symbol 为后缀（大写），storage_code 为小写 `us` + 后缀大写
3. `^\d{6}$` → `cn`，symbol / storage_code 均为原码
4. 纯字母或带 `.` 的字母数字串（如 `AAPL`、`BRK.B`、`105.AAPL`）→ 尝试 `us`，storage_code 加 `us` 前缀
5. 其余 → 交给现有 cn 逻辑，保持原行为

错误暴露：无法解析时抛 `AkshareError(kind="not_found")`，不静默吞掉。

## 4. 后端改动清单

### 4.1 新增 `backend/app/services/market_code.py`

- 上述 `parse_market_code()` 与 `MarketCode`。
- 纯函数，无副作用，便于单元测试。

### 4.2 新增 `backend/app/services/akshare_market_service.py`

模块级 docstring 说明「港股 / 美股 akshare 数据服务，字段统一映射为中文列名」。

函数（前缀区分市场）：

- `hk_spot_all() -> list[dict]` / `us_spot_all() -> list[dict]`
  - 东财 `_spot_em` 主源 + 新浪 `_spot_sina` 兜底 + 过期缓存
  - 沿用 `_single_flight` 与磁盘快照模式，首次全量拉取合并并发请求
- `hk_quote_row(symbol) -> dict` / `us_quote_row(symbol) -> dict`
- `hk_hist(symbol, start, end, adjust) -> list[dict]`
- `us_hist(symbol, start, end, adjust) -> list[dict]`
- `hk_hist_min(symbol, period, days) -> list[dict]`
- `us_hist_min(symbol, period, days) -> list[dict]`
- `hk_financial(symbol) -> dict` / `us_financial(symbol) -> dict`

字段映射目标（与 A 股前端契约一致）：

- 行情：`最新价`、`涨跌幅`、`涨跌额`、`今开`、`昨收`、`最高`、`最低`、`成交量`、`成交额`、`换手率`、`名称`、`代码`
- K 线：`日期`、`开盘`、`收盘`、`最高`、`最低`、`成交量`、`成交额`、`涨跌幅`、`涨跌额`、`换手率`
- 分钟线复用 K 线字段
- 财务：按 `indicator_service` / 财务卡片所需的指标名归一化，港股 / 美股接口字段差异大，需逐一实测后写映射表

美股代码特殊处理：

- 东财 `stock_us_hist_em` 要求 `105.AAPL` 形式的内部码。用 `us_spot_all()` 的 `代码` 列建立 `AAPL -> 105.AAPL` 映射；映射缺失时优先走新浪 `stock_us_hist_sina(symbol="AAPL")`（新浪直接认 ticker）。

### 4.3 复用 `akshare_service.py` 基础设施

`_call` / `_records` / `_cache_get` / `_cache_set` / `_pick` / `_single_flight` 目前是模块级私有函数，可由 `from app.services import akshare_service as _a` 直接调用。若嫌 `_` 前缀跨模块调用别扭，可新增薄封装公共函数（如 `call_market_source(...)`），但**不改既有函数行为**。

### 4.4 `akshare_service.py` 仅新增限流分组

在 `_GROUP_INTERVAL` 增加：

```python
"hk_push2": 2.0,
"us_push2": 2.0,
"hk_datacenter": 0.6,
"us_datacenter": 0.6,
```

其余（熔断、重试、缓存 TTL）自动按分组生效，无需改动 A 股逻辑。

### 4.5 `market_service.py` 入口分派

在 `get_stock_quote` / `get_stock_history` / `get_stock_minute` / `get_stock_indicators` / `get_stock_financial` 入口处：

```python
mc = parse_market_code(code)
if mc.market == "hk":
    ...  # 走 akshare_market_service
elif mc.market == "us":
    ...
else:
    ...  # 现有 A 股逻辑原样不动
```

- 分派放在最前面，A 股分支代码完全不动。
- `get_stock_profile` / `get_stock_holders` 首期不做跨市场（港股/美股对应接口在 P2 补）。

### 4.6 缓存

- **内存缓存**：`_cache_get(..., mc.storage_code, ...)`，`hk00700` / `usAAPL` 与 `600519` 天然不碰撞。
- **文件缓存**：`StockFileCache._stock_dir` 已做 `strip().upper()`，`HK00700` / `USAAPL` 作为目录名合法且不碰撞，**无需改**。

### 4.7 API 层

- `api/market.py`、`api/financial.py` 的路由与校验**不改**。
- 现有 `len(code) < 4` 校验对 `hk00700`（7 字符）、`usAAPL`（6 字符）均成立。
- code 语义从「6 位数字」扩展为「内部代码标识（含市场前缀）」，仅更新 docstring。

## 5. 前端改动清单

### 5.1 `StockAnalysis.vue`

- 搜索区新增「市场」下拉（auto / A股 / 港股 / 美股），placeholder 与说明文案明示三个市场。
- `handleSearch()` 改为两步：先解析并**展示确认卡片**（市场 + 代码 + 名称），点「确认分析」才跳转；避免输入即跳页。
- `resolveStockInput(input, market)` 解析规则：
  - 指定市场时按其规则拼接（港股补 `hk` 前缀、美股大写加 `us` 前缀、A股取 6 位数字）；
  - auto 模式：`hk` + 数字 → 港股；`us` + ticker → 美股；6 位数字 → A股；纯字母 → 美股；1~5 位数字 → 港股并左补 0。
- 名称搜索：`GET /api/v1/market/search?q=茅台&market=auto`（`market_service.search_stocks`）
  - A 股支持代码与名称，名称源优先用**已预热的全市场快照**（含代码/名称），快照不可用才回退 24h 代码表（冷启动翻 18 页约 30s）；
  - 港股 / 美股名称搜索走离线名称索引（见 2.4）：索引命中即按名称返回，未预热时退化为只按代码命中；
  - 输入既不是代码也搜不到时，前端提示未找到，并说明名称搜索依赖索引预热、可先直接输入代码。
- 路由 `/analysis/:code` 不变，code 直接传 `hk00700` / `usAAPL`。
- 热门股票列表补入腾讯控股（`hk00700`）与苹果（`usAAPL`），并在 `pickStockNameFromDict` 里做名称兜底。

### 5.2 自选股 / 模拟交易

- `watchlist_service._resolve_stock` 用 `parse_market_code` 解析并落 `market`；
  `_fetch_quote_map` / `_quote_map` 改为**按标的**逐个取行情（cn 走 A 股快照，hk/us 走单标的推导），不再拉全市场快照。
- DB 调整见「数据库调整说明」：标的实体表加 `market` 列与唯一约束，日志类表仅存带前缀 code、零改动。
- `Simulation.vue` 的 `stock_code.length < 6` 校验改为非空校验，允许 `hk00700` / `usAAPL`。

## 6. 分阶段落地

### P0（首期，只读行情 + 财务）

1. `market_code.py` + 单测（cn/hk/us 解析、边界）
2. `akshare_market_service.py`（港股 / 美股 行情 + 日 K + 分钟 + 财务）
3. `akshare_service.py` 增加 4 个限流分组
4. `market_service.py` 入口分派
5. 前端搜索解析 + 字典扩展
6. 验收：
   - `cd backend; python -m pytest -q` 维持 119 passed / 7 failed（既有失败不变）
   - 手工验证：`/market/quote/hk00700`、`/market/history/usAAPL`、`/market/minute/hk00700`、`/financial/indicators/usAAPL` 全链路可查
   - 验证 A 股 `600519` 行为无回归

### P1（自选股 / 模拟交易，可选）

- watchlist / simulation 市场感知，DB 零迁移。

### P2（按需）

- 港股 / 美股公司概况、十大股东、估值
- 通用聊天工具 `structured_market_data` 跨市场
- 舆情 / 数据分析 / 巴菲特跨市场

## 7. 数据库调整说明

| 表 | 是否调整 | 说明 |
|---|---|---|
| 只读链路（行情/财务） | 不调整 | 不落库，code 仅作缓存 key |
| watchlist_items | P1 建议加 `market` 列 | 标的实体 + 唯一约束 |
| simulation_positions / orders / trades | P1 建议加 `market` 列 | 交易实体 |
| conversation / history / analysis_run / quality / report 的 stock_code | 不调整 | 日志关联字段，存带前缀 code，String(16) 够用 |

标的实体表为什么要加 `market` 列：

- 自选股/持仓唯一约束目前是 `(user_id, code)`；code 带前缀虽能跑通，但 market 藏在字符串里，按市场筛选/统计都要应用层解析，且与存量裸码（隐含 cn）表示不一致。
- 更规范：`code` 存纯代码，`market` 显式，唯一约束升级为 `(user_id, market, code)`。

迁移注意（重要）：

- 项目没有 alembic，建表靠 `Base.metadata.create_all`，它只建新表、不给已有表加列。
- 加 `market` 列必须一次性执行 `ALTER TABLE ... ADD COLUMN market VARCHAR(8) NOT NULL DEFAULT 'cn'` + 重建唯一约束，并把存量数据回填 `market='cn'`。
- 若不想动存量表，P0/P1 可退一步：code 直接存带前缀标识（`hk00700`），零迁移，代价是 market 非显式列。

## 8. 风险与注意事项

- **东财 push2 限流**：港股 / 美股必须独立分组 + 熔断 + 新浪兜底；首次全量 spot 用 `_single_flight` + 磁盘快照，避免并发打爆。
- **美股 ticker 消歧**：`AAPL` 与港股名称缩写可能歧义，统一用 `us` 前缀显式消歧，不靠自动猜。
- **字段差异**：港股 / 美股各接口列名与 A 股不完全一致（尤其东财 spot 的「最新价」/「现价」），映射表需在实现时逐一实测，不能直接照抄 A 股别名。
- **美股东财内部码**：`105.AAPL` 的市场前缀（105=NASDAQ 等）依赖 spot 快照建立映射，映射缺失时走新浪，保证不因映射失败整块不可用。
- **分钟线兜底弱**：港股 / 美股暂无新浪分钟兜底，东财分钟线失败时直接报错并标注来源，不做静默降级。
