# 数据质量闭环系统优化方案

## 背景

当前项目已经有基础的数据质量检查能力，主要体现在 `backend/app/services/quality_service.py`：

- 行情、财务、公司概况、股东、指数、板块返回前会附加 `quality` 字段。
- 资讯和个股舆情返回前会附加 `quality` 字段。
- 文件缓存可以通过质量快照接口汇总当前缓存质量。
- 前端股票分析页和 AI 分析面板会展示简短质量提示。

但这套能力目前偏轻量，主要问题是：质量检查结果只在单次响应中展示，没有沉淀、没有趋势、没有告警，也没有稳定反向影响 AI 分析和数据使用策略。因此它更像提示字段，而不是数据可信度基础设施。

本文目标是把“数据质量检查”升级为“数据质量闭环系统”，让质量结果能被记录、聚合、追踪、展示，并反向影响 AI 结论和风险提醒。

## 目标

### 核心目标

- 持久化记录每次关键数据质量检查结果。
- 按股票、数据类型、数据源聚合质量趋势和问题。
- 对低质量、过期、空数据、降级缓存等情况形成可查询问题列表。
- 让前端明确展示“哪些数据不可信、为什么不可信、建议怎么处理”。
- 让 AI 分析明确引用数据质量摘要，避免把缺失、过期或降级数据当作可靠事实。

### 非目标

- 不在第一期实现复杂推送系统。
- 不在第一期实现机器学习质量评分。
- 不阻断现有行情、财务、资讯接口的正常返回。
- 不把质量规则做成过度复杂的配置平台。

## 当前实现基线

| 层级 | 当前位置 | 当前能力 | 主要不足 |
| --- | --- | --- | --- |
| 质量检查服务 | `backend/app/services/quality_service.py` | 规则扣分、warnings、missing_fields、staleness | 只返回当前结果，不保存历史 |
| 行情/财务接入 | `backend/app/services/market_service.py` | 返回前附加 financial quality | 不影响数据使用策略 |
| 资讯接入 | `backend/app/services/news_service.py` | 返回前附加 news quality | 不区分长期失败和单次失败 |
| 质量 API | `backend/app/api/quality.py` | 查询某股票文件缓存质量快照 | 只看当前缓存，不看历史趋势 |
| 缓存 API | `backend/app/api/cache_api.py` | 返回缓存项质量 | 没有全局问题聚合 |
| 前端展示 | `StockAnalysis.vue`、`AIAnalysisPanel.vue` | 简短质量提醒 | 用户很难定位具体问题和影响 |
| Agent 证据质量 | `agents/langchain_runtime/general_chat/evidence.py` | evidence quality 文本标注 | 与后端数据质量结果尚未统一 |

## 总体架构

建议采用四层设计：

```text
数据服务层
  market_service / news_service / cache_api
        |
        v
质量检查层
  quality_service.assess_*
        |
        v
质量记录层
  quality_check_results
  quality_record_service
        |
        v
质量聚合层
  quality summary / issues / trends API
        |
        v
消费层
  前端数据健康视图
  AI 分析上下文
  自选股风险提醒
```

关键原则：

- 质量记录失败不能影响主业务接口。
- 质量检查结果要同时支持“当前响应消费”和“历史聚合消费”。
- 低质量数据不一定阻断业务，但必须影响展示、提示和 AI 结论措辞。
- 所有质量问题都要能追溯到数据源、数据类型、股票代码和检查时间。

## 数据模型建议

新增表：`quality_check_results`

| 字段 | 类型建议 | 说明 |
| --- | --- | --- |
| `id` | bigint / uuid | 主键 |
| `stock_code` | varchar(16), nullable | 股票代码，市场级数据可为空 |
| `identifier` | varchar(128), nullable | 查询标识，如股票代码、指数名、搜索 query |
| `data_type` | varchar(32) | `quote`、`financial`、`profile`、`holders`、`sentiment`、`news`、`cache`、`index`、`sector` |
| `source` | varchar(64) | `mx_data`、`mx_search`、`stock_file_cache` |
| `quality_score` | integer | 0 到 100 |
| `quality_level` | varchar(16) | `high`、`medium`、`low` |
| `status` | varchar(16) | `usable`、`degraded`、`unusable` |
| `action` | varchar(32) | `use`、`warn`、`fallback`、`block` |
| `warnings` | json/text | 质量告警列表 |
| `missing_fields` | json/text | 缺失字段列表 |
| `staleness` | json/text | 时效信息，如 `fresh`、`cached`、`stale`、`age_hours` |
| `meta` | json/text | 数据源元信息，如 `from_cache`、`quota_exhausted`、`cache_ttl_seconds` |
| `created_at` | datetime | 检查记录创建时间 |

索引建议：

- `(stock_code, created_at)`
- `(data_type, created_at)`
- `(source, created_at)`
- `(quality_level, created_at)`
- `(status, created_at)`

## 状态与动作定义

建议在现有 `quality_score` 之外新增两个面向业务消费的字段。

### `status`

| status | 含义 | 示例 |
| --- | --- | --- |
| `usable` | 数据可正常使用 | 行情成功、表格完整、缓存新鲜 |
| `degraded` | 数据可用但需要提示 | 使用缓存、字段缺失、资讯缺少部分链接 |
| `unusable` | 数据不应作为事实依据 | 数据源失败、空表、缓存不存在、关键字段缺失 |

### `action`

| action | 消费建议 | 示例 |
| --- | --- | --- |
| `use` | 正常使用 | 高质量数据 |
| `warn` | 使用但展示提醒 | 数据来自缓存、部分字段缺失 |
| `fallback` | 优先尝试备用路径 | 妙想额度耗尽、接口失败但有旧缓存 |
| `block` | 不应生成强结论 | 空表、无有效资讯、缓存不可读 |

## 后端服务设计

### 1. 增强质量检查输出

在 `quality_service.py` 中保留现有字段，同时新增：

- `status`
- `action`
- `severity`
- `issue_codes`

示例 issue code：

- `DATA_SOURCE_FAILED`
- `EMPTY_TABLES`
- `MISSING_REQUIRED_FIELD`
- `CACHE_STALE`
- `CACHE_MISSING`
- `QUOTA_EXHAUSTED_FALLBACK`
- `NEWS_ITEMS_EMPTY`
- `NEWS_MISSING_DATE`

这样前端和 AI 不需要解析中文 warning 文本，也能稳定消费质量问题。

### 2. 新增质量记录服务

新增 `backend/app/services/quality_record_service.py`，职责：

- `record_quality_check(result, payload_meta)`：保存单条质量检查结果。
- `record_quality_check_safe(...)`：捕获异常，确保写入失败不影响主业务。
- `list_quality_issues(...)`：查询低质量问题。
- `get_stock_quality_trend(stock_code, days)`：查询股票质量趋势。
- `get_quality_summary(...)`：聚合全局质量概览。

主业务服务中使用 safe 写入，避免数据库问题拖垮行情和资讯接口。

### 3. 接入点

建议先接入这些位置：

- `market_service.get_stock_quote`
- `market_service.get_stock_financial`
- `market_service.get_stock_profile`
- `market_service.get_stock_holders`
- `news_service.search_news`
- `news_service.analyze_sentiment`
- `cache_api.get_stock_cache_info`
- `quality_service.get_stock_quality_snapshot`

第一期只记录关键入口，不必记录所有内部查询，避免重复数据过多。

## API 设计建议

### 获取股票质量快照

```text
GET /api/v1/quality/stock/{code}
```

返回当前缓存和最近检查记录的综合结果：

- `overall_score`
- `overall_level`
- `worst_status`
- `warnings`
- `checks`
- `latest_checked_at`

### 获取质量问题列表

```text
GET /api/v1/quality/issues
```

查询参数：

- `stock_code`
- `data_type`
- `source`
- `status`
- `level`
- `days`
- `limit`

用于前端展示“最近数据健康问题”。

### 获取股票质量趋势

```text
GET /api/v1/quality/trends/{code}
```

返回某只股票最近 N 天按数据类型聚合的质量趋势。

### 获取全局质量摘要

```text
GET /api/v1/quality/summary
```

返回：

- 最近 24 小时检查次数。
- 低质量记录数量。
- 最常见问题。
- 失败最多的数据类型。
- 使用降级缓存次数。
- 平均质量分。

## 前端设计建议

### 股票分析页

在股票分析页增加“数据健康”区域，展示：

- 当前整体质量分。
- 行情、财务、概况、股东、舆情各自状态。
- 最近质量问题。
- 最严重 warning。
- 检查时间和缓存时效。

展示原则：

- `usable`：弱提示或不展示。
- `degraded`：黄色提醒，说明数据仍可参考但要谨慎。
- `unusable`：红色提醒，说明该类数据不可作为结论依据。

### AI 分析面板

AI 分析前展示质量摘要：

- 哪些数据会被用于分析。
- 哪些数据质量不足。
- 哪些数据缺失或过期。

当存在 `unusable` 数据时，按钮仍可点击，但文案应提示“报告将缺少某类数据支撑”。

### 数据健康入口

可在缓存页或系统页增加一个轻量入口：

- 最近低质量问题。
- 低质量股票排行。
- 数据源失败统计。
- 缓存 stale 统计。

第一期建议只做问题列表，不做复杂图表。

## AI 消费设计

AI 分析不能只拿业务数据，还需要拿质量摘要。

建议在 `analysis_service.py` 或 Agent executor 阶段注入：

```text
数据质量摘要：
- quote: usable, score=92
- financial: degraded, score=72, warnings=[当前使用缓存数据]
- sentiment: unusable, score=30, warnings=[未返回有效资讯条目]

约束：
- 不得把 unusable 数据作为事实依据。
- 对 degraded 数据必须说明局限性。
- 若资讯为空，只能说“未取得有效资讯”，不能推断“没有负面消息”。
```

这样质量系统会直接影响 AI 输出质量，避免“脏数据 + 自信结论”。

## 告警与自动修复方向

第一期只记录和展示问题，第二期再加入告警。

可触发告警的条件：

- `quality_score < 60`
- `status = unusable`
- 缓存超过 24 或 48 小时。
- 连续 N 次 `success=false`。
- 连续 N 次空表。
- 妙想额度耗尽且没有可用缓存。
- 新闻、研报或公告长期为空。

自动修复建议：

- 尝试刷新缓存。
- 切换备用数据源。
- 降低 AI 结论强度。
- 标记当前股票数据暂不可用。
- 提醒用户检查 `MX_APIKEY` 或额度。

## 分期实施计划

### 一期：闭环最小可用

目标：让质量检查结果可沉淀、可查询、可展示。

任务：

- 增强 `quality_service.py` 输出 `status/action/issue_codes`。
- 新增 `quality_check_results` 模型。
- 新增 `quality_record_service.py`。
- 行情、财务、资讯入口写入质量记录。
- 扩展 `/quality/stock/{code}`，结合最近记录和缓存快照。
- 新增 `/quality/issues`。
- 前端展示最近质量问题列表。

验收：

- 数据库能查到质量检查历史。
- 前端能看到某股票的具体低质量原因。
- 主业务接口不因质量记录失败而失败。

### 二期：趋势与 AI 强消费

目标：让质量记录影响 AI 分析和复盘。

任务：

- 新增 `/quality/trends/{code}`。
- 新增 `/quality/summary`。
- AI 分析上下文注入质量摘要。
- AI 输出对 degraded/unusable 数据给出明确限制说明。
- 前端展示质量趋势或最近健康摘要。

验收：

- AI 报告能说明数据缺失、过期或降级情况。
- 股票质量趋势可以按数据类型查看。
- 全局质量摘要能反映近期数据源健康状况。

### 三期：告警与预警联动

目标：把质量问题纳入风险提醒体系。

任务：

- 定义质量告警规则。
- 与自选股、用户偏好、仪表盘提醒联动。
- 对长期 stale、长期空表、连续失败的数据生成提醒。
- 支持用户按股票查看未解决质量问题。

验收：

- 自选股中存在低质量数据时能主动提示。
- 连续失败或长期过期能形成可追踪问题。
- 用户能区分投资风险和数据质量风险。

## 验收标准

整体功能完成后，应满足以下标准：

- 查询一只没有缓存的股票，质量 API 能返回明确的低质量原因。
- 查询一只有过期缓存的股票，能看到 `stale`、`age_hours` 和 warning。
- 妙想额度耗尽并使用降级缓存时，质量记录能反映 `quota_exhausted`。
- 前端能看到“财务数据缺失”“缓存过期”“资讯为空”等具体提示。
- AI 报告能明确说明哪些数据质量不足。
- 数据库里能查到历史质量检查记录。
- 质量记录写入失败时，行情、财务、资讯接口仍然正常返回。

## 风险与控制

| 风险 | 表现 | 控制方式 |
| --- | --- | --- |
| 写入频率过高 | 查询越多，质量记录越多 | 只记录关键入口，后续做采样或按 query 去重 |
| 误报过多 | 用户被 warning 干扰 | 使用 `status/action/issue_codes` 分级展示 |
| 规则过硬 | 可用数据被误判不可用 | 第一期不阻断，只提示和记录 |
| 数据库异常影响主链路 | 质量记录写入失败导致接口失败 | 使用 safe record，吞掉记录失败异常并记录日志 |
| 前端信息过载 | 用户看不懂质量详情 | 默认显示摘要，详情折叠 |
| AI 过度保守 | 报告大量免责声明 | 只对 `degraded/unusable` 数据施加强约束 |

## 回滚计划

- 保留现有业务 payload 结构，只新增质量记录和聚合接口。
- 如果质量持久化有问题，可通过配置关闭，例如 `QUALITY_RECORD_ENABLED=false`。
- 移除质量记录调用后，行情、财务、资讯接口仍按原逻辑返回。
- 前端质量健康区域可以独立隐藏，不影响股票分析主页面。
- 新增表可以保留，不影响主业务数据表。
- 若 AI 质量约束影响体验，可先关闭质量摘要注入，保留后端记录。

## 推荐落地顺序

建议先做一期，不直接上完整方案：

1. 增强质量结果结构：`status/action/issue_codes`。
2. 新增质量记录表和 safe 写入服务。
3. 接入行情、财务、资讯三个关键入口。
4. 新增 `/quality/issues`。
5. 前端展示最近质量问题。
6. 再把质量摘要注入 AI 分析上下文。

这样可以快速验证“质量检查是否真的有用”，同时避免一开始把系统做重。
