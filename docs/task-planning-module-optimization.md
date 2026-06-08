# 任务规划模块优化文档

## 1. 背景与依据

本优化文档基于当前仓库已有资料和代码现状整理，目标是在不立即修改实现的前提下，为“任务规划模块”后续优化提供可验证、可回滚、可分阶段执行的方案。

本次学习与对照的本地资料：

- `docs/learn`：强调可靠规划与执行的核心问题，包括目标不明确、分解粒度不当、依赖错误、资源评估不足；建议补充计划校验、循环依赖检查、工具可用性检查、预估合理性检查、执行监控与计划修正。
- `docs/task.md`：强调工具调用容错，包括工具不存在、重试、退避、fallback tools。
- `docs/general-chat-agent-pipeline-design.md`：提出 `Planner + Deterministic Tool Graph + Evidence Merger + Final LLM` 链路。
- `docs/superpowers/specs/2026-06-07-agent-core-runtime-design.md`：提出 `Agent Core Runtime`，将 planning、policy、execution、evidence、reflection、synthesis 标准化。
- 当前实现：`agents/langchain_runtime/general_chat/` 与 `agents/langchain_runtime/core/`。

## 2. 当前任务规划链路

当前项目已经形成两条相关链路。

### 2.1 General Chat v2 链路

主要文件：

- `agents/langchain_runtime/general_chat/planner.py`
- `agents/langchain_runtime/general_chat/tool_plan.py`
- `agents/langchain_runtime/general_chat/executor.py`
- `agents/langchain_runtime/general_chat/pipeline.py`

当前流程：

```text
user_message
  -> plan_general_chat()
  -> resolve_stock_candidates()
  -> build_tool_plan()
  -> execute_tool_plan()
  -> build_evidence()
  -> gap_search
  -> final answer
```

已有优点：

- `PlannerDecision` 使用 Pydantic schema，能约束 planner 输出。
- `strong_signal_decision()` 提供 LLM 不可用时的 fallback。
- `tool_plan.py` 已经将 planner decision 转成确定性工具步骤。
- `pipeline.py` 已经输出 `intent`、`entity_resolution`、`tool_plan`、`tool_results` trace。
- `executor.py` 已经能并行执行部分无依赖工具，并捕获工具异常。

主要不足：

- `general_chat/tool_plan.py` 的 `ToolStep` 没有稳定 `id`、超时、成本、重试、资源预估字段。
- `general_chat/executor.py` 没有按 `depends_on` 自动拓扑分批，而是按固定工具集合分阶段执行。
- `depends_on` 当前更多是提示性字段，不是统一执行调度的事实源。
- 对计划有效性的校验分散在 planner 修复、tool plan 归一化、pipeline 分支、executor 执行中。
- 工具可用性和环境变量校验主要在 Core Runtime 中较完整，v2 pipeline 未完全收敛。
- 缺口补查在 v2 pipeline 中存在，但 Core Runtime 的 reflection 尚未接入主编排。

### 2.2 Agent Core Runtime 链路

主要文件：

- `agents/langchain_runtime/core/state.py`
- `agents/langchain_runtime/core/policy.py`
- `agents/langchain_runtime/core/execution.py`
- `agents/langchain_runtime/core/evidence.py`
- `agents/langchain_runtime/core/reflection.py`
- `agents/langchain_runtime/core/runtime.py`
- `agents/langchain_runtime/general_chat/adapter.py`

当前流程：

```text
UserRequest
  -> memory
  -> perception
  -> planning
  -> policy
  -> tool_execution
  -> evidence
  -> synthesis
```

已有优点：

- `core/state.py` 已经定义 `ExecutionPlan`、`ToolStep`、`PolicyDecision`、`ToolExecutionResult` 等标准 schema。
- `core/execution.py` 已经有 `build_tool_batches()`，能检测重复 step id 和无法满足的依赖。
- `core/policy.py` 已经能处理 allowed tools、未显式启用 `buffett`、缺少环境变量、依赖被阻止。
- `core/evidence.py` 已经能归一化工具结果和 policy gaps。
- `core/synthesis.py` 已经提供 final LLM 空响应 fallback。
- `GENERAL_CHAT_PIPELINE=core` 已经可以从 `coordinator_general_chat_stream()` 接入。

主要不足：

- Core Runtime 没有单独 `planning.py`，规划仍由 `general_chat/adapter.py` 调用旧 planner 和旧 `build_tool_plan()` 后映射。
- `core/reflection.py` 有一次性 gap recovery 生成逻辑，但 `core/runtime.py` 尚未在 evidence 后执行 reflection recovery。
- `ToolStep.timeout_seconds` 已定义，但 `core/execution.py` 尚未实际执行超时控制。
- `ExecutionPlan.estimated_cost` 已定义，但 planner 和 adapter 尚未填充。
- `PolicyDecision.risk_flags` 存在，但缺少统一风险分类规范。
- 当前默认 pipeline 仍是 `v2`，core 更像灰度候选路径。

## 3. docs/learn 对当前模块的差距映射

| `docs/learn` 要点 | 当前状态 | 差距 |
| --- | --- | --- |
| 目标不明确时澄清需求 | 股票实体低置信度时已有 clarification | 低置信度非股票问题、复杂多目标问题尚无统一澄清策略 |
| 动态调整任务粒度 | planner 输出语义字段，tool plan 固定映射 | 缺少按复杂度拆分或合并步骤的策略 |
| 依赖验证、拓扑排序 | Core Runtime 已有 `build_tool_batches()` | v2 pipeline 仍使用固定阶段执行；core adapter 仍依赖旧 tool plan |
| 工具可用性检查 | Core policy 已检查 allowed tools 和 env | v2 pipeline 检查不统一；工具能力声明未集中 |
| 总预估时间检查 | schema 有 `estimated_cost` 和 `timeout_seconds` | 未实际填充和校验 |
| 步骤完整性检查 | planner 有一致性修复 | 缺少独立 plan validator，难以解释“为何计划完整” |
| 根据问题修正计划 | planner 有 `_repair_planner_consistency()` | 仅修复单股票分析场景，缺少通用 refinement |
| 带监控的执行 | trace 和 telemetry 已部分存在 | 缺少 step 级 duration、retry count、timeout、跳过原因的统一前端 trace |

## 4. 优化目标

短期目标：

- 将“计划校验”从隐式分支提升为显式模块或函数。
- 让 `depends_on` 成为实际执行排序依据，而不是仅由部分 executor 使用。
- 统一工具可用性、环境变量、显式权限和依赖阻断策略。
- 补齐超时、重试、资源预估、缺口补查的闭环设计。

中期目标：

- 让 `general_chat` 默认链路逐步从 v2 pipeline 收敛到 Core Runtime。
- 保留 `GENERAL_CHAT_PIPELINE=v2/core` 回滚边界。
- 将规划、策略、执行、证据、反思的 trace 统一到 Core Runtime。

非目标：

- 不在本阶段引入 LangGraph 或新的外部编排框架。
- 不新增数据库、向量库或复杂长期记忆。
- 不一次性迁移 `data_analysis`、`sentiment`、`advisor`、`buffett` 专项 Agent。
- 不改变前端 NDJSON 基本协议。

## 5. 方案对比

方案A：在 v2 pipeline 内局部增强 / 关键改动：给 `general_chat/tool_plan.py` 增加计划校验函数，给 `general_chat/executor.py` 增加拓扑分批、超时和重试 / 复杂度：低到中 / 依赖：当前 v2 代码 / 优点：改动小，回归范围可控 / 缺点：继续与 Core Runtime 重复建设 / 估时：0.5 到 1.5 天

方案B：推荐。以 Core Runtime 为主线收敛规划能力 / 关键改动：保留 v2 回滚，把 plan validator、policy、execution、reflection 补齐到 core，并让 `GeneralChatAdapter` 输出完整 `ExecutionPlan` / 复杂度：中 / 依赖：现有 core 目录和测试 / 优点：复用已落地的 schema、policy、execution，后续可迁移其他 Agent / 缺点：需要补齐 core runtime 细节，并扩大测试覆盖 / 估时：2 到 4 天

方案C：重建完整自适应 planner / 关键改动：新增独立 planner service，支持计划生成、校验、反思、重规划、多轮任务拆解 / 复杂度：高 / 依赖：更强状态管理、更多测试、可能需要额外 LLM 调用 / 优点：能力上限最高 / 缺点：当前项目还没到必须重建的复杂度，风险和成本偏高 / 估时：1 到 2 周

推荐选择方案B。理由是项目已经有 Core Runtime 雏形，继续在 v2 pipeline 内补齐会产生重复逻辑；直接做方案C又超出当前需求。方案B能最大化复用现有代码，同时保持 `GENERAL_CHAT_PIPELINE=v2` 可回滚。

## 6. 推荐优化路线

### 阶段 1：显式 Plan Validator

目标：先不改变工具行为，只增加计划质量检查能力。

建议新增或完善：

```text
agents/langchain_runtime/core/plan_validation.py
```

校验项：

- step id 唯一。
- `depends_on` 引用必须存在。
- 不允许循环依赖。
- required step 被 policy 阻止时必须写入 `gaps` 或 clarification。
- `single_stock` 且 required data step 缺少股票代码时必须 clarification。
- 工具必须在 adapter allowed tools 内。
- `timeout_seconds` 必须在合理范围内。
- `estimated_cost` 超阈值时写入 risk flag。

输出建议：

```text
PlanValidationResult
  is_valid: bool
  issues: list[PlanIssue]
  risk_flags: list[str]
```

验收：

- 重复 step id 能被拦截。
- 缺失依赖能被定位到具体 step。
- 循环依赖能返回明确错误。
- 低置信度股票名且缺少代码时不执行 required data step。

### 阶段 2：让 Core Execution 成为唯一依赖调度器

目标：让 `depends_on` 在执行层真正生效。

建议：

- `GeneralChatAdapter` 输出的所有 step 使用稳定 id，例如 `current_time`、`structured_market_data`、`mx_search`、`tavily_search`、`sentiment_ai`、`advisor`、`buffett`。
- `advisor` 依赖所有已计划的 evidence/reasoning 前置步骤。
- `sentiment_ai` 依赖 `mx_search`、`tavily_search` 和必要的 `current_time`。
- 不再在 executor 里按工具名写死执行顺序，而是全部通过 `build_tool_batches()`。

验收：

- `current_time + structured_market_data + mx_search + tavily_search` 可以形成正确 batch。
- `advisor` 不会早于 evidence 工具执行。
- 上游工具失败时，下游依赖步骤被 skipped，并写入 gaps。

### 阶段 3：补齐超时、重试与 fallback tools

目标：对齐 `docs/task.md` 的工具容错思想。

建议：

- 在 `ToolStep` 增加或使用已有字段：
  - `timeout_seconds`
  - `retry_count`
  - `fallback_tools`
- 在 execution 层支持：
  - 单工具超时。
  - 指数退避重试。
  - 非 required 工具失败后继续执行。
  - required 工具失败后阻断依赖步骤。
- 在 policy 或 tool registry 层声明 fallback：
  - `tavily_search -> mx_search`，适用于 A 股资讯缺口。
  - `mx_search -> tavily_search`，适用于妙想不可用但可公开网页补查。
  - `structured_market_data -> tavily_search`，仅作为弱 fallback，必须标注“无法验证结构化行情/财务”。

验收：

- 工具异常不会中断整个回答。
- required step 失败会影响依赖步骤，不影响无关步骤。
- fallback 结果在 evidence 中标注 source、confidence、gap。

### 阶段 4：接入 Reflection Gap Recovery

目标：让已有 `core/reflection.py` 从孤立 helper 进入主链路。

建议流程：

```text
execution
  -> evidence
  -> reflection detects gaps
  -> recovery plan once
  -> policy
  -> execution recovery steps
  -> evidence merge
  -> synthesis
```

约束：

- 每次请求最多补查一次。
- recovery step 默认非 required。
- recovery 必须复用 policy gate，不能绕过工具权限和环境变量。
- recovery trace 输出 `gap_search`。

验收：

- `tavily_search` 缺失配置时不会反复尝试 tavily。
- `mx_search` 有配置时可作为一次补查。
- 补查失败后 final answer 明确保留 unresolved gaps。

### 阶段 5：计划可观测性与回归样例

目标：让任务规划过程可以被前端、日志和测试追踪。

建议 trace：

- `planner.decision`：原始 planner 输出和 strong signals 合并结果。
- `plan.validation`：校验结果、issues、risk flags。
- `policy.gate`：allowed、blocked、gaps。
- `tool.batch.started`：batch id、step ids。
- `tool.result`：step id、tool、status、duration、error。
- `reflection.gap_recovery`：触发原因、recovery step。
- `evidence.normalized`：sources、confidence、data_gaps。

验收问题集：

| 问题 | 预期规划 |
| --- | --- |
| 什么是分散投资？ | 无外部工具 |
| 半导体板块最近怎么看？ | current_time、structured_market_data、mx_search、tavily_search |
| 300750 当前 PE 和 ROE 怎么样？ | current_time、structured_market_data |
| 300750 最近有没有雷？ | current_time、mx_search、tavily_search、sentiment_ai |
| 贵州茅台还能上车吗？ | entity resolution、current_time、structured_market_data、mx_search、tavily_search、sentiment_ai、advisor |
| 用巴菲特工具分析 600519，未显式启用 | 不调用 buffett，写入 policy gap |
| 用巴菲特工具分析 600519，显式启用 | 允许 buffett step |

## 7. 建议的数据结构调整

优先复用 `core/state.py`，避免继续扩展 `general_chat/tool_plan.py` 的局部 schema。

建议 `ToolStep` 后续形态：

```text
ToolStep
  id: str
  tool: str
  input: str
  reason: str
  depends_on: list[str]
  required: bool
  timeout_seconds: int
  retry_count: int
  fallback_tools: list[str]
  estimated_cost: dict
  metadata: dict
```

建议 `ExecutionPlan` 后续形态：

```text
ExecutionPlan
  goal: str
  steps: list[ToolStep]
  estimated_cost: dict
  confidence: float
  validation: PlanValidationResult
```

## 8. 影响范围

预期影响文件：

- `agents/langchain_runtime/core/state.py`：补充字段或保持兼容扩展。
- `agents/langchain_runtime/core/policy.py`：接入 plan validation 结果和 fallback 权限。
- `agents/langchain_runtime/core/execution.py`：增加超时、重试、fallback、batch trace。
- `agents/langchain_runtime/core/reflection.py`：接入 runtime 主流程。
- `agents/langchain_runtime/core/runtime.py`：增加 plan validation 与 reflection 阶段。
- `agents/langchain_runtime/general_chat/adapter.py`：输出更完整的 `ExecutionPlan`。
- `backend/tests/test_agent_core_runtime.py`：补齐 core 行为测试。
- `backend/tests/test_langchain_runtime.py`：保留 v2 回归测试，新增 core pipeline 场景。

不建议修改：

- 前端 NDJSON 消费逻辑，除非要展示更丰富 trace。
- 专项 Agent 主流程。
- 数据库 schema。

## 9. 风险与回滚

主要风险：

- Core Runtime 默认启用后，原 v2 pipeline 的部分行为可能变化。
- 环境变量 policy 更严格后，某些本来会尝试执行的工具会被提前阻止。
- 增加超时和重试后，响应耗时可能变长。
- reflection 补查如果约束不严，可能造成重复搜索或成本上升。

风险控制：

- 默认仍保留 `GENERAL_CHAT_PIPELINE=v2`，先在 `core` 模式灰度验证。
- 所有新增校验先以 trace/gap 形式观察，再逐步变为 hard block。
- recovery 限制为最多一次。
- required/fallback 规则必须有单元测试。

回滚步骤：

1. 将环境变量切换为 `GENERAL_CHAT_PIPELINE=v2`。
2. 重启后端服务。
3. 如果 v2 异常，再切换为 `GENERAL_CHAT_PIPELINE=v1`。
4. 由于建议方案不涉及数据库迁移，回滚不需要数据修复。

## 10. 分阶段任务拆解

| 阶段 | Task | Owner | 输出 |
| --- | --- | --- | --- |
| 1 | 设计并实现 plan validator | backend | `core/plan_validation.py`、单元测试 |
| 2 | 将 validator 接入 runtime planning 后、policy 前 | backend | `runtime.py` trace、失败处理 |
| 3 | 完善 `GeneralChatAdapter` 的 step id、depends_on、estimated_cost | backend | 更完整 `ExecutionPlan` |
| 4 | execution 支持 timeout、retry、fallback | backend | execution 测试、错误封装 |
| 5 | reflection recovery 接入 runtime | backend | `gap_search` trace、一次补查测试 |
| 6 | core pipeline 灰度验证 | backend | 手动验证记录、回滚确认 |

## 11. 验收标准

功能验收：

- 计划校验能发现重复 step id、缺失依赖、循环依赖、不可用工具。
- 工具执行顺序完全由 `depends_on` 决定。
- 工具失败后不会丢失已有 evidence。
- required 工具失败会阻断依赖步骤，并形成明确 gap。
- 非 required 工具失败不会阻断 final answer。
- reflection 最多补查一次。
- final answer 只消费 evidence context，不直接调用工具。

可观测性验收：

- 每次 core pipeline 请求至少包含 intent、policy、tool_results、evidence_merge trace。
- 工具结果包含 step id、tool、status、duration、error。
- policy gaps 和 evidence gaps 能进入最终回答上下文。

回归验收：

- `GENERAL_CHAT_PIPELINE=v2` 行为不受影响。
- `GENERAL_CHAT_PIPELINE=core` 能跑通纯概念、行业、个股行情、个股舆情、综合投资建议、buffett 权限场景。
- 已有 `backend/tests/test_agent_core_runtime.py` 和 general chat 相关测试继续通过。

## 12. 手动验证步骤

不自动执行服务启动时，可按以下方式手动验证：

```text
GENERAL_CHAT_PIPELINE=core
问题：什么是分散投资？
预期：无外部工具，直接解释概念。
```

```text
GENERAL_CHAT_PIPELINE=core
问题：半导体板块最近怎么看？
预期：生成 current_time、structured_market_data、mx_search、tavily_search 计划；缺少配置时输出 gaps。
```

```text
GENERAL_CHAT_PIPELINE=core
问题：300750 当前 PE 和 ROE 怎么样？
预期：结构化行情/财务数据是 required evidence；不应依赖自由工具调用。
```

```text
GENERAL_CHAT_PIPELINE=core
问题：用巴菲特工具分析 600519
selected_tools=[]
预期：buffett 被 policy 阻止，并写入 gap。
```

```text
GENERAL_CHAT_PIPELINE=core
问题：用巴菲特工具分析 600519
selected_tools=["buffett"]
预期：允许进入 buffett step。
```

## 13. 推荐下一步

建议下一步先做“阶段 1：Plan Validator”。这是最小副作用的优化入口，不会改变工具真实执行行为，但能先把计划质量问题暴露出来。待 validator 的 trace 和测试稳定后，再把 Core Runtime 的 execution、reflection 逐步设为主线。
