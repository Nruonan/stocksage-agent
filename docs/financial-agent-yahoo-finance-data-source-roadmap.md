# 金融 Agent 数据源与工具路线：Yahoo Finance 方案

## 目标与边界

本文整理通用金融 Agent 在 `executor` 阶段可扩展的数据源路线与工具分类，目标是在不引入 Tushare、AKShare 等数据包的前提下，优先使用 Yahoo Finance-compatible 数据入口构建可验证、可追踪、可回退的 evidence pipeline。

核心目标：

- 将数据获取拆成稳定的小工具，而不是继续扩大单个大工具。
- 每个工具输出统一 evidence schema，供 `Evidence Merger`、`advisor` 和 `Final LLM` 消费。
- 明确 Yahoo Finance 数据的授权、稳定性和覆盖边界。
- 保留当前 `mx_data`、`mx_search`、`tavily_search` 作为可选旧链路或兜底，不在第一阶段新增 Tushare、AKShare。

重要边界：

- Yahoo Finance 没有面向项目方承诺稳定性的官方开放金融数据 API。本文中的 “Yahoo Finance API” 指 Yahoo Finance-compatible adapter，即通过 `yfinance` 或 Yahoo Finance 页面背后的公开网络 endpoint 获取数据。
- Yahoo Finance 数据适合美股、ETF、指数、外汇、加密货币及部分全球市场标的；A 股覆盖可能存在延迟、字段缺失和代码后缀映射问题。
- 金融数据只作为投资分析证据，不生成确定性收益承诺，不构成投资建议。

## 数据源路线

### 路线 A：Yahoo Finance-compatible Adapter（推荐主线）

目的：以一个统一 adapter 封装 Yahoo Finance 数据，向上暴露结构化工具。

关键改动：

- 新增 `YahooFinanceDataSource` 适配层。
- 内部可先用 `yfinance`，后续按需补充直接 HTTP endpoint。
- 对外只暴露项目内标准工具，例如 `market_quote`、`financial_statement`、`valuation_metrics`。

优点：

- Python 生态成熟，接入成本低。
- 美股、ETF、指数、外汇、加密货币覆盖较好。
- 容易封装成统一 evidence。

缺点：

- 非官方稳定 API，存在 endpoint 变化、频率限制、字段缺失风险。
- A 股与港股代码需要 suffix 映射，且数据完整性需要实测。
- 财报、估值、分析师数据字段随标的变化较大。

估时：短到中。

### 路线 B：Yahoo HTTP Endpoint 兜底

目的：当 `yfinance` 包装不满足字段或性能要求时，直接访问 Yahoo Finance 页面背后的 endpoint。

可用方向：

- `chart`：价格、成交量、时间序列。
- `search`：symbol 搜索与标的解析。
- `quoteSummary`：财务、估值、公司概况等模块化数据。

优点：

- 少一层库封装，便于精确控制请求字段。
- 可针对高频字段做轻量请求。

缺点：

- endpoint 属于非正式接口，兼容性风险更高。
- 部分接口可能需要 cookie、crumb 或额外 header。
- 必须加缓存、限流、错误降级。

估时：中。

### 路线 C：当前项目旧数据源兜底

目的：保留现有东方财富妙想与联网搜索链路，作为过渡和补充。

使用策略：

- Yahoo Finance 支持的标的优先走 Yahoo adapter。
- A 股场景如果 Yahoo 数据缺失，可回退当前 `mx_data` / `mx_search`。
- 宏观、政策、跨市场最新信息继续走 `tavily_search`。

优点：

- 不破坏当前项目能力。
- Yahoo 对 A 股覆盖不足时仍可回答。

缺点：

- 多源字段可能不一致，需要 evidence 中明确 `source`、`as_of`、`confidence` 和 `gaps`。

估时：短。

## 工具分类路线

### 1. Entity 工具

#### `symbol_resolver`

职责：把用户输入的股票名、ticker、指数名、ETF 名解析为 Yahoo Finance symbol。

输入：

```json
{
  "query": "Apple",
  "market_hint": "US"
}
```

输出：

```json
{
  "symbol": "AAPL",
  "name": "Apple Inc.",
  "exchange": "NMS",
  "quote_type": "EQUITY",
  "confidence": 0.95,
  "source": "yahoo_search"
}
```

触发场景：

- 用户只说公司名，没有 ticker。
- 用户输入中文别名或模糊标的。
- 用户输入指数、ETF、币种等非股票实体。

注意：

- 对 A 股需要映射 suffix，例如上交所常见 `.SS`，深交所常见 `.SZ`。
- 多候选且置信度不足时必须让用户确认。

### 2. Market Data 工具

#### `market_quote`

职责：获取最新价格、涨跌幅、成交量、市值、交易所、币种、交易时区。

Yahoo 来源：

- `Ticker.fast_info` 或 quote endpoint。
- `chart` endpoint 的 `meta` 与最近一根 K 线。

适合问题：

- “AAPL 今天涨跌怎么样？”
- “纳指现在什么位置？”
- “这只 ETF 最近成交活跃吗？”

输出 evidence category：`market_data`。

#### `historical_price`

职责：获取历史 K 线，用于趋势、波动率、回撤、技术指标计算。

Yahoo 来源：

- `Ticker.history(period, interval)`。
- `chart` endpoint。

参数建议：

```json
{
  "symbol": "AAPL",
  "period": "6mo",
  "interval": "1d",
  "adjusted": true
}
```

边界：

- 日内数据通常限制更严格。
- 返回数据需要检查是否为空、是否停牌、是否时区错位。

### 3. Fundamental 工具

#### `company_profile`

职责：获取公司简介、行业、板块、员工数、官网、国家、交易所、业务摘要。

Yahoo 来源：

- `Ticker.info` 中 profile 相关字段。
- `quoteSummary` 的 `assetProfile`。

适合问题：

- “这家公司主要做什么？”
- “它属于哪个行业？”
- “业务结构大概是什么？”

输出 evidence category：`company_profile`。

#### `financial_statement`

职责：获取利润表、资产负债表、现金流量表的年度和季度数据。

Yahoo 来源：

- `Ticker.financials`
- `Ticker.balance_sheet`
- `Ticker.cashflow`
- quarterly variants

适合问题：

- “营收和利润趋势怎么样？”
- “现金流好不好？”
- “负债压力大吗？”

输出 evidence category：`financial_data`。

注意：

- 字段名称可能是英文原始科目，需要建立内部字段映射表。
- 不同市场、不同类型资产可能没有完整财务表。

### 4. Valuation 工具

#### `valuation_metrics`

职责：获取 PE、forward PE、PB、PS、EV/EBITDA、dividend yield、market cap 等估值指标。

Yahoo 来源：

- `Ticker.info`
- `quoteSummary` 的 `summaryDetail`、`defaultKeyStatistics`、`financialData`

适合问题：

- “现在贵不贵？”
- “PE 和 PB 在什么水平？”
- “股息率怎么样？”

输出 evidence category：`valuation`。

边界：

- Yahoo 的估值字段可能缺失或单位不一致。
- 历史分位不是 Yahoo 直接提供，需要结合 `historical_price` 和历史 EPS/BVPS 自行计算，第一阶段不做。

### 5. Ownership 与 Analyst 工具

#### `analyst_estimates`

职责：获取分析师预期、目标价、评级倾向、盈利预测。

Yahoo 来源：

- `Ticker.recommendations`
- `Ticker.earnings_estimate`
- `quoteSummary` analyst 相关模块

适合问题：

- “机构怎么看？”
- “目标价有没有变化？”
- “盈利预期是在上修还是下修？”

输出 evidence category：`analyst_view`。

边界：

- 数据不一定覆盖所有标的。
- 评级不是买卖建议，Final LLM 必须解释其局限性。

#### `ownership_snapshot`

职责：获取机构持仓、内部人持股、主要持有人信息。

Yahoo 来源：

- `Ticker.institutional_holders`
- `Ticker.major_holders`
- `Ticker.insider_transactions`

适合问题：

- “机构持仓多不多？”
- “内部人有没有卖出？”
- “股权结构稳定吗？”

输出 evidence category：`ownership`。

### 6. Event 与 Calendar 工具

#### `earnings_calendar`

职责：获取财报披露日期、最近 earnings date、EPS estimate、历史 earnings。

Yahoo 来源：

- `Ticker.calendar`
- earnings 相关模块

适合问题：

- “什么时候出财报？”
- “财报前风险大吗？”
- “下次业绩会是什么时候？”

输出 evidence category：`calendar`。

#### `corporate_actions`

职责：获取分红、拆股等公司行为。

Yahoo 来源：

- `Ticker.dividends`
- `Ticker.splits`
- `Ticker.actions`

适合问题：

- “最近有没有分红？”
- “拆股影响怎么看？”

输出 evidence category：`corporate_actions`。

### 7. News 与 Web 工具

#### `yahoo_news`

职责：获取 Yahoo Finance 关联新闻标题、来源、发布时间、链接。

Yahoo 来源：

- `Ticker.news`

适合问题：

- “最近有什么新闻？”
- “为什么今天大涨？”
- “有没有负面消息？”

输出 evidence category：`news`。

边界：

- 新闻正文可能不完整，通常只适合标题和摘要级证据。
- 中文 A 股新闻覆盖不如本地数据源。

#### `macro_policy_search`

职责：获取宏观、政策、跨市场信息。

来源：

- 继续使用当前 `tavily_search`。

原因：

- Yahoo Finance 更适合证券数据，不适合作为政策、监管、宏观事件的唯一来源。

## Executor 推荐分层

```text
Bootstrap:
  current_time

Entity:
  symbol_resolver

Evidence:
  market_quote
  historical_price
  company_profile
  financial_statement
  valuation_metrics
  analyst_estimates
  ownership_snapshot
  earnings_calendar
  corporate_actions
  yahoo_news
  macro_policy_search

Evidence Processing:
  evidence_merger
  data_quality_check
  risk_event_detector

Reasoning:
  sentiment
  advisor
  buffett
  suitability_checker
```

执行原则：

- `symbol_resolver` 先于所有依赖 symbol 的工具。
- `market_quote`、`valuation_metrics`、`financial_statement`、`yahoo_news` 无互相依赖时可以并行。
- `risk_event_detector` 不直接查数据，只消费 `news`、`calendar`、`financial_data`、`ownership` evidence。
- `advisor` 和 `Final LLM` 只消费 evidence 和 gaps，不直接调用 Yahoo。

示例执行链路：

```text
User: AAPL 现在贵不贵，最近还能买吗？

current_time
  -> symbol_resolver
  -> market_quote + valuation_metrics + financial_statement + yahoo_news + analyst_estimates 并行
  -> evidence_merger
  -> risk_event_detector
  -> advisor
  -> final_llm
```

## 统一 Evidence Schema

所有 Yahoo 工具应输出统一结构，避免 Final LLM 直接阅读未清洗原始 JSON。

```json
{
  "source": "yahoo_finance",
  "tool": "market_quote",
  "category": "market_data",
  "entity": {
    "symbol": "AAPL",
    "name": "Apple Inc.",
    "exchange": "NMS",
    "quote_type": "EQUITY"
  },
  "as_of": "2026-06-07",
  "fetched_at": "2026-06-07T12:00:00+08:00",
  "currency": "USD",
  "summary": "AAPL 最新价格、涨跌幅、成交量和交易所信息。",
  "metrics": {
    "regular_market_price": 203.92,
    "regular_market_change_percent": 1.2,
    "market_cap": 3100000000000
  },
  "raw_ref": {
    "provider": "yahoo_finance",
    "endpoint": "chart",
    "symbol": "AAPL"
  },
  "confidence": 0.8,
  "gaps": []
}
```

字段要求：

- `source`：数据源名称。
- `tool`：项目内工具名。
- `category`：证据类别。
- `entity`：标准化标的信息。
- `as_of`：数据时点，行情与财务必须填写。
- `fetched_at`：系统拉取时间。
- `metrics`：结构化核心字段。
- `raw_ref`：可追溯来源，不保存过大的原始响应。
- `confidence`：基于字段完整性、时效性和来源稳定性计算。
- `gaps`：字段缺失、接口失败、时效性不足等问题。

## 数据质量与回退策略

| 场景 | 处理 |
| --- | --- |
| symbol 无法解析 | 返回候选或要求用户补充 ticker |
| 多个 symbol 候选 | 让用户确认具体市场和标的 |
| Yahoo 返回空数据 | 写入 gaps，并尝试旧链路或联网搜索 |
| 财务字段缺失 | 降低 confidence，不让 LLM 编造 |
| 行情时区不明确 | 使用 `current_time` 和 Yahoo `timezone` 标注 |
| 数据源冲突 | evidence 中并列展示，Final LLM 必须说明分歧 |
| 频率限制或请求失败 | 使用缓存数据，并标注 `from_cache=true` 与缓存时间 |
| 新闻只有标题无正文 | 只作为弱证据，不输出强结论 |

缓存建议：

- `market_quote`：30 到 120 秒 TTL。
- `historical_price`：日线 1 天 TTL，日内 1 到 5 分钟 TTL。
- `financial_statement`：1 天到 7 天 TTL。
- `company_profile`：7 天到 30 天 TTL。
- `news`：5 到 30 分钟 TTL。

## 最小实现阶段

### Phase 1：Yahoo Adapter 与基础工具

范围：

- `symbol_resolver`
- `market_quote`
- `historical_price`
- `company_profile`
- `valuation_metrics`

目标：

- 支持用户查询美股、ETF、指数的行情、估值、公司基础信息。
- 输出统一 evidence。
- 保留旧 `mx_data` 作为 A 股或失败兜底。

验收：

- `AAPL 当前价格是多少？` 能返回价格、币种、交易所、时间。
- `Apple 现在贵不贵？` 能先解析 symbol，再获取估值。
- `SPY 最近一个月走势如何？` 能获取历史价格并给出回撤/涨跌摘要。

### Phase 2：财务、新闻、事件

范围：

- `financial_statement`
- `yahoo_news`
- `earnings_calendar`
- `corporate_actions`

目标：

- 支持基本面趋势、近期新闻、财报日期和公司行为。
- 为 `risk_event_detector` 提供输入。

验收：

- `AAPL 营收和利润趋势怎么样？` 能返回年度或季度财务摘要。
- `AAPL 最近有什么新闻？` 能返回新闻来源、标题、时间。
- `AAPL 下次财报什么时候？` 能返回 calendar evidence 或明确缺口。

### Phase 3：分析师、持有人、风险处理

范围：

- `analyst_estimates`
- `ownership_snapshot`
- `risk_event_detector`
- `data_quality_check`

目标：

- 增强“机构怎么看”“有没有风险事件”“数据够不够可靠”等投研场景。

验收：

- `AAPL 机构怎么看？` 能返回评级、目标价或明确无数据。
- `AAPL 最近有没有风险？` 能基于新闻、财报日、持有人变化输出风险摘要。
- 多工具结果不一致时，Final LLM 明确说明冲突来源。

## 不纳入范围

第一阶段不做：

- Tushare、AKShare 或其他本地 A 股数据包接入。
- 真实交易接口。
- 高频行情。
- 付费机构级数据服务。
- 完整历史估值分位计算。
- 将 Yahoo 原始大 JSON 直接塞给 Final LLM。

## 来源与二次验证

外部信息核对日期：2026-06-07。

来源：

- yfinance PyPI：`https://pypi.org/project/yfinance/`，用于确认当前 Python 包与版本信息。2026-06-07 通过 PyPI JSON 二次验证，当前版本为 `1.4.1`，摘要为 `Download market data from Yahoo! Finance API`。
- yfinance legal/disclaimer 文档：`https://ericpien.github.io/yfinance/getting_started/legal.html`，用于确认其非 Yahoo 官方关联库、个人使用边界。
- Yahoo Finance chart endpoint 二次验证：`https://query1.finance.yahoo.com/v8/finance/chart/AAPL?range=1d&interval=1d`。
- Yahoo Finance search endpoint 二次验证：`https://query1.finance.yahoo.com/v1/finance/search?q=AAPL&quotesCount=3&newsCount=0`。

二次验证结果：

- `chart` endpoint 在 2026-06-07 可返回 `AAPL` 的 `symbol`、`currency=USD`、`exchangeName=NMS`、`timezone=EDT` 和 timestamp。
- `search` endpoint 在 2026-06-07 可返回 `AAPL`、`AAPL.MX`、`AAPL.TO` 等候选。

结论：

- Yahoo Finance-compatible 路线当前可用，但必须按非官方、不保证稳定的外部数据源处理。
- 实现时必须有缓存、限流、字段缺失处理、source metadata 和 fallback。


必须修改：

   文件/模块           修改点                                                                                   原因                                                                                   
  ━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
   backend/            增加 yfinance                                                                            Yahoo Finance-compatible 主线需要依赖
   requirements.txt
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   .env.example        增加 Yahoo 配置，如 YAHOO_FINANCE_ENABLED、YAHOO_FINANCE_CACHE_TTL_SECONDS、             虽然 Yahoo 不一定要 API key，但需要开关、TTL、超时
                       YAHOO_FINANCE_TIMEOUT
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   backend/app/        增加 Yahoo 相关 settings                                                                 供工具层统一读取配置
   config.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             新增 Yahoo 工具适配器                                                                    封装 symbol_resolver、market_quote、historical_price 等
   langchain_runtim
   e/tools/
   yahoo_finance.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             注册 Yahoo 工具描述                                                                      让工具具备能力声明、可用性检查、fallback 文案
   langchain_runtim
   e/
   tool_registry.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             从 A 股 StockEntity 扩展为通用 MarketEntity / SymbolEntity                               当前只识别 6 位 A 股代码，不适合 AAPL、SPY、^GSPC
   langchain_runtim
   e/general_chat/
   entities.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             扩展 planner decision 字段或 topic 类型                                                  需要识别 quote、history、profile、valuation、financial、news、calendar
   langchain_runtim
   e/general_chat/
   planner.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             修改 Planner Prompt                                                                      当前 prompt 强绑定“6 位 A 股代码”，需要支持 ticker / ETF / index / global market
   langchain_runtim
   e/general_chat/
   prompts.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             把 planner 结果归一化到 Yahoo 工具步骤                                                   例如 needs_market_data -> market_quote，needs_financial_data -> financial_statement +
   langchain_runtim                                                                                             valuation_metrics
   e/general_chat/
   tool_plan.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             增加工具类别、并行批次、advisor evidence 输入范围                                        当前只并行 mx_data、mx_search、tavily_search
   langchain_runtim
   e/general_chat/
   executor.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             注入 Yahoo 工具函数                                                                      当前只传了 current_time、mx_data、mx_search、tavily_search、advisor、buffett
   langchain_runtim
   e/general_chat/
   pipeline.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   agents/             扩展 evidence schema                                                                     文档要求 entity、as_of、fetched_at、metrics、raw_ref 等结构化字段
   langchain_runtim
   e/general_chat/
   evidence.py
  ──────────────────  ───────────────────────────────────────────────────────────────────────────────────────  ────────────────────────────────────────────────────────────────────────────────────────
   backend/tests/      增加/调整测试                                                                            当前测试断言仍是 mx_data / A 股工具计划
   test_langchain_r
   untime.py

  建议修改

   文件/模块                                             修改点                                           原因                                                                                         
  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
   agents/langchain_runtime/general_chat/sentiment.py    允许消费 yahoo_news evidence                     否则新闻工具接入后舆情节点用不上
  ────────────────────────────────────────────────────  ───────────────────────────────────────────────  ──────────────────────────────────────────────────────────────────────
   agents/langchain_runtime/coordinator.py               更新 v1 legacy prompt / tool registry context    如果保留 GENERAL_CHAT_PIPELINE=v1 回滚链路，最好也说明 Yahoo 不在 v1
  ────────────────────────────────────────────────────  ───────────────────────────────────────────────  ──────────────────────────────────────────────────────────────────────
   docs/general-chat-agent-pipeline-design.md            同步补充 Yahoo 工具路线摘要                      避免两份设计文档冲突
  ────────────────────────────────────────────────────  ───────────────────────────────────────────────  ──────────────────────────────────────────────────────────────────────
   README.md                                             更新金融数据说明                                 当前 README 只写东方财富妙想 API
  ────────────────────────────────────────────────────  ───────────────────────────────────────────────  ──────────────────────────────────────────────────────────────────────
   DEPLOY.md                                             更新部署依赖与环境变量                           部署时需要安装 yfinance 并了解 Yahoo 开关

  可选修改

   文件/模块                                    修改点                                   原因                                                                                                          
  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
   backend/app/services/*                       暂时不用改                               Yahoo 工具先只服务 Agent pipeline，不影响现有行情/财务页面
  ───────────────────────────────────────────  ───────────────────────────────────────  ────────────────────────────────────────────────────────────
   backend/app/api/chat.py                      通常不用改                               请求体已有 selected_tools 和通用聊天入口
  ───────────────────────────────────────────  ───────────────────────────────────────  ────────────────────────────────────────────────────────────
   frontend/src/components/ChatAssistant.vue    只有想让用户手动选择 Yahoo 工具时才改    自动规划工具不需要前端变化
  ───────────────────────────────────────────  ───────────────────────────────────────  ────────────────────────────────────────────────────────────
   frontend/src/views/GeneralChat.vue           不需要                                   通用聊天 endpoint 不变

  最小实现路径可以控制在这些文件内：

  backend/requirements.txt
  .env.example
  backend/app/config.py
  agents/langchain_runtime/tools/yahoo_finance.py
  agents/langchain_runtime/tool_registry.py
  agents/langchain_runtime/general_chat/entities.py
  agents/langchain_runtime/general_chat/planner.py
  agents/langchain_runtime/general_chat/prompts.py
  agents/langchain_runtime/general_chat/tool_plan.py
  agents/langchain_runtime/general_chat/executor.py
  agents/langchain_runtime/general_chat/pipeline.py
  agents/langchain_runtime/general_chat/evidence.py
  backend/tests/test_langchain_runtime.py