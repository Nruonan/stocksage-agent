# 基于当前项目的 Python 功能模块优先级与优化路线

## 来源与约束

- 本文来源：`learn.md`、`README.md`、`backend/app/`、`agents/langchain_runtime/`、`frontend/src/` 与 `docs/database-records-design.md` 的当前实现。
- 适配目标：当前项目是「智能股票分析助手」，技术主线为 FastAPI + PostgreSQL + LangChain + Python services + Vue3 前端。
- 实现约束：后端新增能力继续使用 Python 实现。`learn.md` 中的 Go/gRPC/Proto、Milvus、Neo4j、多租户平台化方案只作为能力参考，不作为当前项目的直接迁移路径。
- 文档目标：重新评估模块优先级，给出可落地的优化功能、影响范围、存储策略、风险与回滚方式。
- 当前判断：项目已经具备登录注册、用户偏好、会话表、消息表、分析任务表、流式事件表、最终产物表、历史记录表、文件缓存、Agent 工具注册和通用聊天 planner/executor。因此后续优先级应从「新增基础设施」转向「补齐投研闭环、提升数据可信度、增强检索和复盘能力」。

## 当前项目能力基线

| 能力 | 当前实现 | 状态判断 |
| --- | --- | --- |
| 用户认证 | `backend/app/api/auth.py`、`auth_service.py`、`dependencies/auth.py`、`frontend/src/store/useAuth.js` | 已实现，可继续做细化权限 |
| 用户偏好 | `preferences.py`、`preference_service.py`、`UserPreference` | 已实现，并已注入聊天上下文 |
| 会话记录 | `conversation_sessions`、`conversation_messages`、`record_service.py` | 已实现基础存储 |
| 分析任务追踪 | `analysis_runs`、`analysis_events`、`analysis_artifacts` | 已实现基础表与保存服务 |
| 聚合历史 | `analysis_history`、`history_service.py`、`HistoryDrawer.vue` | 已实现，但搜索能力不足 |
| 行情与财务 | `market.py`、`financial.py`、对应 service、妙想 `mx-data` | 已实现，需加质量校验 |
| 新闻与舆情 | `news.py`、`sentiment.py`、`mx-search`、`tavily_search` | 已实现，需加证据质量与知识沉淀 |
| 通用聊天 | `general_chat/planner.py`、`executor.py`、`pipeline.py`、`evidence.py` | 已实现，需增强上下文引用和可追踪性 |
| AI 分析 | `data_analysis.py`、`sentiment.py`、`buffett.py` | 已实现流式输出与部分事件记录 |
| 文件缓存 | `stock_file_cache.py`、`cache_api.py` | 已实现 grep 风格缓存搜索 |
| 智能选股 | `screener_service.py`、`skills/智能选股` | 已实现 |
| 自选股 | `watchlist_service.py`、`skills/自选股管理` | 已实现 |
| 模拟交易 | `simulation_service.py`、`skills/模拟组合管理` | 已实现 |

## 当前主要缺口

| 缺口 | 表现 | 后续影响 |
| --- | --- | --- |
| 数据可信度不足 | 行情、财务、资讯返回前缺少统一质量评分、异常字段说明和时效判断 | AI 结论容易被脏数据影响 |
| 历史记录可检索性弱 | `analysis_history` 只能列表/详情，文件缓存搜索和数据库历史搜索分离 | 用户难以复盘历史分析和对话 |
| 技术分析能力缺失 | README 未来计划中的 MACD/KDJ/RSI/BOLL 尚未落地 | 股票分析页缺少低成本高频功能 |
| 会话洞察浅 | 已有会话消息和偏好，但缺少稳定的会话摘要、关注标的、风险偏好变更记录 | 聊天上下文会变长，长期个性化不足 |
| 分析任务未完全统一 | `analysis_runs/events/artifacts` 已有，但各 AI 流式入口接入程度不一致 | 历史、下载、追踪、复盘体验不统一 |
| 策略验证不足 | 已有模拟交易，但没有回测和组合层面的风险收益分析 | 用户只能看静态分析，不能验证假设 |
| 预警能力缺失 | 偏好中已有提醒阈值字段，但没有规则、事件和仪表盘提醒闭环 | 自选股风险无法主动暴露 |
| 知识沉淀不足 | 新闻、研报、公告多为即时查询，没有文档级入库、分块和复用 | DeepResearch 和聊天缺少长期证据库 |

## 重新评估后的模块优先级

| 优先级 | 模块 | 目标 | 推荐程度 | 主要复用 |
|-----| --- | --- | --- | --- |
| P0  | 数据质量检查 | 给行情、财务、新闻、缓存数据增加质量评分和异常提示 | 强烈推荐 | `market_service.py`、`financial_service.py`、`news_service.py`、`stock_file_cache.py` |
| P0  | 历史记录全文检索 | 统一搜索历史分析、对话、最终产物和文件缓存 | 强烈推荐 | `analysis_history`、`analysis_artifacts`、`cache_api.py` |
| P0  | 会话洞察与投资记忆 | 从会话和历史中提取关注标的、主题、偏好变化和待跟踪问题 | 强烈推荐 | `conversation_messages`、`analysis_history`、`preference_service.py` |
| P1  | 技术指标分析 | 补齐 MACD/KDJ/RSI/BOLL 等股票分析页高频能力 | 推荐 | `market_service.py`、`StockAnalysis.vue`、ECharts |
| P1  | 分析任务统一追踪 | 让舆情、数据分析、巴菲特、聊天都稳定写入 run/event/artifact | 推荐 | `record_service.py`、`StreamOutput.vue`、`HistoryDrawer.vue` |
| P1  | 事件驱动风险预警 | 监控自选股价格异动、新闻负面、财务异常和偏好阈值 | 推荐 | `watchlist_service.py`、`news_service.py`、`UserPreference` |
| P1  | 策略回测引擎 | 验证均线、RSI、估值阈值等简单策略 | 推荐 | `market_service.py`、`simulation_service.py` |
| P1  | 投资组合优化 | 基于自选股/模拟持仓输出仓位、集中度和风险贡献建议 | 推荐 | `watchlist_service.py`、`simulation_service.py` |
| P2  | 研报/公告/新闻知识库 | 将资讯文本入库、分块、标签化，服务聊天和 DeepResearch | 选择性推荐 | `news_service.py`、`analysis_artifacts` |
| P2  | DeepResearch 投研任务 | 多步骤研究、证据交叉验证、报告产物沉淀 | 选择性推荐 | `general_chat`、`record_service.py`、`analysis_artifacts` |
| P2  | 数据标注与智能打标 | 给新闻、历史分析、股票池打标签 | 选择性推荐 | `analysis_history`、知识库模块 |
| P2  | 评测系统 | 评估 Agent 输出、检索质量和工具调用稳定性 | 工程质量阶段推荐 | `backend/tests`、fixtures、历史样例 |
| P3  | 知识图谱化投研 | 构建公司、行业、股东、事件、风险关系网络 | 暂缓 | 知识库、标签体系 |

## P0 模块建议

### 1. 数据质量检查

**目标**：在数据进入 AI 分析、图表展示和缓存前统一校验，给用户和 Agent 明确数据可信度。

**关键能力**：

- 完整性：关键字段缺失、空表、空新闻、空财务指标。
- 有效性：价格、涨跌幅、PE、ROE、成交额等是否在合理范围。
- 时效性：缓存日期、新闻发布时间、行情日期是否过旧。
- 一致性：股票代码、名称、市场字段是否冲突。
- 可解释输出：`quality_score`、`warnings`、`missing_fields`、`staleness`。

**落地路径**：

- 新增 `backend/app/services/quality_service.py`。
- 在 `market_service.py`、`financial_service.py`、`news_service.py` 返回数据前附加质量结果。
- 新增 `backend/app/api/quality.py`，提供 `GET /api/v1/quality/stock/{code}`。
- 前端在股票分析页和 AI 分析面板展示简短质量提示。

**存储策略**：

- MVP 可不新增表，将质量结果随 response 返回，并写入 `analysis_artifacts` 或 `analysis_history` 的报告摘要。
- 后续可新增 `quality_check_results`，保存数据源、股票代码、检查时间、质量分、异常项和修复建议。

**风险**：规则过严会误报；应按数据类型配置不同规则，并允许返回 warning 而不是直接失败。

**回滚**：移除 service 调用和 router 注册，原始数据接口继续可用。

### 2. 历史记录全文检索

**目标**：把当前历史抽屉从“按类型列表”升级为“可搜索、可定位、可复盘”的投研资料入口。

**关键能力**：

- 按关键词、股票代码、分析类型、日期范围搜索。
- 同时覆盖 `analysis_history`、`analysis_artifacts` 和文件缓存结果。
- 返回命中片段、来源类型、来源 ID、创建时间。
- 支持分页、最大命中数和高亮字段。

**落地路径**：

- 新增 `backend/app/services/search_service.py`。
- 新增 `backend/app/api/search.py`，提供 `GET /api/v1/search`。
- 先用 PostgreSQL `ILIKE` 或数据库全文索引；文件缓存继续复用 `StockFileCache.grep_search()`。
- 前端可在 `HistoryDrawer.vue` 或顶部搜索中增加历史搜索入口。

**存储策略**：

- MVP 直接检索 `analysis_history.content/title/stock_code/type` 和 `analysis_artifacts.content/title`。
- 后续建立独立 search index 或 PostgreSQL FTS，减少长文本扫描成本。

**风险**：历史内容变多后查询慢；必须分页、限制最大关键词长度和返回正文长度。

**回滚**：移除搜索路由，不影响历史 CRUD。

### 3. 技术指标分析

**目标**：补齐 README 中已经列出的 MACD、KDJ、RSI 等技术指标，直接增强股票分析页。

**关键能力**：

- 输入股票代码、周期和指标列表。
- 输出 MACD、KDJ、RSI、BOLL、MA 等序列摘要。
- 指标结果可用于图表叠加、AI 数据分析上下文和后续回测。

**落地路径**：

- 新增 `backend/app/services/technical_indicator_service.py`。
- 新增 `backend/app/api/technical.py`，提供 `GET /api/v1/technical/{code}`。
- 优先使用 pandas/numpy 计算，不引入大型量化框架。
- 前端在 `StockAnalysis.vue` 新增「技术指标」区块或并入行情图表 Tab。

**存储策略**：

- MVP 可实时计算并利用现有文件缓存。
- 后续新增 `technical_indicator_snapshots` 或写入 `analysis_artifacts(artifact_type=json)` 供回测复用。

**风险**：历史 K 线数据源不足会导致指标不稳定；需要样本不足提示。

**回滚**：移除新增 Tab 和 router，行情图表不受影响。

### 4. 会话洞察与投资记忆

**目标**：利用已落地的会话表、历史表和偏好表，把用户长期关注点沉淀成稳定上下文。

**关键能力**：

- 提取用户关注股票、行业、主题、风险点和待跟踪问题。
- 识别偏好变化，例如更保守、更关注分红、更关注短线。
- 生成短摘要注入聊天上下文，避免直接塞入过长历史。
- 允许用户清空或重建洞察。

**落地路径**：

- 扩展 `memory_service.py` 或新增 `session_insight_service.py`。
- 从 `conversation_messages` 和 `analysis_history` 定期生成摘要。
- 在 `chat_service.py` 读取偏好上下文后追加洞察上下文。
- 前端可在偏好设置页展示“系统记住的关注点”。

**存储策略**：

- MVP 可写入 `data/memory/session_insights.json`，但应包含 `user_id`、来源记录 ID、更新时间。
- 后续新增 `session_insights` 表，避免多用户和并发写文件问题。

**风险**：错误总结会污染后续回答；必须记录来源、更新时间，并提供禁用/清空开关。

**回滚**：关闭上下文注入，保留已有会话与历史记录。

## P1 模块建议

### 5. 分析任务统一追踪

**目标**：把所有流式 AI 入口统一接入 `analysis_runs/events/artifacts`，让历史抽屉、下载、复盘和错误排查一致。

**关键改动**：

- 舆情、数据分析、巴菲特、聊天统一创建 `AnalysisRun`。
- 关键事件写入 `AnalysisEvent`，完整正文写入 `AnalysisArtifact`。
- `analysis_history` 继续作为兼容聚合列表。
- 前端历史详情优先展示 artifact，并可查看关键事件。

**风险**：重复写历史会造成展示重复；需要统一“聚合历史”和“细粒度记录”的关系。

### 6. 事件驱动风险预警

**目标**：围绕自选股和用户偏好阈值，主动暴露价格异动、负面资讯、财务异常和缓存数据异常。

**关键改动**：

- 新增 `alert_service.py` 和 `alerts.py`。
- 规则来源包括 `UserPreference.market_alert_threshold`、自选股列表、新闻舆情、数据质量结果。
- 仪表盘显示最新预警，并支持已读/忽略。

**存储策略**：建议新增 `alert_rules`、`alert_events`，MVP 可先写入 `analysis_history(type=alert)`。

**风险**：定时任务会消耗妙想额度；必须有 TTL、批量查询、开关和最大检查频率。

### 7. 策略回测引擎

**目标**：从静态分析升级到策略验证，帮助用户检验简单假设。

**关键改动**：

- 新增 `backtest_service.py` 和 `backtest.py`。
- 支持均线交叉、RSI 超买超卖、估值阈值等简单策略。
- 输出收益率、最大回撤、胜率、交易明细和免责声明。

**存储策略**：MVP 写入 `analysis_history(type=backtest)`；长期新增 `backtest_runs`、`backtest_trades`。

**风险**：历史数据质量和样本长度直接影响结论；必须提示“不构成投资建议”。

### 8. 投资组合优化

**目标**：在模拟交易和自选股基础上增加组合层面的风险收益分析。

**关键改动**：

- 新增 `portfolio_optimizer_service.py`。
- 输入自选股或模拟持仓，输出保守/均衡/进取三种配置建议。
- 给出行业集中度、单票上限、风险贡献和调整理由。

**存储策略**：MVP 写入 `analysis_history(type=portfolio_optimization)`；长期新增 `portfolio_optimization_runs`、`portfolio_allocations`。

**风险**：收益率估计不稳定；应优先做风险约束和集中度提示，再做复杂优化。

## P2/P3 模块建议

### 9. 研报/公告/新闻知识库

**目标**：把即时新闻查询沉淀为长期可检索证据库。

**建议路径**：

- P2 只支持新闻/公告/研报文本入库、去重、分块、关键词检索。
- 暂不接 Milvus，先用 PostgreSQL/本地索引。
- 后续给 DeepResearch、聊天和历史搜索提供上下文。

### 10. DeepResearch 投研任务

**目标**：把复杂问题拆成行情、财务、新闻、估值、风险、结论等步骤，并形成可追踪报告。

**优先级调整原因**：

- `learn.md` 中 DeepResearch 很有价值，但当前项目更需要先补数据质量、历史检索、技术指标和会话洞察。
- 等 P0/P1 的数据、检索、任务追踪稳定后，DeepResearch 可以少做重复基础设施，直接复用已有能力。

**建议路径**：

- 新增 `agents/langchain_runtime/deep_research.py`、`research_service.py`、`research.py`。
- 每步写入 `analysis_events`，最终报告写入 `analysis_artifacts`。
- 限制最大步骤数、工具调用次数和上下文长度。

### 11. 数据标注与智能打标

**目标**：给新闻、历史分析、股票池、回测结果打标签，例如利好、利空、政策、业绩、高估值、高分红。

**建议路径**：

- P2 先做规则标签，LLM 标签作为补充。
- 后续新增 `tags`、`tag_assignments`。
- 标签服务历史检索、知识库、预警和 DeepResearch。

### 12. 评测系统

**目标**：评估 Agent 输出质量、检索质量和工具调用稳定性。

**建议路径**：

- 使用本地 fixtures 和历史样例做评测集。
- 指标包括是否引用证据、是否包含风险提示、是否超字数、是否错误承诺收益。
- 先做工程内部工具，不急于做用户可见页面。

### 13. 知识图谱化投研

**目标**：构建股票、公司、行业、股东、事件、风险因素之间的关系网络。

**暂缓原因**：

- 当前缺少稳定知识库和标签体系。
- 短期接 Neo4j 会增加部署复杂度，不适合当前 exe/Docker 简洁形态。
- 可等知识库和标注稳定后，用普通表或 NetworkX 做轻量验证。

## 不建议直接迁移的 learn.md 能力

| learn.md 能力 | 不建议原因 | 当前替代方案 |
| --- | --- | --- |
| Go Services / gRPC / Proto | 当前项目是 Python FastAPI 单后端，迁移会破坏简洁性 | FastAPI route + Python service |
| Milvus 向量库 | 部署成本高，短期收益不如全文检索 | PostgreSQL FTS / BM25 / 本地索引 |
| Neo4j 图数据库 | 依赖重，当前缺少知识库和标签前置能力 | 先做知识库、标签，再考虑轻量图结构 |
| 企业级多租户/RBAC | 当前已有登录和用户隔离基础，但不需要平台级租户体系 | 保持 JWT + user_id 数据隔离 |
| OCR 文档平台 | 与股票投研主线距离较远 | 先支持新闻、公告、研报文本 |
| 特征存储服务 | 更偏 ML 平台基础设施 | 先在技术指标和回测中保存特征快照 |
| Supervisor 大规模多 Agent | 当前 coordinator 和 general_chat pipeline 已够用 | 先优化 planner/executor 和证据质量 |

## 推荐实施顺序

### 第一阶段：低风险高收益

1. 数据质量检查
2. 历史记录全文检索
3. 技术指标分析
4. 会话洞察与投资记忆

**阶段目标**：提升当前页面和 Agent 的可信度、可检索性和个性化能力，尽量不引入重依赖。

### 第二阶段：投研闭环增强

1. 分析任务统一追踪
2. 事件驱动风险预警
3. 策略回测引擎
4. 投资组合优化

**阶段目标**：从“查询 + 分析”升级为“分析 + 追踪 + 验证 + 预警”。

### 第三阶段：知识沉淀与复杂研究

1. 研报/公告/新闻知识库
2. DeepResearch 投研任务
3. 数据标注与智能打标
4. 评测系统

**阶段目标**：让系统具备更长期的投研资料沉淀和 Agent 质量评估能力。

### 第四阶段：关系网络与平台化

1. 知识图谱化投研
2. 更细粒度权限
3. 更复杂的多 Agent 编排

**阶段目标**：仅在核心投研闭环稳定后推进。

## 推荐 MVP

如果只选一个最小可行版本，建议做：

**数据质量检查 + 历史记录全文检索 + 技术指标分析**

原因：

- 都可以纯 Python 实现。
- 直接增强现有股票分析页、历史抽屉和 AI 分析上下文。
- 不依赖新增大模型调用，成本可控。
- 与 README 未来计划一致。
- 后续能自然支撑回测、预警、DeepResearch 和知识库。

## 实现验收标准

- 所有新增后端模块位于 `backend/app/services/`、`backend/app/api/` 或 `agents/langchain_runtime/`。
- 不新增 Go、Proto、gRPC 代码。
- 不引入 Milvus、Neo4j 等重型依赖作为 MVP 前置条件。
- 新增 API 必须有参数校验、错误处理、分页或最大返回限制。
- 涉及外部数据源的功能必须有缓存、TTL、额度耗尽降级或显式开关。
- 涉及 AI 输出时必须保留“仅供参考，不构成投资建议”提示。
- 涉及用户数据时必须使用当前登录用户的 `user_id` 隔离。
- 涉及历史或产物时优先复用 `analysis_history`、`analysis_runs`、`analysis_events`、`analysis_artifacts`。
- 可回滚：移除新增 router 注册后，原行情、财务、舆情、聊天、选股、自选股、模拟交易、历史记录不受影响。

## 回滚步骤

1. 删除或停用新增 router 注册。
2. 保留新增历史、事件、产物记录，不做强制删除。
3. 前端隐藏新增入口或回退到原页面 Tab。
4. 如新增独立表，保留表结构和数据，后续迁移或清理需单独确认。

