# 基于 learn.md 的 Python 功能模块扩展建议

## 来源与约束

- 本文来源：`learn.md` 与当前项目 `README.md`、后端 API/Service/Agent 目录结构。
- 适配目标：当前项目是「智能股票分析助手」，技术主线为 FastAPI + LangChain + Python services + Vue 前端。
- 实现约束：所有后端能力只用 Python 实现。`learn.md` 中涉及 Go/gRPC/Proto 的部分，不作为当前项目实现路径；如有对应能力，统一改为 FastAPI route、Python service、LangChain tool、后台任务或本地数据模块。
- 文档目的：筛选可加入当前项目的功能模块，给出优先级、落地方式、影响范围与回滚思路。
- 数据库设计参考：详见 `docs/database-records-design.md`。本文中的新增表名除 `analysis_history`、`analysis_reports`、`user_preferences` 外，均为规划表，不代表当前已实现。

## 当前项目能力基线

当前项目已具备以下能力：

| 能力 | 当前实现 |
| --- | --- |
| 行情与财务数据 | `backend/app/api/market.py`、`financial.py` 与对应 service |
| 新闻与舆情 | `news.py`、`sentiment.py`、`agents/langchain_runtime/sentiment.py` |
| AI 数据分析 | `data_analysis.py`、`agents/langchain_runtime/data_analysis.py` |
| AI 对话协调 | `chat.py`、`agents/langchain_runtime/coordinator.py` |
| 巴菲特反思评估 | `buffett.py`、`agents/langchain_runtime/buffett.py` |
| 智能选股 | `screener.py`、`screener_service.py` |
| 自选股与模拟交易 | `watchlist.py`、`simulation.py` |
| 历史记录 | `history.py`、`history_service.py` |
| 本地文件缓存 | `cache_api.py`、`stock_file_cache.py` |
| 用户偏好 | `preferences.py`、`preference_service.py` |

因此，新增功能应优先围绕「投研工作流增强」「数据质量」「历史与知识沉淀」「策略验证」展开，而不是照搬 `learn.md` 的企业级多服务平台。

## 可新增模块总览

| 优先级 | 模块 | 从 learn.md 映射的能力 | Python 落地方式 | 是否需要存数据库 | 推荐程度 |
| --- | --- | --- | --- | --- | --- |
| P0 | 深度投研任务 DeepResearch | DeepResearch、多步推理与验证 | LangChain workflow + FastAPI stream | 必须 | 强烈推荐 |
| P0 | 会话洞察与投资记忆 | Memory、会话洞察 | SQLAlchemy + JSON/DB summary + coordinator context | 必须 | 强烈推荐 |
| P0 | 历史记录全文检索 | RAG/BM25/知识库查询 | Python BM25/SQLite FTS/本地索引 | 必须 | 强烈推荐 |
| P0 | 数据质量检查 | Quality Service | Python quality service + API | 建议 | 强烈推荐 |
| P1 | 技术指标分析 | 数据分析、特征工程 | pandas 计算 MACD/KDJ/RSI/BOLL | 建议 | 推荐 |
| P1 | 策略回测引擎 | 数据应用、模型评估 | Python backtesting service | 必须 | 推荐 |
| P1 | 投资组合优化 | ML Service、决策建议 | scipy/numpy/pandas 或纯 numpy | 建议 | 推荐 |
| P1 | 事件驱动风险预警 | 自动数据收集、质量流水线 | APScheduler/asyncio 后台任务 | 必须 | 推荐 |
| P1 | 研报/公告/新闻知识库 | 文档处理、RAG | Python document parser + local retrieval | 必须 | 推荐 |
| P2 | 知识图谱化投研 | Knowledge Graph | Python graph model + NetworkX/Neo4j 可选 | 必须 | 选择性推荐 |
| P2 | 数据标注与智能打标 | Annotation、智能打标 | Python label service + LLM classifier | 必须 | 选择性推荐 |
| P2 | 评测系统 | Evaluation Service | Python eval runner + report | 必须 | 选择性推荐 |

## 数据库存储要求总览

落库分为三类：

- **必须**：没有数据库就无法追踪状态、恢复历史、作为对话上下文或复盘结果。
- **建议**：可以实时计算，但为了缓存、复用、对话引用或减少外部 API 消耗，推荐保存快照。
- **可选**：只适合临时调试或纯展示，不作为长期核心数据。

| 模块 | 落库等级 | 短期可用表 | 长期推荐表 | 需要保存的核心记录 |
| --- | --- | --- | --- | --- |
| 深度投研任务 DeepResearch | 必须 | `analysis_history(type=research)` | `analysis_runs`、`analysis_events`、`analysis_artifacts`、`conversation_context_refs` | 任务状态、每步推理/工具事件、最终 Markdown/JSON 报告、引用来源 |
| 会话洞察与投资记忆 | 必须 | `analysis_history(type=chat)`、`data/memory/*.json` | `conversation_sessions`、`conversation_messages`、`conversation_context_refs`、可扩展 `session_insights` | 用户消息、助手回复、会话摘要、关注股票、偏好与上下文引用 |
| 历史记录全文检索 | 必须 | `analysis_history` | `analysis_artifacts`、FTS/search index 表 | 历史内容、标题、股票、类型、命中片段索引 |
| 数据质量检查 | 建议 | 可先写入 `analysis_history` 报告正文 | `quality_check_results` | 数据源、检查项、质量分、异常字段、时效性 |
| 技术指标分析 | 建议 | 可先不落库或写入缓存文件 | `technical_indicator_snapshots`、`stock_feature_snapshots` | 指标名称、周期、计算参数、指标序列摘要 |
| 策略回测引擎 | 必须 | `analysis_history(type=backtest)` | `backtest_runs`、`backtest_trades`、`analysis_artifacts` | 回测参数、收益率、回撤、胜率、交易明细、报告 |
| 投资组合优化 | 建议 | `analysis_history(type=portfolio_optimization)` | `portfolio_optimization_runs`、`portfolio_allocations` | 输入持仓/自选股、风险约束、推荐权重、组合指标 |
| 事件驱动风险预警 | 必须 | `analysis_history(type=alert)` | `alert_rules`、`alert_events` | 预警规则、触发记录、严重等级、证据来源、处理状态 |
| 研报/公告/新闻知识库 | 必须 | `analysis_history` 或文件缓存 | `knowledge_documents`、`knowledge_chunks`、`analysis_artifacts` | 文档元信息、正文分块、来源、股票/行业标签 |
| 知识图谱化投研 | 必须 | 不建议只靠 `analysis_history` | `stock_graph_nodes`、`stock_graph_edges` | 公司、行业、股东、事件、风险因素及关系 |
| 数据标注与智能打标 | 必须 | 可先把标签写进 `analysis_history` 正文 | `tags`、`tag_assignments` | 标签定义、打标对象、置信度、来源规则/模型 |
| 评测系统 | 必须 | `analysis_history(type=evaluation)` | `evaluation_runs`、`evaluation_metrics`、`evaluation_cases` | 评测集、指标、模型输出、评分、失败样例 |

短期实现建议：优先让 AI 舆情、AI 数据分析、巴菲特评估、聊天都写入现有 `analysis_history`，再逐步引入多表结构。长期实现建议以 `docs/database-records-design.md` 中的会话表、消息表、分析任务表、事件表、产物表、上下文引用表为主。

## P0 模块建议

### 1. 深度投研任务 DeepResearch

**目标**：把当前单次 AI 舆情、AI 数据分析、巴菲特评估升级为可追踪的多步骤投研任务。

**关键能力**：

- 自动拆解问题，例如「分析贵州茅台未来 3 个月投资风险」拆成行情、财务、新闻、行业、估值、风险、结论。
- 每一步记录输入、工具调用、结果摘要与置信度。
- 支持 NDJSON/SSE 流式输出，前端沿用现有 `StreamOutput.vue`。
- 最终生成结构化报告：结论、证据、分歧点、风险、后续观察指标。

**Python 实现路径**：

- 新增 `agents/langchain_runtime/deep_research.py`
- 新增 `backend/app/services/research_service.py`
- 新增 `backend/app/api/research.py`
- 在 coordinator 中把复杂研究类问题路由到 `deep_research`
- 持久化结果到现有历史记录表，新增 `type=research`

**依赖**：现有 LangChain、行情/财务/新闻工具、历史记录服务。

**数据库存储要求**：必须落库。短期写入 `analysis_history(type=research)`，保存最终报告；长期写入 `analysis_runs` 记录任务状态，`analysis_events` 记录每步流式事件，`analysis_artifacts` 保存最终 Markdown/JSON 报告，`conversation_context_refs` 记录本次研究引用了哪些历史记录和数据来源。

**风险**：LLM 调用成本上升；需要控制最大步骤数和上下文长度。

**回滚**：移除新增 router 注册，保留历史记录不影响现有功能。

### 2. 会话洞察与投资记忆

**目标**：从聊天与分析历史中沉淀用户关注标的、偏好、常问问题和风险倾向，让后续分析更贴近用户。

**关键能力**：

- 自动汇总最近会话：关注股票、关注主题、风险偏好、已给过的建议。
- 将洞察注入 AI 对话助手上下文，减少重复提问。
- 每日/每次分析后更新轻量记忆，不引入重型向量库。

**Python 实现路径**：

- 扩展 `memory_service.py`，新增 `ConversationInsight` 数据结构。
- 新增 `backend/app/services/session_insight_service.py`
- 在 `chat_service.py` 或 coordinator 调用前读取摘要。
- 可先存 JSON 到 `data/memory/`，成熟后迁移到 SQLAlchemy 模型。

**依赖**：历史记录、偏好设置、现有 memory 目录。

**数据库存储要求**：必须落库。短期可继续用 `analysis_history(type=chat)` 保存问答摘要，并保留 `data/memory/` 作为轻量状态；长期应使用 `conversation_sessions` 保存会话，`conversation_messages` 保存每条用户/助手消息，`conversation_context_refs` 保存对话引用的分析记录。若新增洞察摘要，可单独规划 `session_insights` 表。

**风险**：总结不准会污染上下文；需记录更新时间和来源，允许清空。

**回滚**：关闭上下文注入，仅保留原始历史记录。

### 3. 历史记录全文检索

**目标**：把 `learn.md` 的 RAG/BM25 能力收敛成适合当前项目的本地检索能力，让用户能搜索历史分析、缓存数据、新闻摘要。

**关键能力**：

- 按关键词、股票代码、分析类型、日期范围搜索历史记录。
- 返回命中片段与来源，支持跳转历史详情。
- 后续可升级为混合检索：BM25 + Embedding。

**Python 实现路径**：

- P0 先使用 SQLite/PostgreSQL ILIKE 或 SQLite FTS，避免引入 Milvus。
- 新增 `backend/app/services/search_service.py`
- 新增 `backend/app/api/search.py`
- 前端新增历史搜索入口或复用历史抽屉。

**依赖**：现有 `history_service.py`、`stock_file_cache.py`。

**数据库存储要求**：必须落库。短期检索 `analysis_history` 的标题、内容、类型、股票代码和创建时间；长期建议从 `analysis_artifacts` 建立全文索引或 FTS/search index 表，保存可检索片段、来源记录 ID、命中字段和更新时间。

**风险**：历史内容较长时查询性能下降；需要分页和最大命中数。

**回滚**：移除搜索路由，不影响历史记录 CRUD。

### 4. 数据质量检查

**目标**：在行情、财务、新闻、缓存数据进入分析前做质量校验，避免脏数据影响 AI 结论。

**关键能力**：

- 完整性：关键字段是否缺失。
- 有效性：价格、涨跌幅、PE、ROE 等是否在合理范围。
- 一致性：同一股票代码、名称、市场字段是否冲突。
- 时效性：缓存是否过期、新闻是否过旧。
- 质量评分：给 AI 分析附加 `data_quality_score` 和风险提示。

**Python 实现路径**：

- 新增 `backend/app/services/quality_service.py`
- 在 `market_service.py`、`financial_service.py`、`news_service.py` 返回前调用。
- API 可新增 `GET /api/v1/quality/stock/{code}`。
- 前端可在股票分析页显示数据质量提示。

**依赖**：现有行情、财务、新闻、缓存服务。

**数据库存储要求**：建议落库。短期可以只把质量提示写进分析报告正文；长期建议新增 `quality_check_results`，保存数据源、股票代码、检查时间、检查项、质量分、异常字段、时效性判断和修复建议。对话或 DeepResearch 引用数据时可读取最近一次质量结果。

**风险**：规则过严会产生误报；需要按数据类型区分规则。

**回滚**：关闭 service 调用，保留原始数据返回。

## P1 模块建议

### 5. 技术指标分析

**目标**：补齐 README 未来计划中的 MACD、KDJ、RSI、BOLL 等技术指标。

**Python 实现路径**：

- 新增 `backend/app/services/technical_indicator_service.py`
- 用 pandas 计算指标，不依赖 Go 或外部量化服务。
- 新增 `backend/app/api/technical.py`
- 前端股票分析页增加「技术指标」Tab 或嵌入行情图表区。

**价值**：与当前行情图表、AI 数据分析高度匹配，投入小、收益直接。

**数据库存储要求**：建议落库。技术指标可以实时计算，但为了减少重复计算并支持回测、对话引用，建议保存到 `technical_indicator_snapshots` 或 `stock_feature_snapshots`。核心字段包括股票代码、周期、指标名、计算参数、数据日期范围、指标序列摘要和创建时间。

### 6. 策略回测引擎

**目标**：让用户能验证简单策略，而不是只看静态分析。

**关键能力**：

- 输入股票代码、时间范围、买卖规则。
- 支持均线交叉、RSI 超买超卖、估值阈值等策略。
- 输出收益率、最大回撤、胜率、交易明细。

**Python 实现路径**：

- 新增 `backend/app/services/backtest_service.py`
- 新增 `backend/app/api/backtest.py`
- 初期用 pandas 实现事件循环，不引入大型 backtesting 框架。

**数据库存储要求**：必须落库。短期可把回测报告写入 `analysis_history(type=backtest)`；长期建议新增 `backtest_runs` 保存回测参数和核心指标，`backtest_trades` 保存交易明细，`analysis_artifacts` 保存最终报告。否则用户无法复盘策略参数和历史结果。

**风险**：历史行情数据源是否稳定；需明确不构成投资建议。

### 7. 投资组合优化

**目标**：在模拟交易基础上增加组合层面的仓位建议。

**关键能力**：

- 基于自选股或模拟持仓计算收益、波动、相关性。
- 输出保守/均衡/进取三种配置方案。
- 支持风险预算、单票上限、行业集中度约束。

**Python 实现路径**：

- 新增 `backend/app/services/portfolio_optimizer_service.py`
- 优先用 numpy/pandas；如需要再接入 scipy。
- 与 `simulation_service.py` 和 `watchlist_service.py` 联动。

**数据库存储要求**：建议落库。短期可写入 `analysis_history(type=portfolio_optimization)`；长期建议新增 `portfolio_optimization_runs` 保存输入持仓/自选股、风险约束和组合指标，`portfolio_allocations` 保存每只股票的推荐权重、预期收益、风险贡献和调整理由。

**风险**：数据不足时优化结果不可靠；需提供样本不足提示。

### 8. 事件驱动风险预警

**目标**：从 `learn.md` 的自动数据收集和质量流水线中提炼出股票项目可用的预警能力。

**关键能力**：

- 监控自选股新闻、价格异动、财务异常、舆情突变。
- 生成预警记录：触发原因、严重等级、证据来源。
- 在仪表盘显示最新风险提醒。

**Python 实现路径**：

- 新增 `backend/app/services/alert_service.py`
- 使用 FastAPI lifespan 中的 asyncio 后台任务，或后续引入 APScheduler。
- 新增 `backend/app/api/alerts.py`

**数据库存储要求**：必须落库。短期可把触发结果写入 `analysis_history(type=alert)`；长期建议新增 `alert_rules` 保存预警规则，`alert_events` 保存每次触发记录、严重等级、证据来源、关联股票、处理状态和创建时间。否则预警只能即时展示，无法追踪是否重复触发或已处理。

**风险**：定时任务会消耗妙想 API 额度；必须加 TTL、批量查询与开关配置。

### 9. 研报/公告/新闻知识库

**目标**：将用户关心的新闻、公告、研报文本沉淀成可检索知识库。

**Python 实现路径**：

- 新增 `backend/app/services/knowledge_base_service.py`
- P1 只做本地文本入库、分块、关键词检索。
- P2 再升级 embedding 检索，不直接引入 Milvus。

**数据库存储要求**：必须落库。短期可复用文件缓存和 `analysis_history` 保存摘要；长期建议新增 `knowledge_documents` 保存文档标题、来源、URL、股票/行业、发布时间和正文 hash，`knowledge_chunks` 保存分块文本、位置、标签和检索字段。后续 RAG、DeepResearch、聊天上下文都应从这些表取资料。

**风险**：文档解析格式多，建议先支持 Markdown/TXT/网页正文。

## P2 模块建议

### 10. 知识图谱化投研

**目标**：把股票、行业、公司、股东、新闻事件、风险因素建成关系网络。

**Python 实现路径**：

- 初期用 NetworkX 或普通表结构保存关系。
- 新增 `backend/app/services/stock_graph_service.py`
- 支持查询「公司-行业-股东-事件」关系。
- 若未来需要可视化，再在前端用 ECharts graph 展示。

**数据库存储要求**：必须落库。图谱关系不能只存在内存中，建议新增 `stock_graph_nodes` 保存股票、公司、行业、股东、事件、风险因素等节点，`stock_graph_edges` 保存关系类型、来源、置信度和更新时间。短期不建议只写入 `analysis_history`，因为历史正文不适合做关系查询。

**暂不建议短期直接接 Neo4j**：当前项目规模和部署形态更适合轻量 Python 本地实现。

### 11. 数据标注与智能打标

**目标**：给新闻、历史分析、股票池打标签，例如「利好」「利空」「政策」「业绩」「高估值」「高分红」。

**Python 实现路径**：

- 新增 `backend/app/services/tagging_service.py`
- 规则标签 + LLM 标签并行，LLM 输出必须结构化校验。
- 标签进入搜索、预警、研究报告上下文。

**数据库存储要求**：必须落库。建议新增 `tags` 保存标签定义、分类、说明和启用状态，`tag_assignments` 保存被打标对象、标签、置信度、来源规则/模型、创建时间。被打标对象可包括新闻、研报、历史分析、股票、回测结果和预警事件。

**风险**：标签稳定性依赖 prompt 与模型；需要人工可编辑入口。

### 12. 评测系统

**目标**：评估 AI 分析质量和检索质量，帮助提升稳定性。

**Python 实现路径**：

- 新增 `backend/app/services/evaluation_service.py`
- 指标包括：是否引用数据、是否包含风险提示、是否超字数、是否输出投资建议免责声明。
- 可用本地 fixtures 和历史记录作为评测集。

**数据库存储要求**：必须落库。短期可把评测报告写入 `analysis_history(type=evaluation)`；长期建议新增 `evaluation_runs` 保存评测任务、模型和数据集，`evaluation_cases` 保存单条样例输入/输出，`evaluation_metrics` 保存指标名、分数和失败原因。这样才能比较不同版本 Agent 的质量变化。

**风险**：短期对用户可见价值较弱，更适合进入工程质量建设阶段后做。

## 不建议直接迁移的模块

| learn.md 能力 | 不建议原因 | 当前替代方案 |
| --- | --- | --- |
| Go Services / gRPC / Proto | 用户已要求只用 Python；当前项目是 FastAPI 单后端 | FastAPI route + Python service |
| Milvus 向量库 | 部署重，超出当前 exe/Docker 简洁形态 | 先用 BM25/FTS，本地 embedding 后续再接 |
| Neo4j 图数据库 | 部署复杂，短期收益不如本地图结构 | NetworkX/SQL 表关系 |
| 多租户/RBAC | 当前项目未接入登录鉴权，改动范围大 | 先做 JWT 登录后再考虑 |
| 企业文档 OCR 平台 | 与股票投研主线距离较远 | 先支持新闻/研报/公告文本 |
| 特征存储服务 | 更偏 ML 平台基础设施 | 先在技术指标/回测中保存特征快照 |

## 推荐实施顺序

### 第一阶段：低风险高收益

1. 数据质量检查
2. 历史记录全文检索
3. 技术指标分析
4. 会话洞察与投资记忆

这一阶段主要复用现有 API、service、history、cache，新增功能边界清晰，回滚成本低。

### 第二阶段：投研工作流升级

1. 深度投研任务 DeepResearch
2. 事件驱动风险预警
3. 策略回测引擎
4. 投资组合优化

这一阶段开始形成从「数据获取」到「分析」再到「验证与预警」的闭环。

### 第三阶段：知识沉淀与评估

1. 研报/公告/新闻知识库
2. 数据标注与智能打标
3. 知识图谱化投研
4. 评测系统

这一阶段更适合在核心体验稳定后推进。

## 推荐 MVP

如果只选一个最小可行版本，建议先做：

**数据质量检查 + 历史记录全文检索 + 技术指标分析**

原因：

- 都可以纯 Python 实现。
- 都能直接增强现有股票分析页和历史记录能力。
- 不依赖新增大模型调用，成本可控。
- 与 README 未来计划一致，后续可以自然接入 DeepResearch。

## 后续实现验收标准

- 所有新增后端模块均位于 `backend/app/services/`、`backend/app/api/` 或 `agents/langchain_runtime/`。
- 不新增 Go、Proto、gRPC 代码。
- 所有新增 API 均有参数校验、异常处理和分页/限流思路。
- 涉及 AI 输出时必须保留「仅供参考，不构成投资建议」提示。
- 影响数据源额度的功能必须有缓存、TTL 或显式开关。
- 可回滚到现有功能：移除新增 router 注册后，原行情、财务、舆情、选股、模拟交易、历史记录不受影响。
