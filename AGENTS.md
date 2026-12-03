# 仓库指南

面向本仓库贡献者与 AI 编码代理的现状说明。业务背景与功能清单见 [README.md](README.md)，部署细节见 [DEPLOY.md](DEPLOY.md)。

A 股投资分析工具：Vue3 + FastAPI + LangChain（DashScope/Qwen），行情与财务数据主链路走 akshare，妙想 API 作为兜底数据源。

**当前仅支持 A 股**。港股 / 美股能力已整体下线（`akshare_market_service`、`market_name_index`、`market_code` 三个模块已删除），标的一律按 6 位 A 股代码处理。`watchlist_items` / `simulation_*` 表的 `market` 列已删除，唯一约束回落为 `(user_id, code)`；存量库需执行一次 `python backend/scripts/drop_market_column.py`（幂等，检测到 `(user_id, code)` 重复会中止并列出明细）。

## 项目结构与模块组织

```
backend/app/            FastAPI 后端（导入前缀 app.*）
  main.py               应用入口：sys.path 注入、lifespan、CORS、路由注册、SPA 托管
  config.py             Settings 单例（.env 加载、exe/开发双模式路径、就绪性判定）
  api/<domain>.py       路由层：请求校验 + 响应封装，prefix 不含 /api/v1
  services/<domain>_service.py  业务逻辑层
  models/<entity>.py    SQLAlchemy 异步模型
  utils/                统一响应、妙想 HTTP/配额/fixture、单位换算
agents/                 智能体层（导入前缀 agents.*）
  agent_system.py       AgentSystem 门面 + 全局单例 get_agent_system()
  langchain_runtime/    实际内核：llm_factory / middleware / event_adapter / coordinator 等
  langchain_runtime/core/         通用运行时（state→execution→evidence→reflection→synthesis）
  langchain_runtime/general_chat/ 通用聊天流水线（planner→tool_plan→executor→evidence）
  langchain_runtime/tools/        LangChain 工具封装
  <domain>_agent.py     兼容旧导入路径的 re-export 层，不含业务逻辑
frontend/src/           Vue3 + Element Plus + ECharts
  views/                页面；components/ 公共组件；api/ axios 与 WS 封装
  router/               index.js 路由表 + route-loaders.js 分包加载器
skills/                 东方财富妙想 Skill（第三方脚本 + 参考文档），被 services 与 tools 按路径导入
backend/fixtures/mx_raw/  妙想原始响应回放样本（本地生成，不入库）
data/                   运行时数据：stock_cache/ 文件缓存、memory/ 仪表盘快照、reports/ 深度报告快照
outputs/reports/        深度报告 HTML 产物（{code}-{as_of}.html）
backend/app/templates/report/  深度报告 Jinja2 模板（report.html.j2）
docs/                   设计与规划文档（架构剖析、路线图、实施方案）
scripts/build_exe.py    PyInstaller 打包；run_exe.py 一体化运行入口
```

关键点：

- **sys.path 约定**：`backend/app/main.py` 与 `run_exe.py` 手动把 `backend/`、仓库根、`agents/` 插入 `sys.path`，因此 backend 内用 `from app.xxx`，跨层用 `from agents.xxx`。新增模块沿用该约定，不要改成相对导入。
- **兼容层不动**：`agents/advisor_agent.py`、`coordinator_agent.py`、`sentiment_agent.py`、`data_analysis_agent.py`、`general_advisor_agent.py` 仅转发到 `agents/langchain_runtime/`，改动请落到内核文件。
- **勿手工编辑**：`frontend/dist/`（构建产物）、`skills/`（第三方妙想脚本）、`data/`、`outputs/`、`.venv/`、`.superpowers/`、`backend/fixtures/mx_raw/*.json`（本地回放样本）。

## 核心业务工作流

### 1. 行情/财务/选股类请求（非 LLM）

`frontend/src/api/index.js` → `/api/v1/<domain>` → `backend/app/api/<domain>.py` → `backend/app/services/<domain>_service.py` → 数据源：

- `akshare_service.py` 为**主数据源**：进程级按接口分组限速、限流错误不重试直接抛出、按数据集分级 TTL 缓存，并统一把 DataFrame 转成 `list[dict]`（中文列名）。上层不得接触 pandas 对象。所有远端调用都跑在 `_AKSHARE_MAX_WORKERS` 专用线程池里并带 `AKSHARE_CALL_TIMEOUT` 超时；限速排队预计超过 `AKSHARE_THROTTLE_MAX_WAIT` 直接抛 `rate_limited`，不再无限 sleep 占住线程池。慢速全量快照机制（`_slow_executor` 独立小池 + 同源准入 + `AKSHARE_SLOW_BREAKER_SECONDS` 冷却熔断）保留但当前无使用者（`_SLOW_SOURCES` 为空集），供后续新增的逐页爬取接口复用。
- **日K缓存键与增量**：`stock_hist` 的缓存 key 是 `{代码}:{复权}`，**不含 start/end**，且始终从 `_FULL_HIST_START` 拉全量——调用方的 `days` 差异由上层 `rows[-hold:]` 切片消化。缓存过期后以 L1 过期快照的最后交易日为起点做增量（含该日，覆盖盘中变动），用 `_merge_series` 按 `日期` 去重合并；分时线同理（字段 `时间`），增量失败或为空时静默退回全量。新增调用方时不要指望本函数按 `start_date` 裁剪，也不要为不同区间另建 key，否则会退回到"每个 days 一次远端"的旧问题。
- **新鲜度契约**：降级到过期快照时，`_mx_meta` 必须带上 `from_cache=True` 与 `stale_seconds`（`stock_spot_all_with_meta()` / `index_spot_map_with_meta()` / `market_breadth_with_meta()` 是带 meta 的入口，不带 `_with_meta` 的旧函数只返回数据）。`quality_service` 据此把 `staleness.status` 判为 `stale` 并计 `CACHE_STALE` 罚分；新增数据入口时不要再用 `from_cache=False` 硬编码掩盖降级。
- 妙想 MX 为兜底：`utils/mx_http.py` 发请求，`services/mx_timed_cache.py` 进程内 TTL 缓存，`utils/mx_quota.py` 判定额度耗尽并降级到过期缓存，`utils/mx_fixture.py` 支持 `MX_REPLAY_FIXTURES` 离线回放。
- 选股/自选股/模拟交易由 service 直接 `import` `skills/` 下的 `mx_xuangu`、`mx_zixuan`、`mx_moni`，**不经过 Agent**。
- 结果落 PostgreSQL（历史、偏好、模拟交易、质量检查等），行情快照另落 `data/stock_cache/{code}/*.json`。

### 2. AI 分析（舆情 / 数据分析 / 巴菲特）流式

`POST /api/v1/sentiment/analyze/stream`、`/api/v1/data-analysis/analyze/stream`、`/api/v1/buffett/...` → `api/*.py` 包装为 `StreamingResponse`（NDJSON）→ `agent_system.get_agent_system()` → `agents/langchain_runtime/{sentiment,data_analysis,buffett}.py` → `core/runtime.py` 串联 memory→perception→plan→execute→reflect→synthesize → 经 `core/events.py`、`event_adapter.py` 转成 `{type, content}` 事件逐条下发。前端 `components/StreamOutput.vue` 消费同一协议。

### 3. 通用金融聊天

`WS /api/v1/chat/ws`（唯一入口，见 `api/chat_ws.py` + `services/chat_ws_hub.py`；旧 HTTP NDJSON 端点已删除）→ `services/chat_service.py` → `agents/langchain_runtime/general_chat/pipeline.py`：

1. **意图路由**（`router.py`，确定性）：`chat`/`concept` 直答（跳过 planner 与工具）、`recommend` 走推荐引擎、`fact`/`analysis` 进 planner；`ROUTE_MIN_CONFIDENCE=0.6` 以下回落 planner，避免误杀需要数据的问句。
2. **指代补全**（#25）：当前句无代码、无已知股票名、且命中"它/这只/该股"时，拼接会话标的（`session_entity` 或历史最近一条含代码的用户消息）；`其它/其他` 先剔除。
3. **语义规划**：`planner.py` 输出 `slots[{id, priority}]` + `answer_shape`。
4. **工具计划**：`tool_plan.py` 把 must 放 `steps`、if_ok 放 `lazy_steps`、optional 只记 `skipped_slots`，并给 `structured_market_data` 传 `sections=`。
5. **执行**：`executor.py` 先跑 must 批（时点/实体前置 + 数据类并行，结构不变），再由 `sufficiency.py` 判定是否补跑惰性步骤；`evidence_is_sufficient`（行情+财务都已到手）时跳过资讯/联网类 if_ok 步骤。`GENERAL_CHAT_LAZY_TOOLS=0` 可回退全量执行。失败结果带 `hint`（替代路径），并入 gaps。
6. **证据聚合与合成**：`evidence.py`（条目带 `slot`/`as_of`/`grade`）→ `prompts.py`；`manual.py` 按 `answer_shape` 按需注入 `skills/个股分析/` 手册（`quick_quote`/`chat` 不注入）；advisor 的 prompt 前置 `scoring_context.py` 生成的确定性评分卡与目标价。
7. **合规**：`disclaimer.py` 在流出口幂等补齐免责声明，不依赖 prompt。

WS 层把事件映射为 `chat.delta/trace/tool_start/tool_result/tool_retry/evidence/recommendation/done`，`session.resume` 按 `seq` 断线续传；篇幅由 `agents/text_truncation.py` 控制在自然边界。`GENERAL_CHAT_PIPELINE` 仅支持 `v1`/`v2`，`core` 分支已下线（不经过本管道，会造成链路不一致）。

### 4. 股票对话 + 协调者调度

`WS /api/v1/chat/ws` 的 `mode=analysis` → `chat_service.py` → `agents/langchain_runtime/coordinator.py`：LLM 结构化路由输出 `none` / `data` / `sentiment` / `advisor` 组合 → 子 Agent 非流式顺序执行（带字数上限，core runtime 会逐条推 `tool_call_*` 事件）→ 单一结果直推，多结果流式整合。会话与洞察落 `conversation`、`session_insight` 表。

### 5. 数据源调用入口（工具注册表）

`agents/langchain_runtime/tool_registry.py` 是工具的唯一登记处，每个 `ToolDescriptor` 声明 `capabilities`、`requires_env`、`freshness`、`best_for`、`fallback`、`examples` 等契约字段，运行时会把这些字段拼进提示词供模型选工具。当前登记：`current_time`、`tavily_search`、`mx_search`、`mx_data`、`structured_market_data`、`buffett`。

### 6. 个股深度报告（模板化研报，非 LLM）

`POST /api/v1/report/jobs` → `api/report.py` → `services/report_job_service.py`（并发 2 线程池 + 同股票同日去重）→ `services/report_service.py` 采集 14 章节聚合 ReportSnapshot（落 `data/reports/{code}/{as_of}.json`）→ `services/report_analysis_service.py` 逐章生成 AI 分析正文（落 `{as_of}.analysis.json`）→ `services/report_renderer.py` + `templates/report/report.html.j2` 渲染 HTML（落 `outputs/reports/`）。前端 `StockAnalysis.vue` 深度报告 Tab 轮询 `GET /report/jobs/{id}` 进度（`collecting` → `analyzing` → `rendering`）。

报告分三层，边界不要混：

1. **数据层**（`report_service`）：14 个块 = 宏观/行情/K线/指标/财务/三大报表/资金流/股东/主营/股权事件/机构研究/同业对比/业绩预告/资讯。行情类按 as_of 当日复用，季度级按报告期（quarter_key）复用；新增数据入口时加进 `_FETCHERS` 并确认 `_period_of` 能提取报告期。
2. **决策层**（`report_job_service._build_decision_set`）：评分卡 + 目标价 + 风险门，全部代码计算。评分卡复用 `agents/langchain_runtime/deep_research/scoring.py`（6 维权重与口径见模块 docstring）。缺失维度不计入总分，总分按有效权重折算回百分制并输出 `coverage_pct`；覆盖率 <60% 时档位封顶「中性」，风险门同步禁止买入类结论。估值维度优先用同行业中位（`peers` 块），无同业数据才回退绝对 PE。
3. **写作层**（`report_analysis_service` + `report_prompts`）：按 Step 0-8 + 第 9 章分 10 章调 LLM，只写分析不改数字。单章失败记入 `failed` 不影响其它章；全部失败返回 None，报告降级为纯数据版并在页面标注。推理模型需留足 `max_tokens`（当前 100000，只约束上限不计费；空正文同额度重试一次），且必须流式累积——非流式 invoke 在思考链吃满额度时会返回空 content。

### 7. 推荐与买入建议

`general_chat/router.py` 判为 `recommend` 时 → `agents/langchain_runtime/tools/recommend.py`（提取行业词与 PE/ROE 条件）→ `services/recommend_service.py`：

- `recommend_stocks()`：`screener_service.screen_stocks()` 取候选池（**不新增数据源、不另开线程池**，复用全局限速队列）→ 把归一化字段映射成 `quote`/`metrics` 调 `deep_research/scoring.py` 的 `compute_score_card` 打分 → 覆盖率 <60% 的候选剔除 → top-N。条件解析失败时退回全市场快照并在 `degraded` 说明原因。
- `build_buy_advice()`：`market_service.get_stock_history(code, days=30)` → ATR(14)/MA20/BOLL 计算建议区间、仓位（风险偏好映射且受 `max_position` 约束）、止损、持有周期。日K 不足 20 根时**只给观察条件、不给区间**。
- 出口：pipeline 发 `{"type": "recommendation"}`（WS 侧由 `chat.{type}` 兜底映射为 `chat.recommendation`），前端 `ChatRecommendation.vue` 渲染；卡片免责文案取自事件 payload，不在前端硬编码第二份。
- 近似回测：`scripts/backtest_recommend.py`（`--save` 落 `quality_check_results`）。无历史快照，存在前视偏差，仅用于发现明显异常。

## 构建与开发命令

```powershell
# Python 依赖（仓库根 requirements.txt 仅聚合 backend/requirements.txt）
pip install -r requirements.txt

# 后端（仓库根执行；须保持端口 8000，与 vite proxy 一致）
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload

# 前端
cd frontend; npm install; npm run dev      # http://localhost:5173，/api 代理到 8000
cd frontend; npm run build                 # 产出 frontend/dist，供 SPA 托管/exe 打包使用

# 测试（必须在 backend/ 下执行，pytest.ini 的 testpaths=tests）
cd backend; python -m pytest -q

# 一体化运行 / 打包
python run_exe.py                          # 等价于用 app.main 起服务（开发态端口 8000）
python scripts/build_exe.py                # 输出 dist_exe/；--check 仅检查环境，--rebuild-frontend 强制重建前端

# Docker
docker compose up -d                       # 前端 8080 / 后端 8000 / PostgreSQL 5432
```

- `agents/tests/test.py` 是需要 yfinance 的手工脚本，不在 pytest 采集范围内，勿放进 `backend/tests/`。
- 测试基线（现状）：263 passed / 3 failed（阶段 7 新增 `test_stage7_router.py` 26 例、`test_stage7_pipeline.py` 23 例）。已知既有失败分布于 `test_agent_core_runtime.py`（工具注册表选择契约）与 `test_langchain_runtime.py`（structured_market_data 格式化 ×2）——修复前不要把它们误判为本次改动引入的回归。规划器回归集在 `backend/tests/test_planner_regression.py`（用例数据在 `agents/tests/planner_regression_cases.py`，不依赖 LLM）。

## 编码风格与命名约定

- Python 3.10+，4 空格缩进；新文件优先 `from __future__ import annotations` 并写模块级 docstring（backend 中文、`agents/langchain_runtime` 英文）。
- 后端分层严格：`api/` 只做参数校验与响应封装，业务全在 `services/`；模型全部继承 `models/database.py` 的 `Base`。
- 响应统一用 `app/utils/response.py` 的 `success_response` / `error_response`，返回 `{code, message, data}`；`code=0` 成功，非 0 为业务错误码。
- 流式事件统一走 `core/events.py` 与 `event_adapter.py` 产出 NDJSON，不要在各业务文件里手写 `json.dumps` 拼接格式。
- 命名：后端 snake_case，服务文件 `<domain>_service.py`，API 文件 `<domain>.py`，模型文件 `<entity>.py`；前端组件 `PascalCase.vue`，store 用 `useXxx.js`，工具函数 camelCase，路径别名 `@` → `frontend/src`。
- 异常：快速暴露，不做静默兜底；确需降级处（如仪表盘预热、妙想额度耗尽）必须打印日志并把降级状态回传前端（`_mx_meta` 等字段）。
- 注释仅解释非显然逻辑，用中文；不要复述代码。
- 仓库未配置任何 lint / formatter（无 ruff、eslint、prettier），沿用相邻文件既有风格即可。

## 配置与环境

- 复制 `.env.example` 为 `.env`；**`.env` 含真实密钥，禁止提交**。exe 模式从可执行文件同级目录读 `.env`（`override=True`），开发模式从仓库根读取。
- 主要变量：
  - LLM：`LLM_PROVIDER`（`dashscope-compatible` / `dashscope-native` / `openai-compatible`）、`DASHSCOPE_API_KEY`、`DASHSCOPE_MODEL`、`LLM_MODEL_ID`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_TIMEOUT`（实际生效值为 `max(该值, 180)`）、`BUFFETT_MAX_REFLECTIONS`。
  - 数据源：`MX_APIKEY`、`MX_API_URL`、`MX_CACHE_TTL_SECONDS`（默认 600）、`MX_REPLAY_FIXTURES`、`MX_FIXTURE_DIR`、`TAVILY_API_KEY`（`tavily_search` 工具需要）、`QUALITY_RECORD_ENABLED`、`AKSHARE_MAX_WORKERS`（默认 4）、`AKSHARE_CALL_TIMEOUT`（默认 45 秒）、`AKSHARE_THROTTLE_MAX_WAIT`（默认 15 秒）、`AKSHARE_SLOW_MAX_WORKERS`（默认 2）、`AKSHARE_SLOW_BREAKER_SECONDS`（默认 900 秒）。
  - 缓存：`CACHE_BACKEND`（`memory` 默认 / `redis`）、`CACHE_KEY_PREFIX`（默认 `stocksage`）、`CACHE_COMPRESS_THRESHOLD`（默认 65536 字节）、`REDIS_HOST` / `REDIS_PORT` / `REDIS_DB` / `REDIS_PASSWORD`。`CACHE_BACKEND=redis` 时**全部 akshare 数据集**都落 L2（财务 6h、股东/档案 24h、快照 240s、资讯 600s、日K 300s、分时 120s），Redis 任何异常自动降级，不向上抛。
  - 服务与存储：`BACKEND_HOST`、`BACKEND_PORT`（开发 8000 / exe 默认 5174）、`BACKEND_DEBUG`、`FRONTEND_PORT`、`FRONTEND_DIR`、`DATABASE_URL`、`DATA_DIR`。
- **端口联动**：改 `BACKEND_PORT` 必须同步 `frontend/vite.config.js` 的 `proxy['/api'].target`；改后端缓存 TTL 宜同步前端 `VITE_DASHBOARD_CACHE_MS`（见 `frontend/src/views/Dashboard.vue`）。
- `config.py` 中的 Redis 变量当前未被使用，不要据此假设有 Redis 缓存层。
- 不应提交：`.env`、`data/*`、`frontend/dist/`、`frontend/node_modules/`、`dist_exe/`、`backend/fixtures/mx_raw/*.json`、`.superpowers/`、`*.txt`（`requirements.txt` 除外）、`.local/`。

## 架构概览

- **两层数据通路**：结构化行情/财务/选股/自选/模拟交易 → `services` → akshare 主 + 妙想兜底；生成式分析 → `agents/langchain_runtime` → LangChain Agent（工具来自 `tool_registry`）。
- **三处缓存**：`services/mx_timed_cache.py`（进程内 TTL，跨请求共享妙想/akshare 结果）、`services/stock_file_cache.py`（`data/stock_cache/` 每股票每数据集一个 JSON，当日免刷新，支持 grep 检索）、前端仪表盘 `localStorage`。
- **单例与生命周期**：`main.py` 的 `lifespan` 依次注入事件循环引用、校验配置、`init_db()` 建表、后台线程预热仪表盘缓存。**新增 ORM 模型必须在 `main.py` 显式 import 一次**，否则不会建表。
- **认证**：JWT 已接入（`api/auth.py`、`services/auth_service.py`、`dependencies/auth.py`），需要用户身份的接口用 `get_current_user` 依赖，业务表用 `current_user_id()` 转字符串 ID。service 层不得给 `user_id` 留 `= "default"` 缺省值（自选股、模拟交易曾因此全站共用同一份数据），拿不到用户 ID 应直接报错。`JWT_SECRET_KEY` 未配置时 `config.py` 自动生成随机密钥并落盘到同级 `.jwt_secret`（已 gitignore）；多实例/容器部署必须显式配置，否则各实例 token 互不认。
- **前端托管**：当 `FRONTEND_DIR/index.html` 存在时后端挂载 `assets/` 并对非 `/api` 路径回退 SPA，`index.html` 带 `no-store` 头避免升级后引用过期 hash chunk。
- **懒加载 LLM**：`llm_factory.py` 优先 DashScope 兼容通道，OpenAI-compatible 兜底；`middleware.handle_tool_errors` 包裹所有工具，`observability` 打印结构化 JSON 日志（便于排查 Agent 轮次与超时）。

## 项目专属 Agent 说明

- 改了 `agents/langchain_runtime/` 后，运行 `cd backend; python -m pytest -q` 覆盖 `test_langchain_runtime.py` / `test_agent_core_runtime.py`，再回报结果；不要把上面的既有失败当作自己引入的回归，也不要顺手改这些测试来“变绿”。
- 新增工具的三步固定流程：实现 `tools/<name>.py`（导出 `xxx_query` 与 LangChain `xxx_tool`）→ 在 `tool_registry.py` 登记完整契约字段（含 `requires_env`、`fallback`、`examples`）→ 若属于通用聊天，加入 `general_chat_tools()`。
- 新增接口：`api/<domain>.py` 建 router（prefix 不含 `/api/v1`）→ `main.py` 注册 `prefix="/api/v1"` → 业务写入 `services/`。不要直接在 `api/` 里写数据源调用。
- 新增前端页面：`views/Xxx.vue` + `router/route-loaders.js` 增加 loader（并在 `ALL_ROUTE_LOADERS` 注册）+ `router/index.js` 添加路由，保持分包懒加载。
- 数据源改动遵循“先缓存后远端”：读缓存 → 命中即返回 → 未命中再调 akshare/妙想 → 写回缓存，失败时明确降级并在响应里标注来源与是否过期。
- 临时/中间产物写入 `.local/`（该目录不在 `.gitignore`，也不要提交），或在 `$env:PI_SCRATCH_DIR` 等会话临时目录；对话结束前清理测试用的临时文件。
- 涉及架构或流程的重大改动，同步更新本文件与 `docs/` 下对应设计文档；不要新增与现状不符的历史叙述。
- 不要在文档或代码里写入真实 API Key、账号密码或内网地址；妙想响应样本仅以脱敏 fixture 形式留在 `backend/fixtures/mx_raw/`。
