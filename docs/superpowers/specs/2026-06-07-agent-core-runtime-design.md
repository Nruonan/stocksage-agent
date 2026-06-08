# Agent Core Runtime 重构设计

## 1. 背景

当前项目已经具备多条 Agent 链路：

- `agents/langchain_runtime/general_chat/`：通用金融聊天 v2 pipeline，包含 planner、entity resolution、tool plan、executor、evidence、final answer。
- `agents/langchain_runtime/coordinator.py`：股票分析路由与通用聊天入口。
- `agents/langchain_runtime/data_analysis.py`、`sentiment.py`、`advisor.py`、`buffett.py`：专项分析 Agent。
- `backend/app/services/chat_service.py`：会话、偏好、历史、session insight 的服务编排入口。

`docs/Agent核心架构深度剖析.md` 将生产级 Agent 拆为 Perception、Cognition、Memory、Tools、Execution、Reflection、Response Synthesis，并强调模块化解耦、可观测性、容错设计、资源可控。

当前 `general_chat` 已经实现了一部分 v2 pipeline，但 runtime 编排仍集中在 domain pipeline 内。随着工具、记忆、证据质量、缺口补查和专项 Agent 增加，继续让各 Agent 自己维护链路会带来重复逻辑、观测口径不一致、工具策略分散、回滚边界不清晰等问题。

## 2. 目标

新增项目级 `Agent Core Runtime`，作为统一 Agent 编排底座。

第一阶段只把 `general_chat` 接入新 runtime；`data_analysis`、`sentiment`、`advisor`、`buffett` 暂保留现状，但设计中定义后续迁移接口。

核心目标：

- 建立统一的 Agent 阶段模型：Perception、Memory Context、Planning、Policy Gate、Tool Execution、Reflection、Evidence、Synthesis。
- 让工具调用由结构化 plan 和 policy 控制，避免 Final LLM 自由调用工具。
- 让所有工具结果先归一化为 evidence，再进入最终回答。
- 标准化 trace/status/telemetry 事件，保持前端 NDJSON 协议兼容。
- 提供明确回滚开关，降低系统级重构风险。
- 为后续迁移专项 Agent 留出稳定 adapter 接口。

## 3. 非目标

第一阶段不做以下事项：

- 不一次性迁移 `data_analysis`、`sentiment`、`advisor`、`buffett` 到新 runtime。
- 不引入 LangGraph 或新的外部编排框架。
- 不新增向量数据库或复杂长期记忆。
- 不修改前端 NDJSON 协议的可见语义。
- 不移除当前 `general_chat` v2 pipeline，保留为回滚路径。
- 不改变现有工具的数据源和鉴权方式。

## 4. 方案选择

采用 `方案B：新增 Agent Core Runtime`。

理由：

- 项目已经从单一聊天助手演进为多 Agent 系统，继续在各链路内复制 planner、tool execution、evidence、event、fallback 逻辑会增加维护成本。
- `docs/Agent核心架构深度剖析.md` 的重点是系统级架构分层，而不是单条 pipeline 优化。
- 统一 runtime 可以让后续专项 Agent 渐进迁移，不要求第一阶段全部重写。

风险控制：

- 第一阶段只接入 `general_chat`。
- 保留 `GENERAL_CHAT_PIPELINE=v1/v2/core` 三档回滚。
- 新 runtime 通过 adapter 调用现有 domain 代码，减少行为破坏。

## 5. 总体架构

```text
User Request
  -> Agent Gateway
  -> Perception
  -> Memory Context
  -> Cognition Planner
  -> Policy Gate
  -> Tool Execution
  -> Reflection / Gap Recovery
  -> Evidence Store
  -> Response Synthesis
  -> Stream Events / Persistence
```

建议新增目录：

```text
agents/langchain_runtime/core/
  state.py          # AgentState、阶段状态、消息上下文
  perception.py     # 输入解析、意图/实体/约束识别接口
  memory.py         # 会话历史、用户偏好、session insight 上下文适配
  planning.py       # 通用 Planner 接口与计划 schema
  policy.py         # 工具权限、环境变量、成本、澄清策略
  execution.py      # 工具批次执行、依赖排序、超时/错误封装
  reflection.py     # 缺口检测、补查、失败恢复
  evidence.py       # EvidenceItem、来源质量、时效性、缺口 schema
  synthesis.py      # 最终回答生成接口
  events.py         # trace/status/telemetry 事件标准化
  runtime.py        # AgentRuntime 主编排
```

`agents/langchain_runtime/general_chat/` 在接入后变成 domain adapter：

```text
agents/langchain_runtime/general_chat/
  adapter.py
  prompts.py
  entity_resolution.py
  stock_resolver.py
```

`adapter.py` 负责声明：

- 使用哪些 perception 策略。
- 使用哪个 planner prompt。
- 可用工具与工具函数映射。
- domain policy overrides。
- final answer prompt。
- evidence formatting 规则。

## 6. 核心状态模型

`AgentState` 是 runtime 内部事实源。阶段之间不传递零散参数，而是读写 state 的命名区域。

```text
AgentState
  request: 原始用户请求、agent_type、user_id、session_id、selected_tools
  context: history、user_preferences、session_insights、stock_context
  perception: intent、entities、constraints、target_type、confidence
  plan: goal、steps、dependencies、estimated_cost、required_tools
  policy: allowed_tools、blocked_tools、clarification、gaps、risk_flags
  execution: tool_batches、tool_results、errors、duration、retry_count
  evidence: normalized_evidence、source_quality、freshness、data_gaps
  reflection: failed_steps、gap_recovery_actions、retry_decisions
  synthesis: answer_mode、final_prompt_context、final_answer
  events: trace/status/telemetry events
```

设计原则：

- `AgentState` 使用 Pydantic model，便于参数校验、测试断言和日志追踪。
- 不把 LangChain message、HTTP response、数据库 model 直接放进 state。
- 工具原始输出只存在于 `ToolExecutionResult`，最终回答只消费 `EvidenceContext`。
- `perception -> planning -> policy -> execution` 保持单向流。
- 只有 `reflection` 可以触发一次有限补查，避免无限循环和不可控成本。

## 7. 核心 Schema

### 7.1 UserRequest

```text
UserRequest
  message: str
  agent_type: str
  user_id: str
  session_id: int | None
  selected_tools: list[str]
  metadata: dict
```

### 7.2 PerceptionResult

```text
PerceptionResult
  intent: str
  target_type: str
  entities: list[Entity]
  constraints: dict
  confidence: float
  missing_fields: list[str]
  reason: str
```

### 7.3 ExecutionPlan

```text
ExecutionPlan
  goal: str
  steps: list[ToolStep]
  estimated_cost: dict
  confidence: float
```

### 7.4 ToolStep

```text
ToolStep
  id: str
  tool: str
  input: str
  reason: str
  depends_on: list[str]
  required: bool
  timeout_seconds: int
```

### 7.5 ToolExecutionResult

```text
ToolExecutionResult
  step_id: str
  tool: str
  input: str
  output: str
  status: ok | error | skipped
  error: str
  started_at: str
  duration_ms: int
  metadata: dict
```

### 7.6 EvidenceItem

```text
EvidenceItem
  source: str
  category: str
  summary: str
  raw_excerpt: str
  source_kind: str
  freshness: str
  reliability: str
  relevance: str
  confidence: float
  gaps: list[str]
  metadata: dict
```

## 8. 模块职责

### 8.1 `core/runtime.py`

主编排器。它只按标准阶段调用 adapter 和 core service，不包含金融领域判断。

职责：

- 创建 `AgentState`。
- 产出阶段开始、完成、失败事件。
- 串联 perception、memory、planning、policy、execution、reflection、evidence、synthesis。
- 将 runtime event 交给 adapter 映射为现有 NDJSON event。

### 8.2 `core/perception.py`

输入感知层。

职责：

- 解析用户输入。
- 初筛实体、约束和目标类型。
- 输出 `PerceptionResult`。

第一阶段 `general_chat` 可复用：

- `planner.strong_signal_decision()`
- `entity_resolution.extract_probable_stock_mentions()`
- `entities.extract_stock_codes()`

### 8.3 `core/memory.py`

记忆上下文适配层。

职责：

- 接收 service 层已加载的 history、preference、session insight。
- 压缩并归一化为 `MemoryContext`。
- 不直接耦合数据库 session。

第一阶段不新增长期记忆或向量检索。

### 8.4 `core/planning.py`

规划层。

职责：

- 定义 `PlanningStrategy` 接口。
- 将 perception 和 memory 交给 domain planner。
- 输出标准 `ExecutionPlan`。
- Planner 只输出 JSON 或结构化 model，不直接调用工具。

`general_chat` adapter 提供 semantic planner prompt，现有 `PlannerDecision` 可迁移或包裹为标准 plan。

### 8.5 `core/policy.py`

确定性策略层。

职责：

- 工具白名单和 selected tools 校验。
- 环境变量可用性校验。
- 成本和补查次数限制。
- 低置信度澄清策略。
- 股票代码缺失拦截。
- `buffett` 显式启用限制。

Planner 不能绕过 policy 直接执行工具。

### 8.6 `core/execution.py`

工具执行层。

职责：

- 根据 `ToolStep.depends_on` 生成批次。
- 无依赖工具并行执行。
- 统一捕获异常、超时、跳过和失败。
- 输出 `ToolExecutionResult`。

执行层只认识工具描述和工具函数，不写金融业务规则。

### 8.7 `core/evidence.py`

证据归一化层。

职责：

- 将 `ToolExecutionResult` 转成 `EvidenceItem`。
- 标注 source quality、freshness、reliability、relevance。
- 提取 gaps。
- 截断 raw excerpt。
- 生成 `EvidenceContext`。

现有 `general_chat/evidence.py` 可作为迁移起点。

### 8.8 `core/reflection.py`

反思和缺口恢复层。

职责：

- 检测关键 evidence 缺口。
- 对可补查缺口生成 recovery plan。
- 最多补查一次。
- 将仍未解决的问题写入 `data_gaps`。

第一阶段不实现多轮 Reflexion，只实现 bounded gap recovery。

### 8.9 `core/synthesis.py`

回答合成层。

职责：

- 调用 final LLM。
- 只消费 `EvidenceContext + MemoryContext + UserRequest`。
- 不绑定工具。
- Final LLM 空响应时使用 evidence summary fallback。

### 8.10 `core/events.py`

事件标准化层。

职责：

- 定义 runtime event。
- 映射为现有 NDJSON event。
- 保持前端兼容。

## 9. General Chat 第一阶段接入

第一阶段新增 `general_chat/adapter.py`，让 `coordinator_general_chat_stream()` 在 `GENERAL_CHAT_PIPELINE=core` 时调用新 runtime。

```text
coordinator_general_chat_stream()
  -> if pipeline == "v1": old coordinator general
  -> if pipeline == "v2": existing general_chat pipeline
  -> if pipeline == "core": AgentRuntime(GeneralChatAdapter).stream()
```

`GeneralChatAdapter` 负责：

- 将用户消息和 history 转成 `UserRequest`。
- 提供通用聊天 perception 策略。
- 提供 semantic planner prompt。
- 将 planner 输出转成 `ExecutionPlan`。
- 注册工具：`current_time`、`structured_market_data`、`mx_search`、`tavily_search`、`advisor`、`buffett`。
- 提供 policy overrides：股票澄清、buffett 显式启用、外部工具环境变量缺口。
- 提供 final answer prompt。
- 将 runtime events 映射为当前 `status/trace/telemetry/delta/done`。

## 10. 错误处理

| 场景 | 处理 |
| --- | --- |
| Planner JSON 失败 | fallback 到 perception strong signals 和 minimal plan |
| 实体无法确认 | 返回 clarification，不执行依赖股票代码的工具 |
| 工具环境变量缺失 | policy 标记 blocked_tools 和 gaps，不调用工具 |
| 工具超时或异常 | `ToolExecutionResult(status="error")`，保留已有 evidence |
| 关键证据缺口 | reflection 最多补查一次 |
| 所有工具失败 | 使用通用金融知识回答，并明确无法验证最新数据 |
| Final LLM 空响应 | 使用 evidence summary fallback |

## 11. 可观测事件

Runtime 内部事件：

```text
runtime.stage.started
runtime.stage.completed
runtime.stage.failed
planner.decision
policy.gate
tool.batch.started
tool.result
reflection.gap_recovery
evidence.normalized
synthesis.started
synthesis.completed
```

映射到现有 NDJSON：

```text
runtime.stage.started     -> status
planner.decision          -> trace(stage="intent")
policy.gate               -> trace(stage="policy")
tool.batch.started        -> status(stage="tool_execution")
tool.result               -> trace(stage="tool_results")
reflection.gap_recovery   -> trace(stage="gap_search")
evidence.normalized       -> trace(stage="evidence_merge")
synthesis token           -> delta
synthesis.completed       -> telemetry
```

## 12. 回滚策略

新增或保留配置：

```text
GENERAL_CHAT_PIPELINE=v1
GENERAL_CHAT_PIPELINE=v2
GENERAL_CHAT_PIPELINE=core
```

含义：

- `v1`：旧 coordinator 通用聊天链路。
- `v2`：当前 `general_chat` pipeline。
- `core`：新 Agent Core Runtime。

上线建议：

1. 本地和测试环境使用 `core`。
2. 验证通过后灰度切换。
3. 发现问题时切回 `v2`。
4. `v1` 作为更保守的兜底路径保留一个版本周期。

## 13. 迁移步骤

### 阶段 1：Core Runtime 骨架

- 新增 `agents/langchain_runtime/core/`。
- 定义 `AgentState`、`UserRequest`、`PerceptionResult`、`ExecutionPlan`、`ToolStep`、`ToolExecutionResult`、`EvidenceItem`。
- 实现 runtime 主编排和 event 映射。

### 阶段 2：General Chat Adapter

- 新增 `general_chat/adapter.py`。
- 将现有 planner、entity resolution、tool plan、executor、evidence 能力接入 core interface。
- 保持 `general_chat/pipeline.py` 不删除，作为 `v2` 回滚路径。

### 阶段 3：Policy 和 Execution 收敛

- 将工具白名单、环境变量、澄清、buffett 显式启用迁入 `core/policy.py`。
- 将依赖排序、批次并行、错误封装迁入 `core/execution.py`。

### 阶段 4：Evidence 和 Reflection 收敛

- 将证据质量标签、时效性、缺口提取迁入 `core/evidence.py`。
- 实现 reflection 一次补查机制。

### 阶段 5：测试和灰度

- 为 core schema、policy、execution、evidence、general chat adapter 增加测试。
- 使用 `GENERAL_CHAT_PIPELINE=core` 跑通通用聊天场景。
- 保留 `v2` 回滚。

## 14. 验收标准

- `general_chat` 能通过 `AgentRuntime` 输出回答。
- Final LLM 不再绑定自由工具，只消费 evidence。
- 工具调用顺序由 `ExecutionPlan.dependencies` 决定。
- 无依赖工具可以并行执行。
- 股票名无代码时先进入 entity resolution，低置信度返回 clarification。
- `buffett` 必须用户显式启用才可进入 plan。
- 缺少 `MX_APIKEY` 或 `TAVILY_API_KEY` 时不调用对应工具，并输出信息缺口。
- reflection 补查最多一次，有明确计数。
- `GENERAL_CHAT_PIPELINE=v1/v2/core` 可切换。
- 现有 `backend/tests/test_langchain_runtime.py` 中 general chat 相关行为可迁移或新增覆盖。
- `data_analysis`、`sentiment`、`advisor`、`buffett` 不被第一阶段自动迁移。

## 15. 测试建议

单元测试：

- `AgentState` 参数校验和默认值。
- Planner JSON 失败时 fallback。
- Policy 拦截未启用 `buffett`。
- Policy 在环境变量缺失时跳过工具并写入 gaps。
- Execution 按依赖生成 batch。
- Execution 捕获工具异常并生成 error result。
- Evidence 从工具错误中提取 gaps。
- Reflection 最多补查一次。

集成测试：

- 纯概念问题不调用外部工具。
- 行业近期判断调用 `current_time + structured_market_data + mx_search + tavily_search`。
- 股票名无代码且低置信度时返回 clarification。
- 6 位股票代码问题调用结构化行情数据。
- 负面新闻问题调用资讯和舆情分析。
- 综合投资建议调用 evidence 工具后再调用 advisor。
- `GENERAL_CHAT_PIPELINE=core` 与 `v2` 可切换。

## 16. 影响范围

第一阶段预期影响：

- `agents/langchain_runtime/core/`：新增。
- `agents/langchain_runtime/general_chat/adapter.py`：新增。
- `agents/langchain_runtime/coordinator.py`：增加 `GENERAL_CHAT_PIPELINE=core` 分支。
- `backend/tests/test_langchain_runtime.py` 或新增测试文件：补充 core runtime 覆盖。

不影响：

- 前端事件消费方式。
- 专项股票分析 API。
- 历史记录持久化格式。
- 现有工具实现。

## 17. 回滚步骤

如 core 链路上线后异常：

1. 将环境变量切换为 `GENERAL_CHAT_PIPELINE=v2`。
2. 重启后端服务。
3. 使用现有 `general_chat` v2 pipeline 继续提供服务。
4. 若 v2 也异常，切换为 `GENERAL_CHAT_PIPELINE=v1`。

由于第一阶段不删除旧代码，回滚无需数据库迁移。

## 18. 手动验证示例

示例 1：纯概念问题

```text
问题：什么是分散投资？
预期：不调用外部工具，直接解释概念。
```

示例 2：行业近期判断

```text
问题：半导体板块最近怎么看？
预期：确认当前时间，获取结构化市场数据、A 股资讯和网页信息，最终回答包含依据和信息缺口。
```

示例 3：个股代码问题

```text
问题：300750 当前 PE 和 ROE 怎么样？
预期：调用结构化行情/财务数据，不需要 web search，最终回答只基于 evidence。
```

示例 4：股票名澄清

```text
问题：中微公司今年走势怎么样？
预期：如果解析出多个候选，返回候选列表；用户回复序号后继续分析。
```

示例 5：buffett 权限

```text
问题：用巴菲特工具分析 600519
selected_tools: []
预期：不调用 buffett，提示未显式启用。
```

```text
问题：用巴菲特工具分析 600519
selected_tools: ["buffett"]
预期：允许进入 buffett 工具计划。
```
