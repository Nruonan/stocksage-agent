# 智能股票分析助手

基于 **LangChain + DashScope(Qwen)** 的 A 股投资分析工具，整合行情数据、财务分析、新闻舆情、智能选股、模拟交易与模板化深度研报，提供数据驱动的投资决策辅助。

行情与财务主链路走 **akshare**（免 Key），东方财富妙想 API 作为兜底数据源与选股/自选/模拟交易接口。**当前仅支持 A 股**（6 位代码，港股/美股能力已下线）。

> ⚠️ **免责声明**：本工具所有分析结果仅供参考，**不构成任何投资建议**。投资有风险，入市需谨慎。

---

## 功能特性

| 模块 | 特性 | 状态 |
|------|------|------|
| 📊 **市场行情** | 个股实时行情、指数行情、板块行情（akshare 主链路，妙想兜底） | ✅ |
| 📈 **财务分析** | 财务指标、公司概况（描述列表排版）、十大股东（多形态表格解析） | ✅ |
| ⚡ **股票分析体验** | 优先加载行情与图表，财务/概况/股东异步加载 | ✅ |
| 📐 **技术指标** | MACD / KDJ / RSI / BOLL 计算与信号解读，K 线叠加与独立指标图 | ✅ |
| 🗣️ **AI舆情分析** | AI 自动搜索资讯并分析市场舆情，流式输出分析结果 | ✅ |
| 📉 **AI数据分析** | AI 自动查询行情/财务数据并生成分析报告，流式输出 | ✅ |
| 💬 **通用聊天** | 独立入口 `/chat`，WebSocket 流式；确定性意图路由 + 惰性工具调度，自动接入用户偏好与会话上下文 | ✅ |
| 📰 **新闻资讯** | 金融资讯搜索、热点快讯浏览 | ✅ |
| 🔍 **智能选股** | 多条件组合筛选（行情+财务双维度），结果行可直接加自选 | ✅ |
| 🏛️ **巴菲特评估** | 价值投资框架，LangChain 反思流程流式生成报告，支持下载 Markdown | ✅ |
| 📄 **深度研究报告** | 14 块数据采集（含宏观/同业/业绩预告）+ 评分卡/目标价/风险门代码算分 + AI 分 10 章撰写正文（Step 0-8 + 第 9 章，约 3-5 分钟）+ 结论先行卡与 K 线/四指标图，产出可下载的交互式 HTML | ✅ |
| ⭐ **自选股** | 妙想自选增/删/查；股票分析页与智能选股结果行「加自选」；移除需二次确认 | ✅ |
| 🏠 **仪表盘** | 启动三线程并行预热（指数/自选/热点），自选直接使用 API 返回价格数据 | ✅ |
| 💰 **模拟交易** | 模拟买入/卖出/撤单、持仓管理、收益曲线；下单/卖出二次确认防误触 | ✅ |
| 📝 **历史记录** | AI舆情/AI数据/巴菲特/AI对话 四种分析历史按天存储；流式关键事件与最终产物分表记录，支持查看/删除 | ✅ |
| 💾 **缓存体系** | L1 进程内 TTL + 可选 Redis L2 + 每股票独立 JSON 文件缓存（当日免刷新，支持 grep 检索） | ✅ |
| 🧠 **记忆系统** | 每日首启日期追踪，日切重新拉取仪表盘快照；数据持久化至 `data/memory/`（JSON，非 LangChain checkpointer） | ✅ |
| 🔐 **用户认证** | 注册/登录 + JWT，自选股、模拟交易、偏好、历史按用户隔离 | ✅ |
| 🧪 **数据质量** | 质量检查记录、问题清单、趋势与告警；降级数据计入 `CACHE_STALE` 罚分 | ✅ |
| 🔎 **全文检索** | 跨分析历史、对话消息与文件缓存的全文检索，返回命中片段与上下文 | ✅ |
| ⚙️ **偏好设置** | 风险承受度、投资风格、投资期限、收益目标、仓位/回撤、通知、界面偏好完整配置 | ✅ |
| 🐳 **Docker 部署** | 一键容器化部署，前后端分离 | ✅ |
| 📦 **exe 打包** | PyInstaller 打包为独立 exe，免安装 Python/Node.js | ✅ |

---

## 项目亮点

- **双数据通路**：结构化行情/财务/选股/自选/模拟交易由 `backend/app/services/*` 直连数据源（akshare 主 + 妙想兜底），**不经过 Agent**；生成式分析由 `agents/langchain_runtime/*` 驱动 LangChain Agent
- **通用聊天流水线**：`WS /api/v1/chat/ws` 唯一入口，`general_chat/pipeline.py` 串联确定性意图路由 → 语义规划 → 工具计划 → 惰性执行 → 证据聚合 → 流式合成；行情+财务齐备时自动跳过资讯类冗余工具（`GENERAL_CHAT_LAZY_TOOLS` 可回退全量）
- **协调者调度**：股票对话 `mode=analysis` 走 `coordinator.py`，LLM 结构化路由输出 `none`/`data`/`sentiment`/`advisor` 组合，子 Agent 非流式顺序执行，单维度直推、多维度流式整合
- **流式 AI 分析**：舆情、数据分析、巴菲特评估均以 NDJSON 流式输出，统一事件协议由 `core/events.py` 与 `event_adapter.py` 产出
- **深度研报三层解耦**：数据层 14 块聚合 → 决策层代码算分（评分卡/目标价/风险门，覆盖率 <60% 封顶中性）→ 写作层逐章 LLM 只写分析不改数字
- **数据源治理**：akshare 进程级分组限速、超时与排队上限、限流分组熔断；日 K 缓存键不含时间区间并从 1990 年起全量拉取，过期后按最后交易日增量合并；降级数据带 `from_cache`/`stale_seconds` 供质量层判罚
- **缓存分层**：L1 进程内 TTL（`mx_timed_cache`）、L2 Redis（`CACHE_BACKEND=redis`，异常自动降级）、磁盘 JSON（`data/stock_cache/`）
- **巴菲特价值投资框架**：集成完整价值投资分析体系（8 份参考文档），LangChain 反思流程按 `BUFFETT_MAX_REFLECTIONS` 迭代优化评估报告
- **LangChain 能力内置**：DashScope 优先模型工厂、OpenAI-compatible 兜底、工具注册表契约字段、工具错误中间层、结构化路由 schema 与流式事件适配
- **多用户隔离**：JWT 认证 + `current_user_id()` 贯穿业务表，自选股/模拟交易/偏好/历史互不可见
- **操作安全防护**：模拟交易下单/卖出、自选股移除等危险操作均需二次确认

---

## 技术栈

| 层级 | 技术 | 版本 |
|------|------|------|
| 前端 | Vue3 + Element Plus + ECharts + Pinia | 3.x / 2.x / 5.x / 2.x |
| 后端 | FastAPI + Uvicorn | 0.110+ |
| 数据库 | PostgreSQL (SQLAlchemy 2 + asyncpg) | 16+ |
| 缓存 | 进程内 TTL / Redis（可选 L2） | Redis 7+ |
| 智能体 | LangChain | 1.x |
| LLM | DashScope(Qwen) / OpenAI 兼容 API | — |
| 金融数据 | akshare（主）+ 东方财富妙想 API（兜底） | — |

---

## 快速开始

### 环境要求

- Python ≥ 3.10
- Node.js ≥ 18
- PostgreSQL ≥ 16（本地开发需可连接的实例；compose 中的 postgres 仅容器内网访问）
- Redis ≥ 7（可选，仅 `CACHE_BACKEND=redis` 时需要）
- Docker ≥ 24（可选，生产部署）

### 配置环境变量

复制 `.env.example` 为 `.env` 并填入密钥。**本地开发请保持 `BACKEND_PORT=8000`**（与 `frontend/vite.config.js` 代理一致）；exe 打包运行可改为 `5174`。常用项如下（完整说明见 `.env.example` 内注释）：

```env
# LLM（默认走 DashScope 兼容通道）
LLM_PROVIDER=dashscope-compatible
LLM_MODEL_ID=qwen-plus
LLM_API_KEY=your-dashscope-api-key
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1

# 可选：DashScope 原生通道（仅 LLM_PROVIDER=dashscope-native 时使用）
# DASHSCOPE_API_KEY=your-dashscope-api-key
# DASHSCOPE_MODEL=qwen-plus

# 可选：单次请求超时（秒）；后端实际取 max(该值, 180)，避免多轮 Agent 过早断开
# LLM_TIMEOUT=180

# 巴菲特评估：可选反思轮数（见 .env.example 中 BUFFETT_MAX_REFLECTIONS）

# 东方财富妙想金融数据（选股/自选/模拟交易与兜底行情）
MX_APIKEY=your-mx-apikey
# 可选：MX_API_URL、MX_CACHE_TTL_SECONDS、本地回放 MX_REPLAY_FIXTURES 等

# PostgreSQL（与 docker compose 默认值一致）
DATABASE_URL=postgresql+asyncpg://stocksage:stocksage@localhost:5432/stocksage

# 缓存后端：memory（默认，纯进程内）/ redis（额外启用 L2，异常自动降级）
# CACHE_BACKEND=memory

# 服务端口：开发模式未设置时后端默认为 8000；PyInstaller exe 未覆盖时默认为 5174
# 若修改 BACKEND_PORT，请同步修改 frontend/vite.config.js 中 dev server 对 /api 的 proxy.target
```

> 💡 DashScope API: https://dashscope.console.aliyun.com  
> 💡 妙想 API: https://dl.dfcfs.com/m/itc4  
> 💡 `JWT_SECRET_KEY` 未配置时会自动生成并落盘 `.jwt_secret`（已 gitignore）；多实例/容器部署必须显式配置。

### 本地开发启动

**后端**：

```bash
# 安装依赖（与下面等价：也可在仓库根目录执行 pip install -r requirements.txt）
pip install -r backend/requirements.txt

# 启动服务（从项目根目录）
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```

API 文档：http://localhost:8000/docs

**前端**：

```bash
cd frontend
npm install
npm run dev
```

前端界面：http://localhost:5173（开发模式自动代理 /api 到后端 8000 端口）

首次启动时后端 `lifespan` 会自动建表；访问 `/login` 注册账号后即可使用用户态功能（自选、模拟交易、历史、对话等需 JWT；行情/资讯等公共接口可直接访问）。

### Docker 部署

```bash
docker compose up -d
```

- 前端：http://localhost:8080（`WEB_PORT` 可覆盖）
- 后端 API：http://127.0.0.1:8000/docs（`API_PORT` 可覆盖，仅绑定本机；对外统一走前端 80）
- PostgreSQL / Redis 仅容器内网访问，不映射宿主机端口；`CACHE_BACKEND=redis` 已由 compose 配置

详细部署说明见 [DEPLOY.md](./DEPLOY.md)

### exe 独立打包部署

将前后端打包为一个独立 `.exe` 文件，无需安装 Python/Node.js 即可运行。

#### 环境要求

| 组件         | 用途             | 仅打包时需要？ |
| ------------ | ---------------- | :------------: |
| Python 3.10+ | PyInstaller 打包 |       是       |
| Node.js 18+  | 前端构建         |       是       |
| PyInstaller  | Python → exe     |       是       |


#### 一键打包

```bash
# 1. 安装打包依赖
pip install pyinstaller

# 2. 执行打包脚本（从项目根目录）
python scripts/build_exe.py
```

### 运行效果

由于加载的数据比较多，最好等待数据预热后再进入界面，并且由于东方财富限制，**不能挂梯子**，不然会失败。

> 界面截图未随仓库分发；本地启动后可自行截图，或放入 `outputs/screenshots/` 供文档引用。

---

## 项目结构

```
智能股票分析器/
├── README.md
├── README_EN.md
├── AGENTS.md                     # 贡献者与 AI 编码代理指南（结构/工作流/约定）
├── DEPLOY.md                     # 部署文档
├── requirements.txt              # 根目录聚合依赖（指向 backend/requirements.txt）
├── run_exe.py                    # exe 打包运行入口
├── scripts/
│   ├── build_exe.py              # PyInstaller 打包脚本
│   └── backtest_recommend.py     # 推荐结果近似回测（存在前视偏差）
├── data/                         # 运行时数据（自动创建，不入库）
│   ├── stock_cache/              #   文件缓存（每只股票独立 JSON）
│   ├── memory/                   #   记忆系统状态（dashboard_state.json 等）
│   └── reports/                  #   深度报告快照（{code}/{as_of}.json）
├── outputs/reports/              # 深度报告 HTML 产物（运行时生成）
├── docs/                         # 架构剖析、设计方案、路线图
├── backend/                      # 🖥️ 后端 FastAPI
│   ├── app/
│   │   ├── main.py               #   应用入口 + 生命周期（建表、缓存预热）
│   │   ├── config.py             #   Settings 单例（.env、路径、JWT 密钥）
│   │   ├── api/                  #   API 路由（prefix 不含 /api/v1）
│   │   │   ├── chat_ws.py        #     AI 对话 WebSocket（唯一聊天入口）
│   │   │   ├── auth.py           #     注册 / 登录 / 当前用户
│   │   │   ├── report.py         #     深度报告任务（创建 / 轮询 / HTML 产物）
│   │   │   ├── sentiment.py      #     AI 舆情流式
│   │   │   ├── data_analysis.py  #     AI 数据流式
│   │   │   ├── agent_api.py      #     舆情 / 数据流式兼容路径
│   │   │   ├── history.py        #     分析历史 CRUD
│   │   │   ├── quality.py        #     数据质量检查
│   │   │   ├── search.py         #     历史全文检索
│   │   │   ├── insights.py       #     会话洞察
│   │   │   ├── cache_api.py      #     文件缓存管理 / grep 搜索
│   │   │   └── ...               #     market/financial/news/screener/watchlist/simulation 等
│   │   ├── services/             #   业务逻辑层
│   │   │   ├── akshare_service.py   # 主数据源（限速 / 缓存 / 降级）
│   │   │   ├── chat_service.py      # 对话调度（通用流水线 / 协调者）
│   │   │   ├── chat_ws_hub.py       # WS 会话、事件缓冲与断线续传
│   │   │   ├── report_*.py          # 深度报告：采集 / 决策 / 写作 / 渲染
│   │   │   ├── mx_timed_cache.py    # L1 进程内 TTL 缓存
│   │   │   ├── redis_cache.py       # L2 Redis 缓存（可选）
│   │   │   ├── stock_file_cache.py  # 磁盘文件缓存（grep 搜索）
│   │   │   ├── memory_service.py    # 记忆系统（日切 + 仪表盘预热）
│   │   │   ├── screener_service.py  # 智能选股（直连 skills/mx-xuangu）
│   │   │   ├── watchlist_service.py # 自选股（直连 skills/mx-zixuan）
│   │   │   ├── simulation_service.py # 模拟交易（直连 skills/mx-moni）
│   │   │   └── ...                  # market / news / buffett / quality / auth 等
│   │   ├── models/               #   SQLAlchemy 异步模型（Base 在 database.py）
│   │   ├── dependencies/auth.py   #   get_current_user / current_user_id
│   │   ├── middleware/           #   全局异常处理 error_handler
│   │   ├── templates/report/     #   深度报告 Jinja2 模板
│   │   └── utils/                #   统一响应、妙想 HTTP/配额、fixture、单位换算
│   ├── scripts/                  #   运维脚本（drop_market_column、capture_*_fixture 等）
│   ├── tests/                    #   pytest 用例
│   ├── fixtures/                 #   数据源回放样本（本地生成，不入库）
│   ├── Dockerfile
│   └── requirements.txt
│
├── frontend/                     # 🎨 前端 Vue3
│   ├── src/
│   │   ├── views/                #   页面视图
│   │   │   ├── AuthView.vue      #     登录 / 注册
│   │   │   ├── Dashboard.vue     #     仪表盘（自选直接价格展示）
│   │   │   ├── StockAnalysis.vue #     股票分析（6 Tab，含深度报告）
│   │   │   ├── StockScreener.vue #     智能选股
│   │   │   ├── NewsCenter.vue    #     新闻资讯
│   │   │   ├── GeneralChat.vue   #     通用金融聊天（WebSocket）
│   │   │   ├── PreferenceSettings.vue# 用户偏好设置
│   │   │   └── Simulation.vue    #     模拟交易（二次确认）
│   │   ├── components/           #   公共组件
│   │   │   ├── StreamOutput.vue  #     流式输出通用组件
│   │   │   ├── AIAnalysisPanel.vue#    AI 分析面板
│   │   │   ├── ChatAssistant.vue #     对话助手（WS + 事件流）
│   │   │   ├── ChatEvidence.vue  #     证据卡片
│   │   │   ├── ChatRecommendation.vue# 推荐 / 买入建议卡片
│   │   │   ├── HistoryDrawer.vue #     历史记录抽屉
│   │   │   └── NewsDetailDrawer.vue#   新闻详情
│   │   ├── api/                  #   index.js（axios）+ chatWs.js（WS 封装）
│   │   ├── router/               #   index.js 路由表 + route-loaders.js 分包加载
│   │   └── store/                #   Pinia（useAuth / usePreferences）
│   ├── Dockerfile
│   ├── nginx.conf
│   └── package.json
│
├── agents/                       # 🤖 智能体层（AI 分析 / 对话）
│   ├── agent_system.py           #   统一 Agent 门面 + get_agent_system() 单例
│   ├── text_truncation.py        #   输出自然边界截断
│   ├── *_agent.py                #   兼容旧导入路径的 re-export 层（不含业务逻辑）
│   ├── tests/                    #   手工脚本与规划器回归用例数据（不参与 pytest）
│   └── langchain_runtime/        #   LangChain 实际运行内核
│       ├── llm_factory.py        #     DashScope 优先模型工厂，OpenAI-compatible 兜底
│       ├── coordinator.py        #     股票对话路由、结果整合
│       ├── tool_registry.py      #     工具唯一登记处（契约字段供模型选工具）
│       ├── sentiment.py          #     AI 舆情分析
│       ├── data_analysis.py      #     AI 数据分析
│       ├── advisor.py            #     投资顾问
│       ├── buffett.py            #     巴菲特价值投资评估
│       ├── middleware.py         #     工具错误中间层
│       ├── event_adapter.py      #     LangChain stream → NDJSON 事件
│       ├── disclaimer.py         #     流出口幂等补齐免责声明
│       ├── core/                 #     通用运行时：state→execution→evidence→reflection→synthesis
│       ├── general_chat/         #     通用聊天：router→planner→tool_plan→executor→evidence→prompts
│       ├── deep_research/        #     评分卡 scoring、估值 valuation、多分析师编排
│       └── tools/                #     LangChain 工具封装
│           ├── structured_stock_data.py # 行情/财务结构化数据
│           ├── mx_data.py        #       金融数据 → skills/金融数据
│           ├── mx_search.py      #       资讯搜索 → skills/资讯搜索
│           ├── tavily_search.py  #       联网搜索（需 TAVILY_API_KEY）
│           ├── recommend.py      #       推荐与买入建议
│           └── buffett.py / current_time.py
│
├── skills/                       # 🔧 东方财富妙想 Skill（业务 API 直连层）
│   ├── 金融数据/mx-data
│   ├── 资讯搜索/mx-search
│   ├── 智能选股/mx-xuangu
│   ├── 自选股管理/mx-zixuan
│   ├── 模拟组合管理/mx-moni
│   ├── 个股分析/                 #   个股分析手册（按 answer_shape 按需注入）
│   └── 巴菲特投资思维/           #   价值投资参考文档
│
├── docker-compose.yml
├── DEPLOY.md
└── .env.example
```

---

## API 路由概览

| 路由组 | 前缀 | 说明 |
|--------|------|------|
| Auth | `/api/v1/auth` | `POST /register`、`POST /login`、`GET /me`；用户态接口需 Bearer Token，行情/财务/资讯/选股为公开接口 |
| System | `/api/v1/system` | `GET /health`、`GET /config`；`POST /open-external-url` 供 exe 场景唤起本机浏览器 |
| Market | `/api/v1/market` | 个股行情、指数、板块、搜索 |
| Financial | `/api/v1/financial` | 财务指标、公司概况、股东 |
| Analysis | `/api/v1/analysis` | 历史查询兼容层：`POST /report/{code}` 已废弃返回 410 |
| News | `/api/v1/news` | 资讯搜索、热点快讯 |
| Screener | `/api/v1/screener` | 条件选股、筛选条件 |
| Watchlist | `/api/v1/watchlist` | 自选股增删查 |
| Simulation | `/api/v1/simulation` | 模拟交易（买卖/撤单/持仓/收益曲线） |
| Buffett | `/api/v1/buffett` | 巴菲特评估（流式生成，历史类型 `buffett`） |
| Preferences | `/api/v1/preferences` | 用户投资偏好 CRUD |
| **Chat** | `/api/v1/chat` | **唯一聊天入口** `WS /ws`：首帧 `auth`，事件 `chat.delta/trace/tool_start/tool_result/evidence/recommendation/done`，`session.resume` 按 `seq` 续传 |
| Sentiment | `/api/v1/sentiment` | AI 舆情 `POST /analyze/stream`（NDJSON） |
| Data analysis | `/api/v1/data-analysis` | AI 数据分析 `POST /analyze/stream`（NDJSON） |
| Agent（兼容） | `/api/v1/agent` | 同上语义：`POST /sentiment/stream`、`POST /data-analysis/stream` |
| History | `/api/v1/history` | 分析历史列表/详情/删除/清空；`type` 含 `sentiment`/`data_analysis`/`buffett`/`chat` |
| **Report** | `/api/v1/report` | 深度报告：`POST /jobs` 建任务、`GET /jobs/{id}` 轮询进度、`GET /output/{file}` 取 HTML |
| Quality | `/api/v1/quality` | 质量检查：个股、问题清单、趋势、汇总、告警 |
| Search | `/api/v1/search` | 全文检索：分析历史、对话消息、分析产物与文件缓存；`GET /session/{session_id}` |
| Insights | `/api/v1/insights` | 会话洞察：`GET /me`、`POST /rebuild`、`DELETE /me` |
| Cache | `/api/v1/cache` | 文件缓存 grep / 统计 / 清除 |

> 完整 Swagger 文档：开发默认 http://localhost:8000/docs（端口以 `.env` 中 `BACKEND_PORT` 为准）

---

## 智能体协作流程

### 通用金融聊天流水线（默认）

`WS /api/v1/chat/ws` → `services/chat_service.py` → `agents/langchain_runtime/general_chat/pipeline.py`：

```
用户消息（首帧 auth，后续 message）
    │
    ▼
意图路由（router.py，确定性；ROUTE_MIN_CONFIDENCE=0.6）
    ├── chat / concept  → 直答（跳过 planner 与工具）
    ├── recommend       → 推荐引擎（tools/recommend.py）
    └── fact / analysis → 语义规划
    │
    ▼
planner（slots + answer_shape）→ tool_plan（must / if_ok / optional）
    │
    ▼
executor：must 批优先执行 → sufficiency 判定是否补跑惰性步骤
    │  （行情+财务齐备时跳过资讯/联网类工具；GENERAL_CHAT_LAZY_TOOLS=0 可回退全量）
    ▼
evidence（条目带 slot / as_of / grade）→ prompts + 按需注入个股分析手册
    │
    ▼
LLM 流式合成 → disclaimer 幂等补免责声明 → WS 事件流
```

### 股票对话 + 协调者调度（`mode=analysis`）

```
用户对话消息
    │
    ▼
协调者（路由 LLM，结构化 JSON 输出）
    │ none → 一般对话（协调者 LLM 流式回复，或股票上下文引导）
    │ data / sentiment / advisor 或其组合
    ▼
子 Agent 顺序执行（非流式，带字数上限）
    ├── data → run_data_analysis
    ├── sentiment → run_sentiment
    └── advisor → 将已有 data/sentiment 摘要写入顾问提示 → run_advisor
    │
    ▼
面向用户的流式输出
    ├── 仅单一子 Agent → 直接推送该结果（截断至上限）
    └── 多 Agent → 协调者 LLM 流式整合为结构化答复
```

### 巴菲特评估流程

```
用户点击「生成巴菲特评估报告」
    │
    ▼
LangChain Buffett agent
    │ 收集行情/财务/舆情数据
    ├── 初始分析 → 护城河/管理层/安全边际
    ├── 自我反思 → 数据准确性/逻辑自洽性
    └── 迭代优化 → 完善报告
    │
    ▼
流式输出最终评估报告 + 自动保存历史
```

### 业务 API 与 Agent 分工

| 能力 | 实现路径 |
|------|----------|
| AI 舆情 / 数据分析 / 对话 / 巴菲特评估 | `agents/langchain_runtime/*` + LangChain（工具调用 / 反思流程 / 意图路由 / 协调者） |
| 个股深度报告 | `services/report_*`：数据层聚合 → 决策层代码算分 → 写作层逐章 LLM → Jinja2 渲染 |
| 智能选股 / 自选股 / 模拟交易 / 行情资讯查询 | `backend/app/services/*` → akshare / `skills/*`（妙想 API） |
| 用户偏好 / 认证 / 历史 / 质量检查 | `preference_service`、`auth_service`、`history_service`、`quality_service` + 对应路由 |

---

## 股票分析页结构

进入个股分析（`/analysis` 或 `/analysis/:code`，`:code` 可选）时，共 **6 个 Tab**：

| Tab | 内容 | 说明 |
|-----|------|------|
| 📊 行情图表 | ECharts K线（日K/分钟）+ 行情明细 + MACD/KDJ/RSI/BOLL | 优先加载 |
| 📈 财务数据 | 财务指标卡片 + 公司概况 + 十大股东 | 异步加载 |
| 🗣️ AI舆情分析 | AI 自动搜索资讯分析市场情绪 | 流式输出 |
| 📉 AI数据分析 | AI 查询行情/财务并生成报告 | 流式输出 |
| 🧠 巴菲特评估 | LangChain 反思流程优化评估 | 流式输出 |
| 📄 深度报告 | 14 块数据 + 评分卡/目标价/风险门 + 10 章 AI 正文 + 交互式 HTML 下载 | 任务轮询（约 3-5 分钟） |

通用金融聊天已独立为 `/chat` 页面（WebSocket 流式，见上文流水线），不再占用个股分析 Tab。各分析 Tab 均支持查看历史记录与下载报告。

---

## 缓存分层与文件缓存

| 层级 | 实现 | 说明 |
|------|------|------|
| L1 | `services/mx_timed_cache.py` | 进程内 TTL，跨请求共享；按数据集分级（快照 240s、财务 6h、股东/档案 24h、个股日K 300s、分时 120s） |
| L2 | `services/redis_cache.py` | `CACHE_BACKEND=redis` 时启用，跨进程/重启复用；Redis 异常自动降级为纯 L1，不向上抛 |
| 磁盘 | `services/stock_file_cache.py` | 每股票每数据集一个 JSON，当日免刷新，支持 grep 检索 |

股票数据文件缓存位于 `data/stock_cache/{股票代码}/`；若设置 `DATA_DIR`，则改为 `{DATA_DIR}/stock_cache/{股票代码}/`：

```
data/stock_cache/
  _index.json           # 主索引
  600519/
    quote.json          # 行情数据
    financial.json      # 财务指标
    profile.json        # 公司概况
    holders.json        # 十大股东
    sentiment.json      # 舆情分析
    news.json           # 相关资讯（如有）
```

- 当日缓存直接返回，不限小时数；跨天数据超 24h 自动过期
- 未命中时才调用 API 并自动写回文件；服务重启后缓存持久保留
- 支持 `GET /api/v1/cache/search?keyword=贵州茅台` grep 风格关键词检索

## 数据与记录存储

- 文件缓存：`data/stock_cache/`，每只股票独立目录，每类数据一个 JSON。
- 记忆系统：`data/memory/dashboard_state.json`（每日仪表盘快照与自选数量）、`session_insights.json`（会话洞察缓存）。
- 分析历史：PostgreSQL `analysis_history`，保存 AI 舆情、AI 数据、巴菲特、AI 对话的完整历史内容，按 `user_id` 隔离。
- 流式任务追踪：`analysis_runs` 记录一次分析任务，`analysis_events` 只存 meta/status/thinking/summary/error/done 等关键事件，完整正文存 `analysis_artifacts`。
- 深度报告：`report_jobs` 记录任务状态与进度；快照落 `data/reports/{code}/{as_of}.json`，AI 正文落 `{as_of}.analysis.json`，HTML 产物落 `outputs/reports/`。
- 会话：`conversation_sessions` / `conversation_messages` 保存对话与消息，`session_insights` 保存会话级洞察。
- 业务数据：`users`、`watchlist_items`、`simulation_accounts/orders/positions/trades`、`user_preferences`、`quality_check_results`，均按用户维度隔离。
- 旧版报告表：`analysis_reports` 仅作兼容查询，`POST /api/v1/analysis/report/{code}` 不再生成新报告。

---

## 认证与安全

- **JWT 认证已接入**：`api/auth.py`（注册/登录/当前用户）+ `dependencies/auth.py`（`get_current_user` / `current_user_id`）。用户态接口（自选、模拟交易、偏好、历史、洞察、报告任务、AI 分析、缓存管理）需 `Authorization: Bearer <token>`；行情、财务、资讯、选股等公共数据接口无需认证。WebSocket 首帧必须是 `auth`。
- **多用户隔离**：自选股、模拟交易、偏好、历史、会话、质量记录均按 `user_id` 隔离；service 层不得给 `user_id` 留缺省值。
- **密钥管理**：`JWT_SECRET_KEY` 未配置时自动生成并落盘 `.jwt_secret`（已 gitignore）；多实例/容器部署必须显式配置，否则各实例 token 互不认。`.env` 与 `.jwt_secret` 均禁止提交。
- **合规**：所有对话与报告出口由 `agents/langchain_runtime/disclaimer.py` 幂等补齐免责声明，不依赖提示词。

---

## 测试

```bash
# 必须在 backend/ 下执行；Windows 用仓库 .venv 的解释器（系统 Python 可能缺 pytest-asyncio）
cd backend && ../.venv/Scripts/python.exe -m pytest -q
```

当前基线：261 个用例，257 passed / 4 failed（既有失败：工具注册表契约 ×1、structured_market_data 格式化 ×2、sector 用例真调 LLM 偶发 ×1）。规划器回归集在 `backend/tests/test_planner_regression.py`，用例数据在 `agents/tests/planner_regression_cases.py`，不依赖 LLM。

---

## 未来计划

- [ ] 添加投资组合优化算法（马科维茨模型）
- [ ] 增加 A 股交易日历与节假日判断（用于更精确的缓存 TTL 分档）
- [ ] 添加策略回测引擎（现有 `scripts/backtest_recommend.py` 仅为近似校验，存在前视偏差）
- [ ] 分布式单飞锁：当前单进程部署依赖进程内 `_single_flight`，扩副本需补 Redis `SET NX`
- [ ] RAG 知识库（已暂缓，设计见 `docs/重构优化项.md`）

---

## 开发者文档

- [AGENTS.md](./AGENTS.md)：仓库结构、核心工作流、编码约定与 AI 编码代理约束
- [DEPLOY.md](./DEPLOY.md)：本地/容器化部署与端口说明
- `docs/`：Agent 架构剖析、通用聊天流水线、缓存与限流、数据质量闭环、深度研报等设计文档

---

## 贡献指南

欢迎提出 Issue 和 Pull Request！

### 开发流程

1. Fork 本仓库
2. 创建功能分支：`git checkout -b feature/your-feature`
3. 提交修改：`git commit -m "feat: 功能描述"`
4. 推送到分支：`git push origin feature/your-feature`
5. 创建 Pull Request

### 提交规范

| 类型 | 说明 |
|------|------|
| `feat` | 新增功能 |
| `fix` | 修复 bug |
| `docs` | 文档更新 |
| `style` | 代码格式调整（不影响功能） |
| `refactor` | 代码重构 |
| `test` | 测试相关 |
| `chore` | 其他修改（如依赖更新） |

### PR 自检清单

- [ ] 代码能够正常运行，没有报错
- [ ] 相关文档已更新（结构性改动同步 `AGENTS.md` 与 `docs/`）
- [ ] 有清晰的使用示例（如适用）
- [ ] 代码有适当的中文注释（仅解释非显然逻辑）
- [ ] 处理了常见的异常情况，降级路径有日志与状态回传

---

## 许可证

MIT License

---

## 作者

```
- GitHub: [@nruonan](https://github.com/nruonan)
- Email: nruonan6@163.com
```

---

## 致谢

- 感谢 [LangChain](https://www.langchain.com/) 提供的智能体框架
- 感谢 [DashScope](https://dashscope.console.aliyun.com/) 提供 Qwen 模型服务
- 感谢 [akshare](https://github.com/akfamily/akshare) 提供的开源金融数据接口
- 感谢 [Datawhale](https://www.datawhale.cn) 开源学习社区
- 感谢 [agi-queen](https://github.com/agi-now/buffett-skills/commits?author=agi-queen) 的开源 bft-skills
- 感谢东方财富妙想 API 提供的金融数据服务
- 感谢所有 GitHub 开源贡献者
