# 深度研究多智能体设计（Deep Research Multi-Agent）

> 状态：设计稿
> 适用代码：`agents/langchain_runtime/`、`backend/app/api/chat.py`
> 前置文档：`docs/general-chat-agent-pipeline-design.md`、`docs/Agent核心架构深度剖析.md`、`docs/langgraph-orchestration-design.md`（编排层）、`docs/context-memory-multi-agent-design.md`（上下文与记忆层）

---

## 一、结论先行

采用**双通道**，而不是把所有对话都变成多智能体：

```
用户输入
  ├─ 快通道 Fast（现有，秒级）   GeneralChatAdapter → AgentRuntime，单 Agent Plan-Execute
  └─ 深通道 Deep（新增，分钟级） 多智能体编排：Supervisor + 5 分析师 + 红队 + 综合写手
```

- **快通道不动**：日常问答、行情查询、单一事实性问题继续走 `general_chat` v2 管线，3~8 秒返回。
- **深通道新建**：个股深度研究、多标的对比、综合决策，走多智能体并行采集与交叉验证，2~4 分钟返回（或异步任务）。

### 为什么这里确实需要多智能体

不是为了"看起来先进"，有四条硬理由：

| 理由 | 说明 |
|---|---|
| **分析维度天然可分** | 基本面 / 技术面 / 资金面 / 舆情 / 产业链，各自的数据源和工具集几乎不重叠，是真并行，不是假并行 |
| **单上下文装不下** | 一次深度研究需要 30+ 张数据表、公告、研报、日 K 线，原始数据远超单次上下文，必须分而治之 |
| **需要独立反方** | 红队智能体的价值来自"不知道主分析师的推理过程"；同一上下文里的自我批评不可靠 |
| **失败隔离** | 舆情源挂了不应该让整份基本面分析报废；每个 agent 独立降级 |

### 代价（必须承认并约束）

- 延迟：并行采集 + 串行仲裁，预计 P50 90s / P95 240s（构成见 8.2）；
- 成本：token 约为快通道的 8~15 倍；
- 一致性：多来源结论可能冲突，必须有仲裁规则，不能放任"各说各话"。

**因此深通道必须满足三条约束：显式触发、预算硬上限、结论必须收敛。** 见第六、八节。

---

## 二、边界：什么时候走深通道

### 触发规则（三道闸门，全部满足才进）

| 闸门 | 条件 |
|---|---|
| G1 意图 | `target_type ∈ {single_stock, multi_stock}` 且 `answer_mode == deep_research` |
| G2 显式 | 用户点击「深度分析」按钮，或在消息中显式要求（"深度分析""出一份研究报告""全面看看"） |
| G3 预算 | 当前用户当日深通道配额未用尽；系统并发槽位可用 |

### 不进入深通道

- 单一事实查询（"茅台现在多少钱"）；
- 概念解释（"什么是 PEG"）；
- 盘口快问（"今天大盘怎么样"）；
- 任何未显式要求的对话。**默认永远走快通道。**

快通道的 planner 需要在 `PlannerDecision` 增加一个字段 `suggest_deep_research: bool`，仅用于在回答末尾给出"是否需要深度分析"的提示按钮，不自动进入。

---

## 三、架构总览

```
                        ┌──────────────────────────┐
UserRequest ───────────►│  DeepResearchOrchestrator │  (Supervisor)
                        │  · 拆解命题 → ResearchBrief│
                        │  · 分派任务 → AnalystTask  │
                        │  · 预算/超时/并发控制       │
                        └───────────┬──────────────┘
                                    │ 分派（并行）
        ┌───────────┬───────────┬───┴───────┬───────────┐
        ▼           ▼           ▼           ▼           ▼
   ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐
   │基本面   │ │技术面   │ │资金面   │ │舆情情绪 │ │产业链   │   每个 = 一个
   │Analyst │ │Analyst │ │Analyst │ │Analyst │ │Analyst │   AnalystAdapter
   └───┬────┘ └───┬────┘ └───┬────┘ └───┬────┘ └───┬────┘   + AgentRuntime
       │          │          │          │          │
       └──────────┴────┬─────┴──────────┴──────────┘
                       ▼
            ┌─────────────────────┐
            │  EvidenceBoard 黑板  │  统一 EvidenceItem，带 reliability/freshness
            │  （只写不互传上下文） │
            └──────────┬──────────┘
                       │ 全量读（只读快照）
        ┌──────────────┼──────────────┐
        ▼              ▼              ▼
  ┌───────────┐ ┌────────────┐ ┌──────────────┐
  │估值与决策   │ │红队 Reviewer│ │仲裁 Arbitration│  红队与决策互不可见
  │Valuation  │ │（反方）     │ │规则化冲突消解  │
  └─────┬─────┘ └─────┬──────┘ └──────┬───────┘
        └─────────────┴───────────────┘
                       ▼
              ┌─────────────────┐
              │ Synthesizer 综合 │  唯一对外输出
              └────────┬────────┘
                       ▼
                  NDJSON 流 / 报告
```

### 三个关键设计原则

1. **黑板模式，不互传上下文。** 分析师之间零通信，只通过 `EvidenceBoard` 交换结构化证据，避免 N² 上下文复制。**实现层由 `ContextAssembler` 的 audience 白名单强制**（见第四节末），不依赖 prompt 自律。
2. **每个智能体是一个标准 `AgentRuntime`。** 复用 `agents/langchain_runtime/core/runtime.py:22` 的七段式（memory→perception→planning→policy→execution→evidence→synthesis），只是 `synthesize` 阶段被替换为"产出 AnalystResult 而非回答用户"。
3. **只有 Synthesizer 面向用户。** 其他所有 agent 的产出都是结构化数据，不产生用户可见文本。

---

## 四、角色定义

| # | 角色 | tool 权限 | 数据源 | 输出 | 预算 |
|---|---|---|---|---|---|
| 0 | `Orchestrator` | 无 | 无 | `ResearchBrief` | 1 次 LLM，≤1500 tok |
| 1 | `fundamental` | structured_market_data, mx_search | akshare 财务/概况/主营 | 财务评分卡 + 3~5 条 evidence | 25s |
| 2 | `technical` | structured_market_data(technical), current_time | akshare 日K + 本地指标 | 信号表 + 关键位 | 20s |
| 3 | `capital` | structured_market_data(capital) | 资金流向/龙虎榜/融资融券/股东户数 | 筹码结论 + evidence | 25s |
| 4 | `sentiment` | mx_search, tavily_search | 公告/新闻/研报/行业 | 情绪分 + 事件时间轴 | 40s |
| 5 | `industry` | structured_market_data, mx_search | 主营构成 + 同业对标 | 产业链定位 + 对标表 | 30s |
| 6 | `valuation` | 只读 board | 聚合 | 三档目标价 + 盈亏比 + 情景 | 35s |
| 7 | `reviewer`（红队） | 只读 board | 聚合 | 反驳清单 + ≥3 条逻辑破坏条件 | 35s |
| 8 | `synthesizer` | 只读 board + 仲裁结果 | 聚合 | 最终回答 | 流式 |

**依赖关系（DAG）**

```
Batch 1（并行）：fundamental, technical, capital, sentiment, industry
Batch 2（并行）：valuation ← board,  reviewer ← board
Batch 3：arbitration（规则，无 LLM 或极小 LLM）
Batch 4：synthesizer（流式输出）
```

`valuation` 与 `reviewer` 并行但**互不可见**——这是红队有效性的前提，必须在编排层强制，不能只靠 prompt 约束。

### 上下文可见性（实现层强制）

角色表里的"互不可见"不能只靠 prompt 约束，由 `ContextAssembler` 的 `audience` 白名单强制（完整矩阵见 `docs/context-memory-multi-agent-design.md` 第四节）。三条落地规则：

- `audience="analyst:<dim>"` 永远匹配不到其他分析师的 `analyst_result`，只拿 `brief` + `preference` + 本维度 `stock_memory`；
- `reviewer` 只读 `evidence` 快照与结论摘要，拿不到 `scores` 的推导过程；
- `preference`（排除行业、最大仓位、风险承受度）对**所有角色**可见——红队必须知道硬约束才能判定越界。

### 各角色的输出契约

```python
class AnalystResult(BaseModel):
    agent: str
    status: Literal["ok", "partial", "failed"]
    scores: dict[str, float] = {}          # 如 {"financial_quality": 24.0, "growth": 18.5}
    verdict: str = ""                      # 一句话结论
    confidence: float = 0.0
    evidence_ids: list[str] = []           # 引用 board 中的证据 id
    gaps: list[str] = []                   # 本维度拿不到的数据
    duration_ms: int = 0
    token_usage: int = 0
```

---

## 五、黑板与状态模型

### EvidenceItem 复用现有结构

`agents/langchain_runtime/core/state.py:96` 已经定义了：

```python
class EvidenceItem(BaseModel):
    source: str
    category: str = "general"
    summary: str = ""
    raw_excerpt: str = ""
    source_kind: str = "general"      # akshare / mx / tavily / local_calc / knowledge
    freshness: str = "unknown"        # t0 / t1 / quarter / stale
    reliability: str = "medium"       # A / B / C
    relevance: str = "medium"
    confidence: float = 0.7
    gaps: list[str] = []
    metadata: dict = {}
```

深通道直接复用，只需新增 `id`、`producer`（哪个 agent 写入）、`as_of`（数据时点）三个字段。

### 新增结构

```python
class ResearchBrief(BaseModel):
    code: str
    name: str
    as_of: str                                   # 数据基准日
    question: str                                 # 用户原始命题
    horizon: Literal["short", "mid", "long"]      # 投资周期
    style: str                                    # 稳健/成长/趋势，来自用户偏好
    required_dims: list[str]                      # 必做维度
    optional_dims: list[str]                      # 预算允许才做
    deadline_seconds: int = 180
    token_budget: int = 160_000

class BoardSnapshot(BaseModel):
    brief: ResearchBrief
    items: list[EvidenceItem]
    coverage: dict[str, str]      # dim -> ok/partial/missing
    conflicts: list["Conflict"]

class Conflict(BaseModel):
    field: str                    # 冲突字段，如 "pe_ttm"
    values: list[dict]            # [{"producer":..., "value":..., "reliability":..., "as_of":...}]
    resolution: str = ""          # 裁决结果
    rule: str = ""                # 使用了哪条仲裁规则
```

### 引用纪律

- 每个 `AnalystResult.evidence_ids` 必须能在 board 中找到，找不到视为该 agent 失败（防编造）；
- Synthesizer 输出中的每个数字必须能回溯到 evidence id，否则不允许出现。

---

## 六、仲裁与收敛

多智能体最大的坑不是"能不能跑"，而是"结论打架时怎么办"。规则必须写死，不交给 LLM。

### 6.1 事实冲突（数值类）

| 规则 | 优先级 | 处理 |
|---|---|---|
| R1 | 高 | `reliability` 更高者胜（A > B > C） |
| R2 | 高 | 同级则 `as_of` 更新者胜 |
| R3 | 中 | 仍相同则取来源为 `akshare`/`local_calc` 者（结构化优先于文本） |
| R4 | 低 | 全部相同 → 保留首个，并把差异写入 `Conflict` 供最终答案标注 |

**绝对禁止**：让 LLM 在两个数字之间"选一个更合理的"。

### 6.2 结论冲突（判断类）

| 情形 | 处理 |
|---|---|
| 基本面看多 / 技术面看空 | 不消解，作为"分歧"显式呈现，并降低总置信度 0.1 |
| 分析师结论 vs 红队反驳 | 红队反驳必须被 Synthesizer 逐条回应，未回应的进入"风险点" |
| 分差 < 5 分 | 视为同档，按权重加权合并 |
| 分差 ≥ 5 分 | 保留双方分数，输出区间而非单点 |

### 6.3 收敛判据（满足即进入综合阶段）

```
1. required_dims 覆盖率 = 100%（partial 可接受，missing 不可接受）
2. 所有 Conflict 已裁决或已标记为"公开分歧"
3. 红队至少完成一轮，且反驳项已进入 Synthesizer 上下文
4. 未超 deadline
```

任一不满足 → 按第九节降级，**不允许死等**。

### 6.4 评分权重（来自方法论沉淀，写死在代码里）

```python
WEIGHTS = {
    "fundamental": 0.40,
    "capital":     0.20,
    "technical":   0.15,
    "sentiment":   0.15,
    "event":       0.10,
}
FINANCIAL_QUALITY = {   # 100 分制内部构成
    "financial_quality": 30,
    "industry_fit":      20,
    "elasticity":        20,
    "valuation":         15,
    "capital_structure": 10,
    "governance":         5,
}
```

分数由**代码计算**（因子 → 归一化 → 加权），LLM 只负责解释"为什么是这个分"。这样评分可复现、可回归测试。

---

## 七、事件协议

复用 `agents/langchain_runtime/core/events.py:17` 的 `runtime_event`，新增以下 name（`to_ndjson_event` 增加对应映射）：

| 事件 name | NDJSON type | stage | 前端用途 |
|---|---|---|---|
| `agent.started` | `trace` | `agent` | 显示"基本面分析师已启动" |
| `agent.completed` | `trace` | `agent` | 显示维度分数、耗时 |
| `agent.failed` | `trace` | `agent` | 显示降级原因 |
| `board.updated` | `trace` | `evidence` | 证据计数、覆盖率 |
| `arbitration.resolved` | `trace` | `arbitration` | 展示冲突与裁决 |
| `reviewer.challenged` | `trace` | `review` | 展示红队反驳 |
| `deep.budget.exceeded` | `status` | `budget` | 提示已降级 |

payload 示例：

```json
{"name":"agent.completed","stage":"agent","content":"基本面分析完成",
 "payload":{"agent":"fundamental","status":"ok","duration_ms":21000,
            "scores":{"financial_quality":24,"industry_fit":17},
            "evidence_count":4,"gaps":[]}}
```

前端 `TracePanel` 按 `stage` 分组渲染；现有 trace 渲染逻辑可复用，只需补 `agent` / `arbitration` / `review` 三个分组图标。

---

## 八、预算、并发与限流

### 8.1 硬约束：akshare 限流

`backend/app/services/akshare_service.py` 已有进程级串行限速（push2 间隔 2s、datacenter 0.6s）。这意味着：

- **不能靠提高并发来提速**。5 个分析师同时打 akshare 会被限流拖成串行，还增加失败率；
- 正确做法：**分析师的工具调用统一走限速队列**，并且 Batch 1 内部按数据源分组——financial 与资金面共用 datacenter 队列，就排在同一队列里；
- 缓存优先：`quote` / `financial` / `profile` / `holders` 命中有 TTL 的 `mx_timed_cache`（行情 120s、财务 6h、概况与股东 24h），不重复请求；

### 8.2 预算表

| 项 | 默认值 | 超限行为 |
|---|---|---|
| 总时限 `deadline_seconds` | 180 | 强制进入综合阶段，未完成维度标 `missing` |
| 总 token | 160k | 停止派发新任务 |
| 单 agent 时限 | 20~40s（见角色表） | 标 `partial`，其余继续 |
| Agent 最大并发 | 3 | 排队 |
| 单用户日配额 | 10 次 | 拒绝并提示 |

> 本表是**任务级**预算；每个角色实际可用的上下文 token 由 `ContextAssembler` 按 `audience` 分配（见 `docs/context-memory-multi-agent-design.md` 第五节），角色预算之和不得超过本节 `token_budget`。

### 8.3 实现方式

- 分析师并行用 `concurrent.futures.ThreadPoolExecutor`，与 `core/execution.py:48` 的 `execute_plan` 保持同一模式（同步 LLM 客户端，无需改 async）；
- 事件流是生成器：`DeepResearchOrchestrator.stream()` 返回 `Iterator[dict]`，与现有 `general_chat_stream` 完全同构，`backend/app/api/chat.py` 新增一个端点即可复用 NDJSON 传输；
- 若 P95 实测 > 180s，再改为异步任务：`POST /chat/deep/jobs` 返回 job_id，`GET /chat/deep/jobs/{id}/events` 拉流。**首期做长连接流式**（NDJSON over `StreamingResponse`，与现有 `/chat/general/stream` 一致），不引入任务队列。

---

## 九、失败与降级矩阵

| 场景 | 处理 |
|---|---|
| 单个分析师超时 | 标 `partial`，产出已有 evidence，其余继续 |
| 单个分析师异常 | 标 `failed`，`gaps` 记录，不影响其他维度 |
| 必做维度全部 missing | 不调 Synthesizer，返回"数据不足，无法出具深度分析"+ 缺失清单 |
| 红队失败 | 允许出结论，但强制降低置信度并在文末标注"未做反向验证" |
| 仲裁无法收敛 | 输出区间 + 显式分歧说明 |
| 超 deadline | 用已有 evidence 出结论，缺失项写入"信息缺口"章节 |
| 全链路异常 | 回落快通道 `general_chat_stream`，并告知用户"深度分析不可用，已降级为快速回答" |
| akshare 限流封禁 | 走已有过期快照 + `fallback_from` 标记，答案标注数据时点 |

---

## 十、与现有代码的映射

### 直接复用（仅 EvidenceItem 做向后兼容扩展）

| 现有能力 | 位置 | 在深通道的作用 |
|---|---|---|
| `AgentRuntime` | `agents/langchain_runtime/core/runtime.py:22` | 每个分析师的执行骨架 |
| `AgentState` / `EvidenceItem` | `agents/langchain_runtime/core/state.py:129` | 黑板条目的基础结构；扩展 `id` / `producer` / `as_of` 三个带默认值字段，不改动现有调用 |
| `execute_plan` / `build_tool_batches` | `agents/langchain_runtime/core/execution.py:48` | agent 内部工具并行 |
| `apply_policy` | `agents/langchain_runtime/core/policy.py` | 权限与环境校验 |
| `runtime_event` / `to_ndjson_event` | `agents/langchain_runtime/core/events.py:17` | 事件协议 |
| `structured_market_data_query` | `agents/langchain_runtime/tools/structured_stock_data.py:15` | 分析师数据入口 |
| `akshare_service` 限速与缓存 | `backend/app/services/akshare_service.py` | 数据底座 |
| `GeneralChatAdapter` | `agents/langchain_runtime/general_chat/adapter.py:37` | 快通道，完全保留 |
| `run_advisor` | `agents/langchain_runtime/advisor.py:22` | 作为 synthesizer 的一部分或参考 |

### 新增文件

```
agents/langchain_runtime/deep_research/
  __init__.py
  orchestrator.py      # DeepResearchOrchestrator：拆解、分派、预算、收敛
  board.py             # EvidenceBoard：写入/快照/覆盖率/冲突检测
  arbitration.py       # R1~R4 规则 + 结论冲突处理
  budget.py            # 时限/token/并发/配额
  state.py             # ResearchBrief / AnalystResult / Conflict / DeepResearchState
  analysts/
    base.py            # AnalystAdapter：实现 AgentRuntime 的 Adapter 协议
    fundamental.py
    technical.py
    capital.py
    sentiment.py
    industry.py
    valuation.py
    reviewer.py
  synthesizer.py       # 唯一面向用户的输出
  prompts.py           # 各角色 system prompt
```

### 新增上下文层（跨通道共享）

```text
agents/langchain_runtime/memory/
  __init__.py
  blocks.py       # ContextBlock / ContextRequest / ContextScope
  assembler.py    # ContextAssembler：可见性过滤 + 预算填充 + ContextReport
  budget.py       # 按角色的默认 token 预算表（写死，不做配置开关）
```

深通道每个角色取上下文一律经 `ContextAssembler`，**禁止在 agent 内自行拼历史**；契约见 `docs/context-memory-multi-agent-design.md`。放 `memory/` 而不是 `context/`，因为 `agents/langchain_runtime/context.py` 已存在，同名包会导入冲突。

### 新增数据能力（深通道依赖）

| 能力 | 位置 | 说明 |
|---|---|---|
| 技术指标语义信号 | `backend/app/services/indicator_service.py`（已存在，扩展信号字段） | MACD/KDJ/RSI/BOLL/MA 序列已就绪；补金叉/死叉/超买/超卖/均线多头等布尔信号 |
| 技术指标入口 | `market_service.get_stock_indicators(code, days)`（已存在） | 直接复用，无需新增 |
| 结构化分支 | `structured_stock_data.py` 增加 technical/capital section | 见该文件 `_structured_single_stock_text` 的 sections 列表 |
| 评分卡计算 | `agents/langchain_runtime/deep_research/scoring.py` | 权重与因子归一化，纯代码 |

### 新增 API

```python
@router.post("/chat/deep/stream")   # NDJSON，长连接流式
async def deep_research_stream(body: DeepResearchRequest, ...)
```

请求体在 `ChatRequest` 基础上增加 `horizon`、`style`、`deadline_seconds`。

---

## 十一、前端交互

1. **入口**：快通道回答末尾出现「生成深度研究报告」按钮（由 `suggest_deep_research` 驱动），或用户在输入框显式选择"深度模式"。
2. **过程可视化**：右侧 trace 面板实时显示 5 个分析师的启动/完成/降级，各自耗时和证据条数。这是多智能体相对单 agent 唯一真正对用户可见的收益——**必须做，否则用户只会觉得"更慢了"**。
3. **结果结构**：结论 / 评分卡（雷达图）/ 关键依据 / 红队异议 / 风险点 / 信息缺口 / 观察条件。
4. **可回溯**：点击任一数字可展开对应 evidence（来源 + 时点 + 原文片段）。

---

## 十二、评测方案与上线门槛

没有评测的多智能体就是玄学。必须做 A/B。

### 基准集

30 条真实问题，覆盖：单票深度 12 条、多标的对比 5 条、行业研判 6 条、风险排查 4 条、概念+数据混合 3 条。

### 指标

| 指标 | 定义 | 目标 |
|---|---|---|
| 可核验率 | 回答中数字能回溯到 evidence 的比例 | ≥ 95% |
| 维度覆盖率 | required_dims 完成比例 | ≥ 90% |
| 分歧标注率 | 存在冲突的题目中被正确标注的比例 | 100% |
| P50 / P95 耗时 | 端到端 | ≤ 120s / ≤ 240s |
| 平均 token | 单次 | ≤ 200k |
| 盲评胜率 | 人工盲评深通道 vs 快通道 | ≥ 60% |

> 时限关系：`deadline_seconds=180` 只约束**采集阶段**；触发降级后综合输出仍需 30~60s，因此端到端 P95 目标为 240s，两者不冲突。

### 上线门槛

深通道在**至少 20% 的题目上显著优于快通道**（盲评），且 P95 ≤ 240s、可核验率 ≥ 95%。不达标就不上线，回归调优。

---

## 十三、分期实施

| 阶段 | 内容 | 产出 | 预估 |
|---|---|---|---|
| **P0 骨架** | `board.py` + `state.py` + `orchestrator.py` + `analysts/base.py`；只接 2 个分析师（fundamental、technical）+ 简单 synthesizer | 能跑通端到端，2 分钟出结果 | 3~4 天 |
| **P1 全角色** | 补齐 capital / sentiment / industry / valuation / reviewer；接入技术指标语义信号与评分卡 | 完整的五维分析 + 红队 | 5~7 天 |
| **P2 仲裁与预算** | `arbitration.py` + `budget.py` + 降级矩阵 + 冲突标注 | 结论可收敛、超时可控 | 3 天 |
| **P3 交付形态** | 前端 trace 面板 + 评分雷达图 + evidence 回溯；报告模板渲染（非 AI 手写 HTML） | 可交付的深度报告 | 4~5 天 |
| **P4 增量刷新** | 数据快照与结论分层，刷新行情只重算指标与评分，不重跑全部分析师 | 二次打开 10 秒内 | 2~3 天 |

P0 必须先做「2 个分析师 + 端到端」，拿到真实耗时和 token 数据后再决定后续投入。**不要一次写 8 个 agent。**

---

## 十四、明确不做的事

| 不做 | 原因 |
|---|---|
| 自由对话式多智能体（agent 之间互相对话协商） | 不可控、不可测、token 爆炸 |
| 每轮对话都走深通道 | 延迟和成本不可接受 |
| 分析师之间互相调用工具/共享上下文 | 破坏独立性，红队失效，token 复制 |
| 让 LLM 仲裁数值冲突 | 不可复现，无法回归测试 |
| 让 AI 手写 HTML 报告 | 不可复现、不可测；应用模板渲染 |
| 全量拉取 30+ 数据接口 | 与现有按需裁剪的 planner 冲突，浪费配额 |
| 用多智能体回答"茅台现在多少钱" | 一个工具调用解决的事 |

---

## 十五、验收用例

| # | 输入 | 期望链路 |
|---|---|---|
| 1 | "600519 现在多少钱" | 快通道，不触发深通道 |
| 2 | 点「深度分析 600519」 | 深通道：5 分析师并行 → 估值 + 红队 → 综合，全部维度 ok |
| 3 | "深度分析 600519，稳健风格，中线" | `brief.style=稳健`、`horizon=mid`，评分权重不变但仓位建议按风格收敛 |
| 4 | 舆情源不可用 | `sentiment` 标 `failed`，其余完成，答案标注"未获取到舆情" |
| 5 | akshare 限流 | 命中缓存或过期快照，答案标注数据时点，不报错 |
| 6 | 超 180s | 用已有 evidence 出结论，缺失维度进"信息缺口" |
| 7 | 基本面与红队结论相反 | 红队异议必须出现在最终答案的"风险点"，且未回应项不得省略 |
| 8 | 两只股票对比："深度对比 600519 和 000858" | 同一 board 内两套 evidence，按 code 分组，不串味 |
| 9 | 当日第 11 次深通道请求 | 拒绝，提示配额，建议用快通道 |
| 10 | 深通道全链路异常 | 回落快通道，用户收到降级告知 |

---

## 十六、开放问题（需要决策）

1. **深通道是同步长连接还是异步任务？** 现设计选长连接（复用 NDJSON），若 P95 超过 3 分钟应改异步任务 + 进度轮询。
2. **是否允许中途取消？** 建议支持，取消后保留已产生的 evidence。
3. **红队是否要独立模型？** 建议同一模型但独立上下文；若条件允许，红队换更强推理模型收益最大。
4. **评分权重是否可配置？** 建议写死在代码里并配回归测试，不做成配置项——权重是产品判断，不做成开关。
