# 工具调用模块优化路线图

## 目标与边界

本文基于 `docs/task.md` 中“工具选择错误、参数格式错误、调用超时、结果解析失败”的问题清单，结合当前 `agents/langchain_runtime` 已实现的工具注册、计划、策略、执行和 evidence 链路，整理一份可落地的模块优化路线。

核心目标：

- 提升工具选择的确定性，降低普通问题误触发外部工具的概率。
- 将工具参数、执行结果、错误和信息缺口统一为可验证的数据结构。
- 为超时、重试、fallback 和降级提供明确边界，避免工具失败直接污染最终回答。
- 让工具调用过程可追踪、可测试、可回滚，便于后续新增工具。

重要边界：

- 本文只规划工具调用模块优化，不修改当前运行代码。
- 不改变现有业务工具能力边界，仍以 `current_time`、`structured_market_data`、`mx_search`、`tavily_search`、`advisor`、`buffett` 等工具为主要对象。
- 不自动新增测试文件；后续实施时再按具体变更补测试。
- 金融数据仅作为 evidence，不生成确定性收益承诺，不构成投资建议。

## 当前实现概览

当前工具调用链路已经从“模型自由调用工具”逐步收敛为“结构化计划 + 后端确定性执行”：

```text
User Message
  -> GeneralChatAdapter.perceive
  -> build_tool_plan
  -> apply_policy
  -> execute_plan
  -> build_evidence
  -> synthesize
```

关键模块：

- `agents/langchain_runtime/tool_registry.py`：维护工具描述、能力、freshness、fallback、环境变量依赖与 query function。
- `agents/langchain_runtime/general_chat/tool_plan.py`：将 planner 输出归一化为工具步骤。
- `agents/langchain_runtime/general_chat/adapter.py`：连接通用聊天 pipeline 与 Agent Core Runtime，提供 allowed tools、env requirements 和 tool funcs。
- `agents/langchain_runtime/core/policy.py`：做工具允许列表、显式启用、环境变量和澄清门禁。
- `agents/langchain_runtime/core/execution.py`：按依赖构建批次，支持并行执行、失败依赖跳过和错误包装。
- `agents/langchain_runtime/core/evidence.py`：把工具结果和策略缺口统一整理为 evidence context。
- `agents/langchain_runtime/middleware.py`：将 LangChain 工具异常转为模型可读的 tool message。

已具备的能力：

- 工具注册表可描述工具能力、适用场景、freshness 和环境变量依赖。
- 工具计划有 `required`、`depends_on`、`timeout_seconds` 等字段。
- 策略层能阻止未授权工具、缺少环境变量的工具，以及未显式启用的 `buffett`。
- 执行层能按依赖批处理并行工具，失败工具不会直接抛出到最终回答阶段。
- Evidence 层能降低错误结果置信度，并汇总信息缺口。

主要缺口：

- `ToolStep.timeout_seconds` 已存在，但执行层尚未真正按单步 timeout 控制。
- 工具 query function 普遍返回 plain text，缺少统一 `ToolResult` schema。
- 重试与 fallback 主要停留在工具描述文本中，尚未形成可执行策略。
- 参数解析仍以自然语言和简单字符串解析为主，结构化参数校验不足。
- 工具选择有 planner 和规则归一化，但工具描述、触发条件、输入示例还不够标准化。
- 观测事件能看到结果，但缺少统一 latency、retry、fallback、cache、quota 等指标字段。

## 问题映射与优化方向

| task.md 问题 | 当前状态 | 优化方向 |
| --- | --- | --- |
| 工具选择错误 | 已有 planner、tool_plan、policy，但工具描述和触发规则还可细化 | 建立工具能力矩阵、输入示例、互斥规则和 required/fallback 规则 |
| 参数格式错误 | `ToolStep` 有基础字段，部分工具自行解析 query 字符串 | 为工具定义参数 schema，执行前做校验、默认值填充和类型转换 |
| 调用超时 | `tavily_search` 内部有 HTTP timeout，执行层未按 step timeout 管理 | 在执行层支持单工具 timeout、总耗时预算和超时错误标准化 |
| 结果解析失败 | Evidence 会识别错误关键词，但工具结果仍是文本 | 引入统一 `ToolResult`，区分 success、data、summary、error、gaps、metadata |
| 重试和 fallback | 注册表有 fallback 文案，执行层没有实际 fallback 编排 | 引入 retry policy、fallback map 和可追踪 fallback event |

## 推荐架构

推荐保持当前 Agent Core Runtime 主线，并在工具调用模块内补齐三个标准化层：

```text
Tool Registry
  -> Tool Selection Contract
  -> Tool Argument Schema
  -> Tool Execution Policy
  -> ToolResult Normalizer
  -> Evidence Merger
```

### 1. Tool Selection Contract

目的：让 planner 和后端规则使用同一套工具能力说明。

建议为每个工具补齐以下字段：

- `name`：稳定工具名。
- `category`：工具类别，如 `time`、`web_search`、`a_share_data`。
- `capabilities`：可满足的能力集合。
- `best_for`：最适合的问题类型。
- `not_for`：不适合或禁止触发的场景。
- `required_inputs`：必须输入，例如股票代码、搜索 query。
- `examples`：2-3 个触发示例和 1 个反例。
- `freshness`：数据时效标签。
- `requires_env`：环境变量依赖。
- `fallback_tools`：可执行 fallback 工具名列表。
- `risk_notes`：数据滞后、额度、合规或解释限制。

当前 `ToolDescriptor` 已覆盖其中一部分，后续可在不破坏调用方的前提下增量补字段。

### 2. Tool Argument Schema

目的：降低参数格式错误和字符串解析歧义。

建议为核心工具定义参数模型：

- `current_time`：`timezone`，默认 `Asia/Shanghai`。
- `tavily_search`：`query`、`time_range`、`max_results`、`include_answer`。
- `mx_search`：`query`、`entity_code`、`information_types`、`max_items`。
- `structured_market_data`：`target_type`、`target`、`question`、`fields`。
- `buffett`：`stock_code`、`stock_name`、`analysis_focus`。

执行前统一完成：

- 空值校验。
- 股票代码格式校验。
- `target_type` 枚举校验。
- `max_results` 等数值边界校验。
- 缺省值填充。
- 结构化参数到旧 query 字符串的兼容转换。

短期可先在 `ToolStep.metadata` 或 `ToolStep.input` 外层增加兼容 parser，不立即要求所有工具改签名。

### 3. Tool Execution Policy

目的：把超时、重试、并发、fallback 从工具内部散落逻辑收敛到执行层。

建议新增或扩展执行策略：

- `timeout_seconds`：使用 `ToolStep.timeout_seconds` 做单步超时控制。
- `max_retries`：按工具类别配置，默认 0 或 1，联网类可 1-2 次。
- `retryable_errors`：网络错误、HTTP 429/5xx、临时连接失败。
- `non_retryable_errors`：参数错误、缺少环境变量、权限未启用、股票代码缺失。
- `backoff`：指数退避，设置最大等待上限。
- `fallback_tools`：主工具失败后触发替代工具，但必须记录原工具失败原因。
- `max_parallel_tools`：保留当前执行层并发控制，并可按工具类别限制。

建议策略：

| 工具 | timeout | retry | fallback |
| --- | ---: | ---: | --- |
| `current_time` | 3s | 0 | 无 |
| `tavily_search` | 20s | 1 | `mx_search`，仅限 A 股资讯场景 |
| `mx_search` | 20s | 1 | 无，失败后标注资讯缺口 |
| `structured_market_data` | 30s | 1 | 无，失败后标注行情/财务缺口 |
| `advisor` | 60s | 0 | 跳过 advisor，由最终 LLM 基于 evidence 回答 |
| `buffett` | 60s | 0 | 返回缺口，不替代为普通 advisor |

### 4. ToolResult Normalizer

目的：避免工具 plain text 直接流入 evidence，降低结果解析失败风险。

建议统一结构：

```json
{
  "tool": "structured_market_data",
  "success": true,
  "status": "ok",
  "input": {},
  "summary": "结构化个股数据已返回行情、财务、公司概况和股东信息。",
  "data": {},
  "raw_text": "截断前或兼容文本",
  "error": "",
  "gaps": [],
  "metadata": {
    "source": "backend market_service -> mx_data",
    "freshness": "near_real_time",
    "from_cache": false,
    "quota_exhausted": false,
    "duration_ms": 1200,
    "retry_count": 0,
    "fallback_from": ""
  }
}
```

与现有 `ToolExecutionResult` 的关系：

- `ToolExecutionResult` 保留执行层字段，如 `step_id`、`duration_ms`、`status`。
- `ToolResult` 表达工具业务结果，可放入 `ToolExecutionResult.metadata["tool_result"]`，也可后续替代 `output`。
- Evidence 层优先消费 `ToolResult.summary`、`ToolResult.raw_text`、`ToolResult.gaps` 和 `metadata`。

## 分阶段实施路线

### Phase 1：低风险标准化补强

目标：不改工具签名，先提升可解释性和可测试性。

关键改动：

- 扩展 `ToolDescriptor`，补齐 `not_for`、`examples`、`fallback_tools`、`risk_notes`。
- 在 `tool_registry_context()` 中输出更清晰的触发边界。
- 为 `build_tool_plan()` 增加工具选择注释规则，减少不必要的 `tavily_search` 和 `mx_search` 同时触发。
- 在 `ToolExecutionResult.metadata` 中补充 `required`、`depends_on`、`timeout_seconds`、`reason`。
- Evidence 层根据工具 metadata 展示更稳定的信息缺口摘要。

验收标准：

- 常见普通聊天不触发外部工具。
- 个股、板块、宏观、新闻问题的工具计划可解释。
- 策略阻止工具时，trace 能看到具体 step id、tool 和 reason。
- 当前测试不需要大规模改动，仅新增少量 registry 和 plan 断言。

估时：0.5-1 天。

回滚方式：

- 回退 `ToolDescriptor` 新字段和 context 输出。
- 保留原有 query function 和执行流程，不影响工具实际调用。

### Phase 2：参数 schema 与超时重试

目标：把参数错误和超时失败控制在执行层。

关键改动：

- 新增工具参数模型，至少覆盖 `structured_market_data`、`tavily_search`、`mx_search`。
- 在执行前做参数 validation，参数错误直接生成 `status=skipped` 或 `status=error` 的标准结果。
- 执行层使用 `timeout_seconds` 控制单步工具耗时。
- 增加 retry policy，区分 retryable 和 non-retryable 错误。
- 将 retry 次数、最后错误、超时信息写入 `ToolExecutionResult.metadata`。

验收标准：

- 空 query、非法股票代码、非法 `target_type` 不进入实际工具调用。
- 超时工具返回标准错误，不阻塞下游 synthesis。
- 网络临时失败最多按策略重试，重试次数可在 trace 中看到。
- 依赖失败时，下游步骤仍按当前逻辑跳过。

估时：1-2 天。

回滚方式：

- 关闭 retry 和 timeout policy，恢复当前 `_execute_step()` 直接调用方式。
- 参数 schema 保留为只读校验，不改变工具实际入参。

### Phase 3：ToolResult 与 fallback 编排

目标：将工具业务结果标准化，并实现可追踪 fallback。

关键改动：

- 引入 `ToolResult` 数据结构。
- 为现有工具增加 result normalizer，先兼容 plain text，逐步转结构化 data。
- 在执行层读取 `ToolDescriptor.fallback_tools`，主工具失败时生成 fallback step。
- fallback 只在明确场景启用，例如 A 股资讯场景中 `tavily_search` 失败后尝试 `mx_search`。
- Evidence 层展示 `fallback_from`、原始失败、替代工具结果和剩余缺口。

验收标准：

- 主工具失败和 fallback 成功时，最终 evidence 同时保留原失败和 fallback 证据。
- fallback 不会掩盖 required tool 的失败。
- `buffett` 不被普通 advisor 替代，避免语义越界。
- quota、cache、freshness 等 metadata 能传入 evidence。

估时：2-3 天。

回滚方式：

- 停用 fallback map，只保留主工具结果。
- Evidence 层回退到消费 `ToolExecutionResult.output`。

### Phase 4：观测指标与质量闭环

目标：让工具调用质量可衡量。

关键改动：

- 统一记录 `tool_call_started`、`tool_call_completed`、`tool_call_failed`、`tool_call_retried`、`tool_call_fallback` 事件。
- 为每次运行生成 tool summary，包括工具数、成功数、失败数、跳过数、总耗时、重试数、fallback 数。
- 在开发环境保留 trace，生产环境按需脱敏和采样。
- 增加典型金融问题 golden cases，验证工具计划和 evidence 缺口。

验收标准：

- 任一回答都能追踪到工具调用计划、执行结果和 evidence 来源。
- 工具失败率、平均耗时、fallback 命中率可统计。
- 新增工具必须提供 descriptor、参数 schema、result normalizer 和最小测试。

估时：1-2 天。

回滚方式：

- 关闭新增观测事件，不影响核心执行。
- 保留旧 telemetry `synthesis.completed`。

## 新增工具接入规范

后续新增工具建议按以下步骤接入：

1. 在 `tool_registry.py` 增加 `ToolDescriptor`，写清能力、freshness、适用场景和 fallback。
2. 定义参数 schema，明确 required fields 和默认值。
3. 实现 query function，保证空参数和缺少配置时返回标准错误。
4. 提供 result normalizer，将返回内容转成 `ToolResult`。
5. 在 `GeneralChatAdapter.allowed_tools` 和 `tool_funcs()` 中注册。
6. 在 `build_tool_plan()` 中添加触发条件、依赖和 required 规则。
7. 在 `core/evidence.py` 中补充 source quality。
8. 补充最小测试：policy、plan、execution、evidence 至少覆盖一个。

## 手动验证场景

建议后续实施后用以下问题验证：

- “什么是分散投资？”：不应触发外部金融工具。
- “现在 A 股市场怎么样？”：应触发 `current_time` 和 `structured_market_data`，必要时补资讯工具。
- “宁德时代今年涨了还是跌了？”：应需要 6 位代码或解析出代码后调用结构化行情。
- “300750 最近有没有利空？”：应调用 `current_time`、`mx_search`、`tavily_search`，并汇总资讯缺口。
- “用巴菲特工具分析 600519”：仅在用户显式启用 `buffett` 时调用，否则 policy 标注阻止原因。
- “调用一个不存在的工具”：应被 policy 阻止，不进入执行层。
- “TAVILY_API_KEY 未配置时查海外政策”：应标注联网搜索缺口，不编造最新信息。

## 风险与控制

主要风险：

- 标准化过度导致短期改造范围扩大。
- fallback 自动触发后可能引入不相关证据。
- 重试增加延迟和外部 API 额度消耗。
- 结构化参数与现有自然语言 query 兼容不当，可能影响工具命中。

控制措施：

- 优先采用 metadata 和 normalizer 兼容旧输出，不一次性重写所有工具。
- fallback 必须有工具类别和场景限制，不能只按失败就无条件替代。
- retry 默认保守开启，只对网络临时错误启用。
- 每个阶段都有独立回滚点，避免同时改 planner、executor、evidence 三层。

## 推荐优先级

短期优先级：

1. 补强 `ToolDescriptor` 和工具选择上下文。
2. 在执行结果 metadata 中记录 step reason、timeout、依赖和 required。
3. 增加参数校验，先覆盖空 query、股票代码和 target_type。
4. 实现执行层 timeout 和保守 retry。

中期优先级：

1. 引入 `ToolResult` normalizer。
2. 将 evidence 消费从关键词识别升级为结构化 gaps。
3. 实现有限 fallback 编排。
4. 建立工具调用质量指标。

最终状态：

- 工具选择可解释。
- 参数错误可拦截。
- 超时和临时失败可控。
- 工具结果可结构化追踪。
- 信息缺口能稳定进入最终回答。
- 新增工具有明确接入规范和验收路径。
