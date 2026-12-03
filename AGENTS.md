# 仓库指南

面向本仓库贡献者与 AI 编码代理的现状说明。业务背景与功能清单见 [README.md](README.md)，部署细节见 [DEPLOY.md](DEPLOY.md)，设计与路线图见 `docs/`。

技术栈：Vue3 + FastAPI + LangChain（DashScope / OpenAI-compatible）。行情与财务主链路走 akshare，东方财富妙想（MX）作为兜底数据源与选股/自选/模拟交易接口。

**当前仅支持 A 股**：标的统一按 6 位代码处理；港股/美股能力已下线（`akshare_market_service`、`market_name_index`、`market_code` 已删除），`watchlist_items` / `simulation_*` 表无 `market` 列，唯一约束为 `(user_id, code)`。存量库需执行一次 `python backend/scripts/drop_market_column.py`（幂等；检测到 `(user_id, code)` 重复会中止并列出明细）。

## 项目结构与模块组织

```
backend/app/                       FastAPI 后端（导入前缀 app.*）
  main.py                          入口：sys.path 注入、lifespan、CORS、路由注册、SPA 托管
  config.py                        Settings 单例（.env 加载、exe/开发双路径、JWT 密钥）
  api/<domain>.py                  路由层：参数校验 + 响应封装，router prefix 不含 /api/v1
  services/<domain>_service.py     业务逻辑层（数据源编排、缓存、降级）
  models/<entity>.py               SQLAlchemy 异步模型，统一继承 models/database.py 的 Base
  dependencies/auth.py             get_current_user / current_user_id
  middleware/error_handler.py      全局异常处理
  utils/                           response、mx_http、mx_quota、mx_fixture、akshare_fixture、units
  templates/report/report.html.j2  深度报告 Jinja2 模板
agents/                            智能体层（导入前缀 agents.*）
  agent_system.py                  AgentSystem 门面 + 全局单例 get_agent_system()
  text_truncation.py               自然边界截断
  langchain_runtime/               内核：llm_factory、middleware、tool_registry、event_adapter、coordinator
    core/                          通用运行时：state→execution→evidence→reflection→synthesis
    general_chat/                  通用聊天流水线：router→planner→tool_plan→executor→evidence
    deep_research/                 评分卡 scoring、估值 valuation、多分析师编排
    tools/                         LangChain 工具封装（每个工具导出 query 函数 + *_tool）
  <domain>_agent.py                兼容旧导入路径的 re-export 层，不含业务逻辑
frontend/src/                      Vue3 + Element Plus + ECharts + Pinia
  views/                           页面；components/ 公共组件；api/ axios 与 WS 封装
  store/                           useAuth.js / usePreferences.js
  router/                          index.js 路由表 + route-loaders.js 分包加载器
skills/                           妙想第三方脚本（`skills/<场景>/mx-xxx/mx_xxx.py`）与个股分析手册（`skills/个股分析/*.md`）
backend/scripts/                   运维脚本：drop_market_column、capture_ak_fixture、capture_mx_fixture、smoke_financial_api
backend/tests/                     pytest 用例（pytest.ini 的 testpaths=tests）
scripts/                           build_exe.py（PyInstaller）、backtest_recommend.py（近似回测）
data/                              运行时数据：stock_cache/、memory/、reports/
outputs/reports/                   深度报告 HTML 产物（{code}-{as_of}.html）
docs/                              架构剖析、设计方案、路线图
```

关键约定：

- **sys.path 约定**：`backend/app/main.py` 与 `run_exe.py` 手动把 `backend/`、仓库根、`agents/` 插入 `sys.path`。因此 backend 内用 `from app.xxx`，跨层用 `from agents.xxx`；新增模块沿用该约定，不要改成相对导入。
- **兼容层不动**：`agents/advisor_agent.py`、`coordinator_agent.py`、`sentiment_agent.py`、`data_analysis_agent.py`、`general_advisor_agent.py` 仅转发到 `agents/langchain_runtime/`，改动落到内核文件。
- **勿手工编辑**：`frontend/dist/`、`skills/`（第三方妙想脚本）、`data/`、`outputs/`、`.venv/`、`.superpowers/`、`backend/fixtures/mx_raw/*.json`、`backend/fixtures/akshare_csv/*.csv`。
- **新增 ORM 模型必须在 `main.py` 显式 import 一次**（现有 import 带 `# noqa: F401 — 确保建表` 注释），否则 `init_db()` 不会建表。
- **error 事件必须走 `core/events.py:error_event(code, message, stage=)`**：前端按 `code` 分级（`SOFT_ERROR_CODES` 为软失败，不中断本轮、只提示原因；其余为硬失败），缺 `code`/`message` 会被当成硬失败且真实原因被丢弃。业务文件不要手写 `{"type": "error"}` 字典。
- **深通道风险门在流式阶段生效**（`synthesizer.RiskGateStreamer`）：已流出的正文无法回撤，买入类措辞必须**在 yield 之前**等长替换为观察类措辞；`enforce_risk_gate()` 返回 `(全文, 提示)`，只做最终校验与尾部提示追加，**不得按长度切片补发正文**（替换会改变长度，切片起点会落进正文内部，产生重复残句且修正结果送不到前端）。
- **会话锁**（`chat_service._SESSION_LOCKS`）用引用计数管理，`acquire` 与锁表维护在同一把 guard 内；清理只回收 `refs == 0 且未被占用` 的条目。

## 核心业务工作流

### 1. 行情 / 财务 / 选股类请求（非 LLM）

`frontend/src/api/index.js` → `/api/v1/<domain>` → `backend/app/api/<domain>.py` → `backend/app/services/<domain>_service.py` → 数据源。

- **akshare 为主数据源**（`akshare_service.py`）：进程级按接口分组限速；限流错误不重试直接抛出，并按分组熔断 300s 让调用方立刻走备用源；按数据集分级 TTL 缓存；统一把 DataFrame 转成 `list[dict]`（中文列名），**上层不得接触 pandas 对象**。所有远端调用跑在 `_AKSHARE_MAX_WORKERS` 专用线程池并带 `AKSHARE_CALL_TIMEOUT` 超时；限速排队预计超过 `AKSHARE_THROTTLE_MAX_WAIT` 直接抛 `rate_limited`，不再 sleep 占住线程池。慢速全量快照机制（`_slow_executor` + 同源准入 + 冷却熔断）保留但当前无使用者（`_SLOW_SOURCES` 为空集）。
- **日 K 缓存键与增量**：`stock_hist` 的 key 是 `{代码}:{复权}`，**不含 start/end**，始终从 `_FULL_HIST_START`（19900101）拉全量，调用方的 `days` 差异由上层 `rows[-hold:]` 切片消化。缓存过期后以过期快照的最后交易日为起点增量拉取（含该日，覆盖盘中变动），用 `_merge_series` 按 `日期` 去重合并；分时线同理（字段 `时间`），增量失败或为空时退回全量。新增调用方不要指望本函数按 `start_date` 裁剪，也不要为不同区间另建 key。
- **新鲜度契约**：降级到过期快照时，meta 必须带 `from_cache=True` 与 `stale_seconds`（`stock_spot_all_with_meta()` / `index_spot_map_with_meta()` / `market_breadth_with_meta()` 是带 meta 的入口；不带 `_with_meta` 的旧函数只返回数据）。`quality_service` 据此把 `staleness.status` 判为 `stale` 并计 `CACHE_STALE` 罚分；新增入口不要用 `from_cache=False` 硬编码掩盖降级。
- **妙想 MX 兜底**：`utils/mx_http.py` 发请求，`services/mx_timed_cache.py` 进程内 TTL 缓存，`utils/mx_quota.py` 判定额度耗尽并降级到过期缓存，`utils/mx_fixture.py` 支持 `MX_REPLAY_FIXTURES` 离线回放。
- **选股 / 自选股 / 模拟交易**：service 把对应 `skills/<场景>/mx-xxx` 目录插入 `sys.path` 后直接 `import mx_xuangu` / `mx_zixuan` / `mx_moni`，**不经过 Agent**。
- 结果落 PostgreSQL（历史、偏好、模拟交易、质量检查），行情快照另落 `data/stock_cache/{code}/*.json`。

### 2. AI 分析流式（舆情 / 数据分析 / 巴菲特）

`POST /api/v1/sentiment/analyze/stream`、`/api/v1/data-analysis/analyze/stream`、`/api/v1/buffett/...` → `api/*.py` 包装 `StreamingResponse`（NDJSON）→ `agent_system.get_agent_system()` → `agents/langchain_runtime/{sentiment,data_analysis,buffett}.py` → `core/runtime.py` 串联 memory→perception→plan→execute→reflect→synthesize → `core/events.py` + `event_adapter.py` 转成 `{type, content}` 事件逐条下发。前端 `components/StreamOutput.vue` 消费同一协议。

### 3. 通用金融聊天

唯一入口 `WS /api/v1/chat/ws`（`api/chat_ws.py` + `services/chat_ws_hub.py`；旧 HTTP NDJSON 端点已删除）→ `services/chat_service.py` → `agents/langchain_runtime/general_chat/pipeline.py`：

1. **意图路由**（`router.py`，确定性）：`chat`/`concept` 直答（跳过 planner 与工具）、`recommend` 走推荐引擎、`fact`/`analysis` 进 planner；`ROUTE_MIN_CONFIDENCE=0.6` 以下回落 planner，避免误杀需要数据的问句。判定顺序固定为 `recommend(无明确标的) → concept(无代码) → analysis(判断型+标的) → fact(代码/字段词)`：**推荐判定必须叠加「无明确标的」**，否则「600519 值得买吗」会进选股引擎退化成全市场 top-N。
2. **前缀剥离**：`chat_service` 给个股页消息注入 `[股票: 名称(代码)]` 前缀，`entities.split_stock_prefix()` 在管道入口剥离成 `page_entity` 上下文，**不参与实体解析**（否则个股页问「比亚迪呢」会拿旧标的数据回答）；本句无新标的时才用 `page_entity` 兜底。
3. **指代补全**：当前句无代码、无已知股票名且命中「它/这只/该股」时，拼接会话标的（`session_entity` 或历史最近一条含代码的用户消息）；「其它/其他」先剔除。
4. **语义规划**：`planner.py` 输出 `slots[{id, priority}]` + `answer_shape`。
5. **工具计划**：`tool_plan.py` 把 must 放 `steps`、if_ok 放 `lazy_steps`、optional 只记 `skipped_slots`，并给 `structured_market_data` 传 `sections=`。
6. **执行**：`executor.py` 先跑 must 批（时点/实体前置 + 数据类并行），再由 `sufficiency.py` 判定是否补跑惰性步骤；行情+财务齐备（`evidence_is_sufficient`）时跳过资讯/联网类 if_ok 步骤。`GENERAL_CHAT_LAZY_TOOLS=0` 回退全量执行。失败结果带 `hint`（替代路径）并入 gaps。**超时后并发额度立即释放**（`_TOOL_CONCURRENCY` + 32 worker 池），不让单点慢调用占满共享池。
7. **证据与合成**：`evidence.py`（条目带 `slot`/`as_of`/`grade`）→ `prompts.py`；`manual.py` 按 `answer_shape` 注入 `skills/个股分析/` 手册（`quick_quote`/`chat` 不注入）；advisor 的 prompt 前置 `scoring_context.py` 生成的确定性评分卡与目标价（覆盖率 <60% 时降级为「参考评分」，不再要求模型「不得冲突」）。
8. **缺口判定**：`evidence.looks_like_tool_failure()` 只认**行首失败前缀**（`未获取`/`错误：`/`查询失败`…），不扫全文——资讯正文里的「重整失败」「未找到相关公告」不是数据缺口。网页补查成功只消解 `slot == "web"` 的缺口，行情/财务缺口仍要如实披露。
9. **合规**：`disclaimer.py` 在流出口幂等补齐免责声明，不依赖 prompt。

WS 层把事件映射为 `chat.delta/trace/tool_start/tool_result/tool_retry/evidence/recommendation/done`；`session.resume` 按 `seq` 断线续传。`GENERAL_CHAT_PIPELINE` 仅支持 `v1`/`v2`，`core` 分支已下线（不经过本管道，会造成链路不一致）。

### 4. 股票对话 + 协调者调度

`WS /api/v1/chat/ws` 的 `mode=analysis` → `chat_service.py` → `agents/langchain_runtime/coordinator.py`：LLM 结构化路由输出 `none` / `data` / `sentiment` / `advisor` 组合 → 子 Agent 非流式顺序执行（带字数上限，core runtime 逐条推 `tool_call_*` 事件）→ 单一结果直推，多结果流式整合。会话与洞察落 `conversation`、`session_insight` 表。

标的抽取（`_extract_stock_info`）与快通道共用 `general_chat/entities.py`：代码正则覆盖沪深主板/创业板/科创板/北交所（`60/68/00/30/83/87/88/43`），名称解析走 `stock_resolver`（不硬编码名单），本句无新标的时按「页面前缀标的 → 历史最近一条含代码的用户消息」回填，避免多轮追问断链。

### 5. 数据源工具注册表

`agents/langchain_runtime/tool_registry.py` 是工具的唯一登记处。每个 `ToolDescriptor` 声明 `capabilities`、`requires_env`、`freshness`、`best_for`、`not_for`、`fallback`、`examples`、`risk_notes`，运行时会拼进提示词供模型选工具。当前登记 6 个：`current_time`、`tavily_search`、`mx_search`、`mx_data`、`structured_market_data`、`buffett`。

### 6. 个股深度报告（模板化研报）

`POST /api/v1/report/jobs` → `api/report.py` → `services/report_job_service.py`（并发 2 线程池 + 同股票同日去重）→ `services/report_service.py` 采集 14 个数据块聚合成 ReportSnapshot（落 `data/reports/{code}/{as_of}.json`）→ `services/report_analysis_service.py` 逐章生成 AI 分析正文（落 `{as_of}.analysis.json`）→ `services/report_renderer.py` + `templates/report/report.html.j2` 渲染 HTML（落 `outputs/reports/`）。前端 `StockAnalysis.vue` 深度报告 Tab 轮询 `GET /report/jobs/{id}` 观察 `collecting` → `analyzing` → `rendering`。

报告分三层，边界不要混：

1. **数据层**（`report_service`）：14 块 = 宏观/行情/K线/指标/财务/三大报表/资金流/股东/主营/股权事件/机构研究/同业对比/业绩预告/资讯。行情类按 as_of 当日复用，季度级按报告期（quarter_key）复用。新增数据入口时加进 `_FETCHERS`，并确认 `_period_of` 能提取报告期。
2. **决策层**（`report_job_service._build_decision_set`）：评分卡 + 目标价 + 风险门，全部代码计算。评分卡复用 `agents/langchain_runtime/deep_research/scoring.py`。缺失维度不计入总分，总分按有效权重折算回百分制并输出 `coverage_pct`；覆盖率 <60% 时档位封顶「中性」，风险门同步禁止买入类结论。估值维度优先用同行业中位（`peers` 块），无同业数据才回退绝对 PE。
3. **写作层**（`report_analysis_service` + `report_prompts`）：按 Step 0-8 + 第 9 章分 10 章调 LLM，只写分析不改数字。单章失败记入 `failed` 不影响其它章；全部失败返回 None，报告降级为纯数据版并在页面标注。推理模型需留足 `max_tokens`（当前 100000，只约束上限不计费；空正文同额度重试一次），且必须流式累积——非流式 invoke 在思考链吃满额度时会返回空 content。

### 7. 推荐与买入建议

`general_chat/router.py` 判为 `recommend` 时 → `tools/recommend.py`（提取行业词与 PE/ROE 条件）→ `services/recommend_service.py`：

- `recommend_stocks()`：`screener_service.screen_stocks()` 取候选池（**不新增数据源、不另开线程池**，复用全局限速队列）→ 归一化字段映射成 `quote`/`metrics` 调 `deep_research/scoring.py` 的 `compute_score_card` 打分 → top-N。条件解析失败时退回全市场快照并在 `degraded` 说明原因。
  - **准入看维度不看覆盖率**：`short_term_strength` 与 `valuation` 都可得即参与排序（`_RANKABLE_DIMENSIONS`）。批量粗筛天然缺财务/技术/概况，套用深研的 60% 覆盖率门槛会让每行都被丢弃、恒定返回空列表；`coverage_pct` 只作披露字段。
  - **指标取数按候选键**：快照归一用短键（`ROE`/`市盈率`），财务过滤写入的是指标全名（`净资产收益率(ROE)`/`归属母公司净利润增长率`），`_first_num()` 两者都兜。
  - **候选池排序键必须与评分维度无关**（`_CANDIDATE_SORT="成交额"`），否则 top-N 退化成当日涨幅榜。排序键缺列时 `screen_stocks` 返回 `sort_by=None`，由本服务写入 `degraded`，不静默换维度。
- `build_buy_advice()`：`market_service.get_stock_history(code, days=30)` → ATR(14)/MA20/BOLL 计算建议区间、仓位（风险偏好映射且受 `max_position` 约束）、止损、持有周期。日 K 不足 20 根、**现价低于 MA20**、ATR 不可算时**只给观察条件、不给区间**；止损只由 `price - 2×ATR` 决定（不叠加 MA20，避免止损高于现价），区间上下界统一排序。
- 出口：pipeline 发 `{"type": "recommendation"}`（WS 侧由 `chat.{type}` 兜底映射为 `chat.recommendation`），前端 `ChatRecommendation.vue` 渲染；免责文案取自事件 payload，不在前端硬编码第二份。
- 近似回测：`scripts/backtest_recommend.py --save` 落 `quality_check_results`。无历史快照，存在前视偏差，仅用于发现明显异常。

## 构建与开发命令

```bash
# Python 依赖（仓库根 requirements.txt 仅聚合 backend/requirements.txt）
pip install -r requirements.txt

# 后端（仓库根执行；开发端口须为 8000，与 vite proxy 一致）
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload

# 前端
cd frontend && npm install && npm run dev    # http://localhost:5173，/api 代理到 8000
cd frontend && npm run build                 # 产出 frontend/dist，供 SPA 托管与 exe 打包使用

# 测试（必须在 backend/ 下执行；Windows 用仓库 .venv 的解释器）
cd backend && ../.venv/Scripts/python.exe -m pytest -q

# 一体化运行 / 打包
python run_exe.py                            # 等价于用 app.main 起服务
python scripts/build_exe.py                  # 输出 dist_exe/；--check 仅检查环境，--rebuild-frontend 强制重建前端

# Docker（前端 8080 / 后端仅 127.0.0.1:8000 / PostgreSQL 与 Redis 不映射宿主机）
bash scripts/make_deploy_bundle.sh           # 本地生成部署包 → .local/deploy/*.tar.gz
bash deploy.sh                               # 服务器上一键构建启动（含健康等待）
bash update.sh <包路径> [frontend|backend]    # 服务器上迭代更新（覆盖源码，不覆盖 .env）
docker compose up -d --build                 # 跳过脚本直接启动（.env 必须已存在）
```

- **Docker 编排约定**：`backend` 通过 `env_file: .env` 取环境变量（镜像内不再 COPY `.env`，密钥不落镜像层）；`DATABASE_URL` / `DATA_DIR` / `CACHE_BACKEND` 由 compose `environment` 覆盖。`./data` → `/app/data`、`./outputs` → `/app/outputs` 已挂载，容器重建不丢缓存与报告产物。`frontend/nginx.conf` 必须保留 WebSocket 升级头与 `proxy_buffering off`，否则聊天与流式输出失效。

- **必须用仓库虚拟环境跑测试**（`../.venv/Scripts/python.exe -m pytest -q`）。系统 Python 若缺 `pytest-asyncio`，4 个 `async def` 用例会以「未知 mark」假失败，且 `asyncio_mode` 配置失效。
- `agents/tests/test.py` 是需要 yfinance 的手工脚本，不在 pytest 采集范围内，勿放进 `backend/tests/`。
- 当前基线（261 用例）：257 passed / 4 failed。既有失败为 `test_agent_core_runtime.py::test_tool_registry_context_includes_selection_contract_fields`，以及 `test_langchain_runtime.py` 中 3 例（structured_market_data 格式化 ×2、sector 用例真调 LLM 偶发）。修改前先确认失败是否与本次改动相关，不要为了「变绿」顺手改测试。
- 规划器回归集在 `backend/tests/test_planner_regression.py`，用例数据在 `agents/tests/planner_regression_cases.py`，不依赖 LLM。

## 编码风格与命名约定

- Python 3.10+，4 空格缩进；新文件优先 `from __future__ import annotations` 并写模块级 docstring（`backend/` 用中文，`agents/langchain_runtime/` 用英文）。
- 后端分层严格：`api/` 只做参数校验与响应封装，业务全在 `services/`；模型统一继承 `models/database.py` 的 `Base`。
- 响应统一用 `app/utils/response.py` 的 `success_response` / `error_response`，结构为 `{code, message, data}`；`code=0` 成功，非 0 为业务错误码。
- 流式事件统一走 `core/events.py` 与 `event_adapter.py` 产出 NDJSON，不要在业务文件里手写 `json.dumps` 拼格式。
- 命名：后端 snake_case；服务 `<domain>_service.py`、API `<domain>.py`、模型 `<entity>.py`；前端组件 `PascalCase.vue`、store `useXxx.js`、工具函数 camelCase；路径别名 `@` → `frontend/src`。
- 异常快速暴露，不做静默兜底。确需降级处（仪表盘预热、妙想额度耗尽、限流）必须打日志，并把降级状态回传前端（`_mx_meta` 等字段）。
- 注释仅解释非显然逻辑，用中文，不复述代码。
- 仓库未配置 lint / formatter（无 ruff、eslint、prettier），沿用相邻文件既有风格。

## 配置与环境

- 复制 `.env.example` 为 `.env`；**`.env` 含真实密钥，禁止提交**。开发模式从仓库根读 `.env`；exe 模式从可执行文件同级目录读取（`override=True`）。
- **LLM**：`LLM_PROVIDER`（`dashscope-compatible` / `dashscope-native` / `openai-compatible`）、`DASHSCOPE_API_KEY`、`DASHSCOPE_MODEL`、`LLM_MODEL_ID`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_TIMEOUT`（实际生效 `max(该值, 180)`）、`BUFFETT_MAX_REFLECTIONS`。
- **数据源**：`MX_APIKEY`、`MX_API_URL`、`MX_CACHE_TTL_SECONDS`（默认 600）、`MX_REPLAY_FIXTURES`、`MX_FIXTURE_DIR`、`TAVILY_API_KEY`（`tavily_search` 需要）、`QUALITY_RECORD_ENABLED`、`AK_CAPTURE_FIXTURES` / `AK_REPLAY_FIXTURES` / `AK_FIXTURE_DIR`、`AKSHARE_MAX_WORKERS`（默认 4）、`AKSHARE_CALL_TIMEOUT`（默认 45s）、`AKSHARE_THROTTLE_MAX_WAIT`（代码默认 30s，`.env.example` 注释写 15s）、`AKSHARE_SLOW_MAX_WORKERS`（默认 2）、`AKSHARE_SLOW_BREAKER_SECONDS`（默认 900s）。
- **缓存**：`CACHE_BACKEND`（`memory` 默认 / `redis`）、`CACHE_KEY_PREFIX`、`CACHE_COMPRESS_THRESHOLD`（默认 65536 字节）、`REDIS_HOST` / `REDIS_PORT` / `REDIS_DB` / `REDIS_PASSWORD`。`CACHE_BACKEND=redis` 时 akshare 各数据集按各自 TTL 额外落 L2（财务 6h、股东/档案 24h、快照 240s、资讯 600s、个股日 K 300s、分时 120s），Redis 任何异常自动降级为纯 L1，不向上抛。
- **服务与存储**：`BACKEND_HOST`、`BACKEND_PORT`（开发 8000 / exe 默认 5174）、`BACKEND_DEBUG`、`FRONTEND_PORT`、`FRONTEND_DIR`、`DATABASE_URL`、`DATA_DIR`。
- **端口联动**：改 `BACKEND_PORT` 必须同步 `frontend/vite.config.js` 的 `proxy['/api'].target`；改后端缓存 TTL 宜同步前端 `VITE_DASHBOARD_CACHE_MS`（见 `frontend/src/views/Dashboard.vue`）。
- **不应提交**：`.env`、`.jwt_secret`、`data/*`、`frontend/dist/`、`frontend/node_modules/`、`dist_exe/`、`outputs/reports/`、`backend/fixtures/*/*.json|csv`、`.superpowers/`、`.workbuddy-ai/`、`*.txt`（`requirements.txt` 除外）。`.local/` 目前未纳入 `.gitignore`，提交前必须自行确认。

## 架构概览

- **两层数据通路**：结构化行情/财务/选股/自选/模拟交易 → `services` → akshare 主 + 妙想兜底；生成式分析 → `agents/langchain_runtime` → LangChain Agent（工具来自 `tool_registry`）。
- **缓存分层**：L1 `services/mx_timed_cache.py`（进程内 TTL，跨请求共享）、L2 `services/redis_cache.py`（`CACHE_BACKEND=redis` 时启用，异常静默降级）、磁盘 `services/stock_file_cache.py`（`data/stock_cache/` 每股票每数据集一个 JSON，便于 grep）；前端仪表盘另有 `localStorage` 缓存。
- **单例与生命周期**：`main.py` 的 `lifespan` 依次注入事件循环引用、校验配置、`init_db()` 建表、后台线程预热仪表盘缓存（`dashboard_warmup.py`）。
- **认证**：JWT 已接入（`api/auth.py`、`services/auth_service.py`、`dependencies/auth.py`）。需要用户身份的接口用 `get_current_user` 依赖，业务表用 `current_user_id()` 转字符串 ID。service 层不得给 `user_id` 留 `= "default"` 缺省值（曾导致自选股/模拟交易全站共用一份数据），拿不到用户 ID 应直接报错。`JWT_SECRET_KEY` 未配置时自动生成随机密钥并落盘 `.jwt_secret`（已 gitignore）；多实例/容器部署必须显式配置。
- **前端托管**：`FRONTEND_DIR/index.html` 存在时，后端挂载 `assets/` 并对非 `/api` 路径回退 SPA；`index.html` 带 `no-store` 头，避免升级后引用过期 hash chunk。
- **LLM 与可观测性**：`llm_factory.py` 优先 DashScope 兼容通道、OpenAI-compatible 兜底并懒加载；`middleware.handle_tool_errors` 包裹所有工具；`observability` 打印结构化 JSON 日志，便于排查 Agent 轮次与超时。
- **限速与降级**：akshare 侧并发/超时/限速排队全部有上限，超限直接抛错而非排队等待；妙想侧额度耗尽降级到过期缓存并在 meta 标注。

## 项目专属 Agent 说明

- 改 `agents/langchain_runtime/` 后必须运行 `cd backend && ../.venv/Scripts/python.exe -m pytest -q`，并对照上文「当前基线」判断是否引入回归；不要顺手改既有失败用例。
- **新增工具三步**：实现 `tools/<name>.py`（导出 `xxx_query` 与 LangChain `xxx_tool`）→ 在 `tool_registry.py` 登记完整契约字段（含 `requires_env`、`fallback`、`examples`）→ 若属于通用聊天，加入 `general_chat_tools()`。
- **新增接口**：`api/<domain>.py` 建 router（prefix 不含 `/api/v1`）→ `main.py` 注册 `prefix="/api/v1"` → 业务写入 `services/`。不要在 `api/` 里直接调数据源。
- **新增前端页面**：`views/Xxx.vue` → `router/route-loaders.js` 增加 loader 并在 `ALL_ROUTE_LOADERS` 注册 → `router/index.js` 添加路由，保持分包懒加载。
- **数据源改动遵循「先缓存后远端」**：读缓存 → 命中即返回 → 未命中调 akshare/妙想 → 写回缓存；失败时明确降级，并在响应里标注来源与是否过期。
- **临时/中间产物写入 `.local/`**（禁止提交），或使用会话临时目录；对话结束前清理测试用临时文件。
- 涉及架构或流程的重大改动，同步更新本文件与 `docs/` 下对应设计文档；只写现状，不记流水账、不保留与代码不符的历史叙述。
- 不要在代码或文档中写入真实 API Key、账号密码或内网地址；妙想/akshare 响应样本仅以脱敏 fixture 形式留在 `backend/fixtures/`。
