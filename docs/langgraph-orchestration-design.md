# LangGraph 编排改造设计

> 状态：设计评审稿
> 范围：只把「智能体编排层」从自研线性运行时迁移到 LangGraph，不动数据通路与前端 NDJSON 协议。

## 1. 背景与目标

现状的智能体层是两套并存的实现：

- 领域分析流水线：`agents/langchain_runtime/core/runtime.py` 用 `AgentRuntime.stream()` 串起 `memory → perception → plan → policy → execute → evidence → synthesize`，是一条**固定线性**的 generator。
- 对话调度：`agents/langchain_runtime/coordinator.py` 用手写 `if/else` 路由 + `ThreadPoolExecutor` 并行调 `data/sentiment/advisor`，再合并。
- 通用聊天：`agents/langchain_runtime/general_chat/pipeline.py` 是另一条手写流水线，缺口只补查一轮。
- 巴菲特：`agents/langchain_runtime/buffett.py` 里有手写 `for` 循环做「反思→改写」。

这些实现能跑通当前需求，但支撑不了以下四个能力，而这四个能力是本项目明确要补上的：

1. **真实反思/多轮迭代**：`core/reflection.py` 与 `ReflectionState` 已经存在，但**没有接入 runtime.py**，是死代码；buffett 的反思循环是硬编码 `for`。
2. **跨请求/跨会话恢复执行**：所有状态都在单次请求内存里，流一旦中断（断网/LLM 超时/用户关闭）即全丢，无法续跑。
3. **human-in-the-loop**：现在的「澄清」是单轮内返回一条消息，用户下一条消息再由 `pipeline._resolve_clarification_selection()` 靠正则扒历史重新解析，不是真正的暂停/恢复。
4. **监督者-多智能体**：coordinator 的 `data/sentiment/advisor` 组合是写死的，advisor 只是被动吃 data+sentiment 的结果，没有真正「由监督者动态决定调用谁、调几轮」。

LangGraph 的价值恰好落在「图编排、循环、checkpoint 持久化、interrupt、supervisor 子图」这几点上，因此本次采用 LangGraph 作为编排层是合理的。但要严格控制范围，避免大爆炸式重写。

## 2. 范围与非目标

### 在范围内

- `coordinator` 链路 → **监督者图**（含 `data/sentiment/advisor` 子图）。
- `general_chat/pipeline.py` 链路 → **通用聊天图**（含反思循环）。
- `buffett` 手写反思循环 → **反思图**（与「真实反思循环」一起做，改造成本低、验证价值高）。
- PostgreSQL checkpoint（复用现有库）+ 跨请求恢复。
- human-in-the-loop 的四个暂停点。
- 上下文/记忆层 → **Context Block 契约**（可见性矩阵 + 预算），独立文档 `docs/context-memory-multi-agent-design.md`；本文档只消费其 `ContextAssembler` 接口。

### 不在范围内（保持现状）

- `services/` 数据通路：akshare 主源 + 妙想兜底、TTL 缓存、配额降级、限速，全部不动。它们对 LangGraph 只是普通工具。
- 前端 NDJSON 协议：现有 `meta/status/thinking/delta/summary/error/done` 事件语义不变，只**增量新增** `interrupt` 等事件类型。
- `sentiment/data_analysis` 的独立流式 API（`api/sentiment.py`、`api/data_analysis.py`）不迁移，本轮仅作为子图被监督者复用。
- 选股/自选/模拟交易等非 LLM 链路完全不碰。

## 3. 现状诊断（关键事实）

- `core/runtime.py`：线性流水线，`reflection` 阶段从未被调用。
- `core/reflection.py`：`build_gap_recovery_plan()` 已实现有限补查，但全仓 grep 确认无调用方。
- `coordinator.py`：路由（关键词降级 + LLM）→ `_run_base_agents_parallel()`（`ThreadPoolExecutor`）→ `_stream_aggregated_response()`，无状态持久化。
- `buffett.py`：`for idx in range(max_reflections)` 硬编码反思轮次，无 checkpoint。
- `chat_service.py`：`iter_chat_stream_events()` 每轮「建会话→占会话锁→拼历史→落用户消息→流式→落助手消息」，无执行态持久化；会话锁只防并发，不支撑恢复。
- 全仓无 `thread_id` / `interrupt` / `checkpoint` 的实际使用（grep 确认）。
- 依赖：`backend/requirements.txt` 只有 `langchain>=1.0.0` 等三件套，**未显式声明 `langgraph`**（`create_agent` 背后虽是 LangGraph，但直接编排需显式引入）。

## 4. 目标架构总览

```
                    ┌─────────────────────────────────────────┐
前端 NDJSON 协议 ←─→ │  API 层（保持 /chat/stream，新增 /resume）│
                    └───────────────┬─────────────────────────┘
                                    │ 事件适配器（LangGraph stream → NDJSON）
                    ┌───────────────▼─────────────────────────┐
                    │        LangGraph 编排层（三张图）          │
                    │  A. 监督者图（coordinator）               │
                    │  B. 通用聊天图（general_chat）            │
                    │  C. 巴菲特反思图（buffett）               │
                    │  ─ 共享 PostgresSaver checkpointer ─      │
                    └───────┬───────────────────┬─────────────┘
                            │                   │
             工具（tool_registry，只读调用）    服务层（akshare/妙想，不动）
```

三条原则：

1. **节点不得就地修改 state**。每个节点返回 `{字段: 新值}` 或 `Command(update=..., goto=...)`，保证 checkpointer 能正确序列化每一步。
2. **事件只通过 `events` 通道追加**，由统一适配器转 NDJSON，节点内部不手写 `json.dumps`。
3. **旧实现先保留**，用临时开关切换（见第 10 节回滚），稳定后删除旧路径。

## 5. 状态与图 Schema

### 5.1 状态 Schema

复用现有 `agents/langchain_runtime/core/state.py` 里的 Pydantic 模型作为字段类型，外面套 LangGraph 的 `TypedDict` 状态：

```python
from operator import add
from typing import Annotated, Any, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages

from agents.langchain_runtime.core.state import (
    ExecutionState, EvidenceState, MemoryContext, PerceptionResult,
    ExecutionPlan, PolicyDecision, ReflectionState, SynthesisResult, UserRequest,
)

class AgentGraphState(TypedDict, total=False):
    request: UserRequest
    context: MemoryContext
    perception: PerceptionResult
    plan: ExecutionPlan
    policy: PolicyDecision
    execution: ExecutionState
    evidence: EvidenceState
    reflection: ReflectionState
    synthesis: SynthesisResult
    # 追加型通道：多节点各自产出，reducer 累加
    messages: Annotated[list[Any], add_messages]
    events: Annotated[list[dict], add]
    # 监督者用：已调用的子 Agent 及其结果
    agent_reports: Annotated[list[dict], add]
```

关键约定：

- `events`、`messages`、`agent_reports` 是 append-only，用 reducer 累加，天然适配 checkpoint。
- 嵌套对象（如 `execution.tool_results`）**整对象替换**：执行节点组装出新的 `ExecutionState` 后整体返回，不在原对象上 `append`。这比把每个内部 list 都拆成顶层 channel 更省改动，且复用现有 Pydantic 校验。

### 5.2 图构建规则

- 每张图独立 `compile(checkpointer=checkpointer)`，共享同一个 `PostgresSaver` 实例。
- 图的 `interrupt_before` / `interrupt_after` 用于 HITL 兜底暂停点；节点内 `interrupt()` 用于带业务语义的暂停。
- 所有图统一用一个 `make_graph_config(thread_id)` 工厂，产出 `{"configurable": {"thread_id": ...}}`。

### 5.3 状态与记忆的边界

编排层只负责「执行态」，上下文与记忆另立一层，详见 `docs/context-memory-multi-agent-design.md`。三条不变式：

- **对话表存事实**：`conversation_sessions` / `conversation_messages` 是权威对话记录，checkpoint 不得替代它。
- **checkpoint 存过程**：图位置、`interrupt` 待恢复、`events` 游标，run 终态即清。
- **记忆层存观点**：偏好、洞察、股票记忆，由 `ContextAssembler` 按角色可见性与预算裁剪后注入节点。

因此节点内**不直接拼历史**，而是调用 `ContextAssembler.assemble(ContextRequest(audience=..., total_budget=...))`；可见性矩阵与预算表见该文档第四、五节。`ContextReport` 通过 `events` 通道随 trace 下发，便于排查「模型为什么不知道某个信息」。

## 6. 四大能力设计

### 6.1 监督者-多智能体（图 A）

目标：把 `coordinator.py` 的硬编码调度升级为「监督者循环」，监督者可以决定调用/复调子 Agent。

```
START → supervisor → [条件边]
   ├─ 无需 Agent ─────────────→ general（通用聊天）→ END
   ├─ 需要 data/sentiment ────→ Send(data_agent) ─┬─→ supervisor
   │                                Send(sentiment_agent) ┘
   └─ 需要 advisor（等 data/sentiment 就绪）→ advisor_agent → supervisor
supervisor 判「证据足够/达到上限」→ merge → END
```

实现要点：

- `supervisor` 节点：调用 LLM 做结构化路由，输出 `{"agents": [...], "reason": ...}`，并维护 `agent_reports` 与轮次上限（默认最多 2 轮，防止无限循环）。
- 并行：`supervisor` 返回 `[Send("data_agent", ...), Send("sentiment_agent", ...)]`，LangGraph 原生并行执行，两个节点都回到 `supervisor` 再决策。
- `data_agent / sentiment_agent / advisor_agent` 各自是**子图**（`StateGraph` 编译成 `CompiledGraph`），内部复用现有 `run_data_analysis()` / `run_sentiment()` / `run_advisor()`，不重写业务逻辑，只把「调用 → 产出报告」包成可 checkpoint 的节点。
- `merge` 节点：复用 `coordinator._stream_aggregated_response()` 的整合逻辑，输出最终 delta。
- 现有 `_keyword_route()` 保留为 LLM 路由失败时的降级路径。

### 6.2 真实反思循环（图 B / 图 C）

目标：把「执行→检查缺口→补查→再执行」变成图上的条件循环，并接线现有的死代码 `core/reflection.py`。

```
plan → execute → evidence → reflect
reflect ──有缺口且未达上限──→ execute（注入 gap_recovery 步骤）
reflect ──无缺口或达上限────→ synthesize → END
```

实现要点：

- `reflect` 节点调用 `build_gap_recovery_plan(state, recovery_tool=..., max_attempts=N)`，返回新步骤；循环上限由 `state.reflection.recovery_attempts` 与 env 配置共同控制。
- 通用聊天图 B 复用该循环，替代 `pipeline.py` 里现有的一轮 `_search_gaps_with_tavily()`。
- 巴菲特图 C 用「generate → reflect → rewrite」循环替代 `buffett.py` 的手写 `for`，审查意见与改写各自成节点，`reflect` 输出「无需改进」时短路到 END。
- 循环必须**有硬上限**（轮次 + token/时长），避免成本失控；上限用现有 `BUFFETT_MAX_REFLECTIONS` 风格配置，不新增多余开关。

### 6.3 跨请求/跨会话恢复（checkpoint）

目标：执行态持久化，流中断后可从上次 checkpoint 续跑。

实现要点：

1. **依赖**：引入 `langgraph-checkpoint-postgres`，复用现有 PostgreSQL 实例，checkpointer 自建 `checkpoints / checkpoint_writes / checkpoint_blobs` 三张表。
2. **thread_id 映射**：每个 run 生成 `thread_id`（UUID），落库关联到会话/用户。扩展现有 `app/models/analysis_run.py` 的 `AnalysisRun`：新增 `thread_id`（`String(64), unique, nullable`）与 `resume_state`（`Text, nullable`，保存中断提示 JSON）；`status` 增加 `interrupted` 值。
3. **首跑**：`chat_service` 建 run、写 `thread_id` 后，`graph.astream(input, config)` 正常流式。
4. **续跑**：新增 `POST /api/v1/chat/stream/resume`，入参 `thread_id`（或 `run_id`）+ 可选 `user_input`。服务端校验 run 属主与状态后，`graph.astream(None, config)` 从最近 checkpoint 继续，已下发过的历史事件不重发（靠 checkpoint 内 `events` 通道做去重游标）。
5. **asyncio 桥接**：`PostgresSaver` 是同步实现，FastAPI 环境下统一 `asyncio.to_thread()` 包装其读写；沿用 `history_service.run_async_history_call()` 的既有桥接模式，不引入新的并发范式。
6. **清理**：checkpoint 体积随对话增长，提供按 `thread_id` 清理的入口（run 终态后异步删除 checkpoint，或设置保留窗口），首版只做「run 终态后删除」，不做复杂归档。

### 6.4 human-in-the-loop（interrupt/resume）

目标：把「澄清」与「敏感操作确认」变成真正的暂停→持久化→等用户→继续。

四个暂停点（对应本次评审确认的范围）：

| 暂停点 | 触发位置 | 行为 |
|---|---|---|
| 工具执行前确认 | `execute` 节点，对**非只读/敏感工具**（交易、写库、外发）调用 `interrupt()` | 列出即将执行的工具与入参，等用户确认/取消 |
| 最终回答前确认 | `synthesize` 完成后、下发 delta 前 | 暂停，等用户确认后继续下发 |
| 投资建议类确认 | `advisor` 子图输出前 | 对买卖/仓位类结论先拦截确认 |
| 澄清缺信息 | `route` / `entity_resolution` 检测到缺股票代码等 | 用 `interrupt()` 替代现在的单轮返回 |

实现要点：

- 节点内 `answer = interrupt({...})`，返回值即用户后续输入；checkpointer 自动持久化暂停点。
- LangGraph 流式输出中的 `__interrupt__` 由适配器翻译为 `{"type": "interrupt", "stage": ..., "payload": {...}}`，前端据此渲染确认卡片。
- 恢复走 `POST /chat/stream/resume`，服务端用 `Command(resume=user_input)` 从暂停点继续。
- **工具确认策略**做成一个集中白名单判定（只读行情/新闻/搜索默认不打断；写操作/交易类默认打断），避免每个节点散落 `if`。
- 超时/放弃：run 长时间停在 `interrupted` 时允许前端显式 `cancel`，服务端把 run 置为 `cancelled` 并清理 checkpoint。

## 7. 事件协议与流式适配

- 复用现有 `event_adapter.py` 的思路，新增 `agents/langchain_runtime/langgraph_event_adapter.py`：消费 `graph.astream(..., stream_mode=["updates", "custom", "messages"])` 的分块，映射回现有 NDJSON 事件。
- 新增事件类型（增量，不破坏旧协议）：
  - `{"type": "interrupt", "stage": "...", "payload": {"interrupt_id": "...", "prompt": "...", "options": [...]}}`
  - `{"type": "resume_required"}`（可选，提示前端需要续跑）
  - `{"type": "error", "content": "...", "retryable": true, "thread_id": "..."}`（中断可恢复的错误与不可恢复错误区分开）
- 并行节点的事件顺序会与旧线性实现不同（data/sentiment 事件可能交错）。前端 `StreamOutput.vue` 目前按到达顺序渲染，可接受；但 `summary`/`done` 仍由 merge 节点最后发出，保证终态顺序不变。
- 所有 `delta` 内容仍走 `state.synthesis.final_answer` 累计，落库逻辑（`chat_service._persist_turn()`）复用，恢复时避免重复落库。

## 8. 数据模型与依赖变更

### 依赖（`backend/requirements.txt`）

```text
langgraph>=1.0.0
langgraph-checkpoint-postgres>=2.0.0
```

补充说明：

- `langgraph-checkpoint-postgres` 的同步 Saver 可能需要 `psycopg[binary]`（与现有 `asyncpg` 并存，不冲突）；实施时按实际安装验证后补充。
- 若该包在 Windows/PyInstaller 打包下有兼容问题，回退方案是 `langgraph-checkpoint-sqlite`（文件级 checkpoint），但评审已确认优先 PostgreSQL。
- `PostgresStore`（`langgraph.store.postgres`）随 `langgraph-checkpoint-postgres` 一并提供，用于长期记忆缓存层，无需额外依赖；职责边界见 `docs/context-memory-multi-agent-design.md` 第 8.1 节（**表是权威，Store 是缓存**）。

### 模型（`app/models/analysis_run.py`）

`AnalysisRun` 增加：

- `thread_id`：`String(64), nullable=True, unique=True, index=True` —— LangGraph 恢复句柄。
- `resume_state`：`Text, nullable=True` —— 中断提示 JSON 快照（供前端展示「上次暂停在哪」）。
- `status` 取值扩展：`interrupted`。

`main.py` 已显式 import `AnalysisRun`，无需新增建表 import；checkpointer 三张表由 `PostgresSaver.setup()` 在 `lifespan` 里建。

## 9. 分阶段实施计划

每阶段独立可验收、可回滚。

### Phase 0：基础设施（不改变行为）
- 加依赖；写 `GraphState`、`make_graph_config()`、`get_checkpointer()`（PostgresSaver 单例 + `to_thread` 桥接）。
- 写 `langgraph_event_adapter.py`；加 `AnalysisRun.thread_id/resume_state` 与状态值。
- 用最小「hello graph」验证 checkpoint 写入/读取/恢复链路。
- **验收**：`cd backend; python -m pytest -q` 与基线一致（119 passed / 7 failed，不新增失败）；最小图跨两次调用能续跑。
- 同步落地上下文层 M0（`ContextAssembler` + 可见性矩阵），否则 Phase 1 的监督者子图没有合法的上下文入口；依赖关系见 `docs/context-memory-multi-agent-design.md` 第十节。

### Phase 1：监督者图（coordinator）
- `coordinator.py` 迁移为监督者 `StateGraph`（supervisor + data/sentiment/advisor 子图 + merge）。
- 保留旧 `coordinator_chat_stream()` 作为回滚路径，用开关选择。
- **验收**：`/api/v1/chat/stream` 的 delta/summary/done 终态与原实现一致；单 Agent 与多 Agent 组合回归通过。

### Phase 2：反思循环（general_chat + buffett）
- `general_chat/pipeline.py` 迁移为图 B，接入 `core/reflection.py` 循环。
- `buffett.py` 手写循环替换为图 C。
- **验收**：缺口补查/反思轮次受上限约束；输出质量回归可接受；buffett 流式事件序列兼容。

### Phase 3：跨请求恢复
- 新增 `POST /api/v1/chat/stream/resume`；`chat_service` 管理 `thread_id` 生命周期与事件去重游标。
- run 终态后清理 checkpoint。
- **验收**：模拟断流后，用 `thread_id` 续跑，不重复输出、不重复落库。

### Phase 4：human-in-the-loop
- 实现 `interrupt()` 四个暂停点 + `Command(resume=...)` 恢复 + 工具确认白名单策略。
- 前端增量支持 `interrupt` 事件渲染（本期设计仅后端为主，前端联调另排）。
- **验收**：四个暂停点均可「暂停→持久化→用户确认/取消→继续」，取消后 run 置 `cancelled`。

## 10. 风险与回滚

| 风险 | 应对 |
|---|---|
| LangGraph 并行节点导致事件顺序/时序变化 | 终态事件仍由 merge/synthesize 单点发出；前端按序渲染，delta 顺序波动可接受 |
| PostgresSaver 同步驱动与 asyncio/Windows/打包兼容 | Phase 0 先验证；不兼容则退 `langgraph-checkpoint-sqlite` |
| checkpoint 体积增长 | run 终态后清理；保留窗口策略二期再做 |
| 迁移引入回归 | 临时开关 `LANGGRAPH_ORCHESTRATION=legacy|langgraph` 切换新旧实现，稳定后删除旧路径（该开关是**临时回滚手段**，不长期保留，符合「不过度设计」） |
| 旧事件协议被破坏 | 适配器单点转换 + 新增事件类型不删旧类型；Phase 1 起以事件序列回归为准 |

## 11. 测试策略

- 正式回归测试放 `backend/tests/`：`test_langgraph_state.py`（状态 reducer/整对象替换）、`test_langgraph_supervisor.py`（路由/并行/合并）、`test_langgraph_reflection.py`（循环上限）、`test_langgraph_resume.py`（checkpoint 续跑）、`test_langgraph_hitl.py`（interrupt/resume/cancel）。
- 不改动既有已知失败测试（`test_agent_core_runtime.py`、`test_langchain_runtime.py` 的 7 个既有失败），只保证不新增失败。
- 临时验证脚本放 `.local/`，对话结束前删除；正式测试提交到 `backend/tests/`。

## 12. 需同步更新的文档

- `AGENTS.md`：架构概览、工作流 2/3/4、项目专属 Agent 说明（新增 LangGraph 编排层、checkpoint、resume 端点、临时开关）。
- `docs/Agent核心架构深度剖析.md`：补充 LangGraph 图结构与事件适配说明（若与现状冲突则修正）。
- 本设计文档实施后回填「实际落地差异」小节。
- `docs/context-memory-multi-agent-design.md`：上下文块契约、可见性矩阵、预算表、`session_insights` 三级作用域，是本文档图节点的上下文来源。

## 13. 决策记录

- **为什么复用 PostgreSQL 而不是 MemorySaver/SQLite**：评审确认复用现有库；MemorySaver 重启即丢，SQLite 单机可做兜底但不作为目标。
- **为什么保留旧实现 + 开关**：大迁移需要可回滚，开关是临时手段，稳定后删除，避免长期双轨。
- **为什么 `sentiment/data_analysis` 独立 API 不迁移**：本轮价值集中在对话链路；它们作为监督者子图复用即可，独立流式 API 保持原样，降低面。
- **为什么把上下文/记忆层单独立项**：编排重构会新增 checkpointer，若不同时厘清「对话表 / checkpoint / 记忆层」三者边界，极易演化出三份重复状态。详见 `docs/context-memory-multi-agent-design.md`。
