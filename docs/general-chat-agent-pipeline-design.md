# 通用聊天 Agent 链路重构设计

## 目标

将当前通用聊天链路从“默认绑定多个工具 + 关键词预检 + LLM 自由工具调用”调整为一条可解释、可测试、可追踪的 Agent Pipeline。

核心目标：

- 工具触发逻辑明确，不依赖单一宽泛关键词。
- 先生成结构化计划，再由后端确定性执行工具。
- 股票名、股票代码、行情、财务、舆情、投资建议各自有清晰边界。
- 所有工具结果汇总为 evidence，再交给最终 LLM 生成回答。
- 工具不可用、信息不足、股票无法识别时有明确 fallback。

## 当前问题

当前实现主要集中在 `agents/langchain_runtime/coordinator.py`：

- `GENERAL_CHAT_TOOLS` 每次都会注册 `current_time`、`tavily_search`、`mx_search`、`mx_data`。
- `_needs_general_research()` 使用关键词触发工具预检，关键词包含 `AI`、`关注`、`适合` 等较宽泛词。
- 预检命中后默认并行调用 `tavily_search` 和 `mx_search`，需要行情/财务时再加 `mx_data`。
- `selected_tools` 当前只允许 `buffett`，还没有形成完整工具选择机制。
- 最终上下文中混合了工具原文、摘要和历史上下文，缺少统一 evidence schema。

这些问题会导致：

- 普通问题可能触发不必要的外部工具。
- 同一个问题既可能被规则触发，也可能被 LLM agent 自行触发工具。
- 工具调用原因、证据来源、信息缺口不够清晰。
- 后续增加工具时，触发规则会继续堆在 coordinator 里。

## 推荐架构

采用 `Planner + Deterministic Tool Graph + Evidence Merger + Final LLM`。

```text
User Message
  -> Context Bootstrap
  -> Intent Planner
  -> Entity Resolver
  -> Tool Plan Normalizer
  -> Tool Executor
  -> Evidence Merger
  -> Final Answer LLM
  -> Stream Events
```

关键原则：

- LLM Planner 只负责输出结构化计划，不直接调用工具。
- LLM Planner 是主判断器，负责理解同义词、省略表达和复杂金融语义。
- 后端根据强确定信号、planner 结果、工具可用性和安全策略生成最终 tool plan。
- 工具执行阶段由后端确定性控制，可并行的工具才并行。
- Final LLM 不再拥有自由调用工具权限，只消费 evidence context。

## 模块拆分

建议新增或拆分以下模块：

```text
agents/langchain_runtime/general_chat/
  planner.py              # 意图识别和结构化计划
  entities.py             # 股票代码/股票名称识别与补全
  tool_plan.py            # 计划归一化、权限过滤、依赖排序
  executor.py             # 工具执行与并行控制
  evidence.py             # 证据结构化、去重、截断、缺口汇总
  prompts.py              # Planner 和 Final Answer prompt
  pipeline.py             # 对外主入口
```

保留 `tool_registry.py` 作为工具注册表，但工具注册表只描述能力，不直接决定触发。

## 状态结构

Pipeline 内部维护一个 `GeneralChatState`：

```python
class GeneralChatState(TypedDict):
    user_message: str
    history: list[dict]
    user_preferences: str
    current_time: str
    planner_decision: dict
    entities: list[dict]
    tool_plan: list[dict]
    tool_results: list[dict]
    evidence: list[dict]
    gaps: list[str]
    final_answer: str
```

Planner 输出建议：

```json
{
  "needs_current_time": true,
  "needs_web_search": true,
  "needs_stock_resolution": true,
  "needs_market_data": true,
  "needs_financial_data": true,
  "needs_sentiment": true,
  "needs_advisor": true,
  "needs_buffett": false,
  "stock_mentions": ["贵州茅台"],
  "stock_codes": [],
  "topic_type": "stock_investment_judgement",
  "missing_fields": ["stock_code"],
  "confidence": 0.86,
  "reason": "用户询问个股近期是否适合买入，需要补全股票代码并获取最新行情、财务和舆情。"
}
```

工具计划建议：

```json
[
  {
    "tool": "current_time",
    "reason": "问题涉及近期判断，需要确认当前日期。",
    "depends_on": [],
    "required": true
  },
  {
    "tool": "stock_resolver",
    "input": "贵州茅台",
    "reason": "用户提供股票名但没有股票代码。",
    "depends_on": [],
    "required": true
  },
  {
    "tool": "mx_data",
    "input": "600519 最新行情 估值 财务",
    "reason": "需要行情、估值和财务证据。",
    "depends_on": ["stock_resolver"],
    "required": true
  }
]
```

Evidence 建议：

```json
{
  "source": "mx_data",
  "category": "market_data",
  "entity": {"code": "600519", "name": "贵州茅台"},
  "as_of": "2026-06-07",
  "summary": "工具返回的核心行情/估值摘要。",
  "raw_excerpt": "截断后的关键原文。",
  "confidence": 0.8,
  "gaps": []
}
```

## 工具触发规则

工具触发不能只依赖关键词。关键词容易漏掉同义词、省略表达和口语化金融语义，例如：

- “还能上车吗？”通常是投资建议。
- “贵不贵？”通常是估值判断。
- “有没有雷？”通常是风险、负面新闻和舆情。
- “基本盘稳不稳？”通常是财务、经营质量和基本面。
- “这个方向拥挤吗？”通常是行业热度、资金交易和风险。
- “性价比怎么样？”通常是估值、质量、风险和预期收益的综合判断。

因此触发逻辑分三层：Semantic Planner、Strong Signals、Policy Gate。

### 1. Semantic Planner

LLM Planner 是主判断器，用于理解用户真实意图。它必须覆盖显式关键词之外的复杂表达，例如：

- “这个方向还值得看吗？”
- “按我的偏好，最近应该避开哪些板块？”
- “茅台现在是不是性价比不高？”
- “光模块这轮是不是太拥挤了？”
- “这家公司有没有雷？”
- “还能不能上车？”

Planner 必须输出 JSON，不能直接回答用户，也不能调用工具。

Planner 需要判断：

| 字段 | 含义 |
| --- | --- |
| `needs_current_time` | 是否需要确认当前日期或数据时点 |
| `needs_web_search` | 是否需要宏观、政策、行业、海外或跨市场最新信息 |
| `needs_stock_resolution` | 是否需要将股票名补全为股票代码 |
| `needs_market_data` | 是否需要行情、价格、涨跌、估值等市场数据 |
| `needs_financial_data` | 是否需要财务、业绩、利润、ROE 等基本面数据 |
| `needs_sentiment` | 是否需要新闻、公告、研报、利好利空、负面舆情 |
| `needs_advisor` | 是否需要买卖、配置、仓位、风险匹配等投资参考 |
| `needs_buffett` | 是否需要巴菲特框架，且必须由用户显式启用 |

### 2. Strong Signals

Strong Signals 不是主判断器，只处理确定性强、误判成本低的信号。它的作用是补强 planner，而不是替代 planner。

| 信号 | 处理 |
| --- | --- |
| 6 位 A 股代码，如 `600519`、`000001`、`300750` | 直接识别为 stock entity |
| 明确日期词，如 `今天`、`当前`、`最新`、`最近` | 强制 `needs_current_time=true` |
| 用户显式启用 `buffett` | 允许 planner 设置 `needs_buffett=true` |
| 用户显式关闭外部搜索 | 强制 `needs_web_search=false` |
| 工具环境变量缺失 | 对应工具不可执行，只写入 gaps |

不要用关键词表穷举所有金融意图。比如 `买入` 可以作为强信号，但 `上车`、`还能看吗`、`性价比` 这类表达应由 Semantic Planner 理解。

### 3. Policy Gate

归一化 planner 结果时执行：

- `confidence < 0.6` 且缺少关键实体：先澄清，不调用昂贵工具。
- 涉及个股行情/财务/投资建议但没有股票代码：先执行股票补全。
- 股票补全有多个候选且置信度不足：让用户确认。
- 工具缺少环境变量：跳过该工具，将缺口写入 `gaps`。
- 用户显式关闭外部搜索时：不调用 web search，只说明信息可能不完整。
- `buffett` 未显式启用时，即使 planner 判断适合巴菲特框架，也不能调用 `buffett`。
- Final LLM 不能再自行调用工具，只能消费 evidence 和 gaps。

## 推荐执行链路

### 场景一：纯概念问题

用户：“什么是分散投资？”

```text
Planner: 不需要最新数据、不需要工具
Executor: 不调用工具
Final LLM: 基于通用金融知识和用户偏好回答
```

### 场景二：行业近期判断

用户：“最近光模块还能关注吗？”

```text
current_time
  -> tavily_search + mx_search 并行
  -> evidence merger
  -> final LLM
```

不调用 `mx_data`，因为没有明确个股，也没有要求具体行情/估值。

### 场景三：股票名无代码

用户：“贵州茅台最近适合买吗？”

```text
current_time
  -> stock_resolver
  -> mx_data + mx_search + tavily_search 并行
  -> evidence merger
  -> advisor summary
  -> final LLM
```

如果 `stock_resolver` 返回多个候选：

```text
澄清：我识别到多个可能标的，请确认具体股票。
```

### 场景四：代码 + 财务问题

用户：“600519 当前 PE 和 ROE 怎么样？”

```text
current_time
  -> mx_data
  -> evidence merger
  -> final LLM
```

不调用 web search，不调用 mx_search。

### 场景五：代码 + 舆情问题

用户：“300750 最近有没有负面新闻？”

```text
current_time
  -> mx_search + tavily_search 并行
  -> sentiment summary
  -> final LLM
```

一般不调用 `mx_data`，除非用户同时问行情、估值、财务或投资建议。

### 场景六：综合投资建议

用户：“300750 最近还能买入吗？按我的稳健偏好。”

```text
current_time
  -> mx_data + mx_search + tavily_search 并行
  -> evidence merger
  -> advisor consumes evidence
  -> final LLM with user preferences
```

advisor 不直接查原始数据，只消费 evidence。

## 工具执行策略

工具分为三类：

### Bootstrap 工具

- `current_time`

用于确认当前日期。只有涉及当前、近期、最新、行情、新闻、投资判断时调用。纯概念问题不调用。

### Evidence 工具

- `tavily_search`
- `mx_search`
- `mx_data`
- `stock_resolver`

这些工具产生外部证据。

执行原则：

- 无依赖的 evidence 工具可以并行。
- 依赖股票代码的工具必须等 `stock_resolver` 完成。
- `mx_data` 只在存在股票代码且需要行情/估值/财务时调用。
- `mx_search` 优先用于 A 股新闻、公告、研报。
- `tavily_search` 优先用于宏观、海外、行业、跨市场信息。

### Reasoning 工具

- `sentiment`
- `advisor`
- `buffett`

这些工具不直接决定事实，只对 evidence 做分析。

执行原则：

- `sentiment` 消费新闻/公告/研报 evidence。
- `advisor` 消费行情、财务、舆情、用户偏好 evidence。
- `buffett` 仅在用户显式启用且有明确股票代码时调用。

## 并行控制

并行只发生在工具之间没有依赖时。

可以并行：

```text
mx_search + tavily_search
mx_data + mx_search + tavily_search
```

不能并行：

```text
stock_resolver -> mx_data
stock_resolver -> buffett
evidence merger -> advisor
advisor -> final LLM
```

建议 executor 根据 `depends_on` 自动分批执行：

```text
Batch 1: current_time, stock_resolver
Batch 2: mx_data, mx_search, tavily_search
Batch 3: sentiment, advisor
Batch 4: final_answer
```

## Prompt 边界

### Planner Prompt

要求：

- 只输出 JSON。
- 不调用工具。
- 不回答用户。
- 给出 `confidence` 和 `reason`。
- 明确区分 `needs_web_search`、`needs_market_data`、`needs_financial_data`、`needs_sentiment`、`needs_advisor`。

### Final Answer Prompt

要求：

- 只基于 evidence 和用户偏好回答。
- 明确信息缺口。
- 不复述工具调用过程。
- 投资建议必须包含风险提示。
- 不承诺收益。
- 输出结构建议：

```text
结论
关键依据
风险点
信息缺口
观察条件
```

## Stream Event 建议

保持现有 NDJSON 协议，但增加更清晰的阶段：

```json
{"type": "status", "stage": "planning", "content": "正在判断是否需要工具..."}
{"type": "status", "stage": "resolving_entity", "content": "正在识别股票标的..."}
{"type": "status", "stage": "tool_execution", "content": "正在获取行情和舆情证据..."}
{"type": "status", "stage": "evidence_merge", "content": "正在汇总证据..."}
{"type": "delta", "content": "..."}
{"type": "done"}
```

## 回退策略

| 场景 | 回退 |
| --- | --- |
| Planner JSON 解析失败 | 使用 Strong Signals 生成最小 tool plan |
| 股票名无法补全 | 询问用户补充 6 位股票代码 |
| 股票名多个候选 | 返回候选列表让用户确认 |
| `TAVILY_API_KEY` 缺失 | 跳过 tavily，记录 web search 缺口 |
| `MX_APIKEY` 缺失 | 跳过 mx 工具，说明无法确认 A 股行情/资讯 |
| 工具超时 | 返回已有 evidence，并标注超时缺口 |
| 所有工具失败 | 用通用金融知识回答，但明确无法验证最新数据 |
| Final LLM 空响应 | 返回 evidence summary fallback |

## 迁移步骤

1. 新增 `general_chat` 子模块，不直接删除当前 coordinator 逻辑。
2. 抽出 planner schema、tool plan schema、evidence schema。
3. 将 `_needs_general_research()` 拆成 Strong Signals、Policy Gate 和 planner fallback。
4. 新增 deterministic executor，替代当前 `_build_general_research_context()` 内部并行逻辑。
5. Final LLM 改为消费 evidence context，不再绑定默认工具。
6. 将 `coordinator_general_chat_stream()` 切到新 pipeline。
7. 保留旧链路 feature flag，便于回滚。

## 验收用例

| 用户问题 | 预期工具 |
| --- | --- |
| 什么是分散投资？ | 无工具 |
| 最近光模块还能关注吗？ | current_time、tavily_search、mx_search |
| 贵州茅台最近适合买吗？ | current_time、stock_resolver、mx_data、mx_search、tavily_search、advisor |
| 600519 当前 PE 和 ROE 怎么样？ | current_time、mx_data |
| 300750 最近有没有负面新闻？ | current_time、mx_search、tavily_search、sentiment |
| 按我的稳健偏好，300750 还能买吗？ | current_time、mx_data、mx_search、tavily_search、advisor |
| 巴菲特工具分析 600519 | current_time、buffett，前提是用户显式启用 buffett |
| 最近市场风险有哪些？ | current_time、tavily_search、mx_search |

## 测试建议

单元测试：

- Planner JSON 解析成功、失败 fallback。
- Semantic Planner 能识别同义表达，例如 `上车`、`贵不贵`、`有没有雷`、`性价比`。
- Strong Signals 只覆盖股票代码、明确日期词、用户显式开关等强确定信号。
- Policy Gate 能修正 planner 的不安全计划。
- 股票名无代码时先触发 resolver。
- 无股票代码时不调用 `mx_data`。
- `mx_data` 只在行情/估值/财务/投资建议场景触发。
- `buffett` 只有用户显式启用时触发。
- 工具缺少环境变量时写入 gaps。

集成测试：

- 通用聊天不再进入股票 Agent 路由。
- 工具执行顺序符合依赖。
- 可并行工具确实进入同一 batch。
- Final LLM 收到的是 evidence context，不是未结构化工具原文。
- 旧链路 feature flag 可回滚。

## 回滚方案

新增配置：

```text
GENERAL_CHAT_PIPELINE=v2
```

取值：

- `v1`：旧 coordinator 通用聊天链路。
- `v2`：新 Planner + Tool Graph 链路。

上线初期默认可先使用 `v1`，在测试环境打开 `v2`。验证通过后再切换默认值。

## 最小实现边界

第一阶段只做这些：

- Planner schema。
- Hard rules。
- Tool plan normalizer。
- Deterministic executor。
- Evidence merger。
- Final LLM 消费 evidence。
- 保留 `current_time`、`tavily_search`、`mx_search`、`mx_data`、`buffett`。

暂不做：

- LangGraph 重构。
- 新增复杂股票主数据服务。
- 多轮任务规划。
- 用户自定义工具权限管理。

这样可以先解决最关键的问题：工具触发可控、链路可追踪、结果可验证。
