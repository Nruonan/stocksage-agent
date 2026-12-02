# 对话上下文与记忆层设计（多智能体版）

> 状态：设计评审稿
> 适用代码：`backend/app/services/chat_service.py`、`record_service.py`、`history_service.py`、`session_insight_service.py`、`preference_service.py`、`agents/langchain_runtime/context.py`
> 关联文档：`docs/langgraph-orchestration-design.md`（编排层）、`docs/deep-research-multi-agent-design.md`（深度研究多智能体）

---

## 一、结论先行

现有四层上下文（会话消息 / 组装 / 长期洞察 / 模型侧压缩）在**单 Agent 对话**下是够用的，但多智能体下有三个结构性缺陷，必须重设计：

1. **上下文是"一份大 blob"，会被复制进每个子 Agent**——正是深度研究文档第一节明令禁止的"N² 上下文复制"。
2. **记忆作用域只有"用户"一级**，`session_insights` 每用户一行，无法表达「这只票的这只维度上用户关心什么」。
3. **压缩只有字符裁剪，没有预算与可见性概念**，导致既浪费 token 又可能把关键约束裁掉。

改造方向不是"再加一层记忆"，而是把上下文从"拼字符串"升级为**带契约的 Context Block**：每个块声明**作用域、可见性、优先级、token 预算、时效**，由统一组装器按「哪个 Agent、做什么任务」按需裁剪。

同时明确三处存储的职责边界，避免 LangGraph 接入后变成三份重复状态：

| 存储 | 职责 | 生命周期 |
|---|---|---|
| PostgreSQL 对话表（`conversation_sessions` / `conversation_messages`） | **权威对话记录**，用户可见、可回溯 | 长期 |
| LangGraph checkpointer | **执行态**（图走到哪、待恢复的中断） | 单次 run，终态即清 |
| 记忆层（偏好 / 洞察 / 股票记忆） | **可复用的结论性上下文**，不是原始对话 | 中长期，带时效 |

一句话：**对话表存事实，checkpoint 存过程，记忆层存观点。**

---

## 二、现状诊断

### 2.1 四层的真实实现

| 层 | 实现位置 | 关键参数 |
|---|---|---|
| 短期会话 | `record_service.get_recent_conversation_context_messages`（`record_service.py:148`） | 当前会话最近 **10** 条；前端另带最近 12 条作兜底 |
| 上下文组装 | `chat_service._build_merged_history`（`chat_service.py:173`） | 偏好 → 洞察 → 历史分析摘要 → 会话消息 → 前端 history 回退 |
| 长期记忆 | `session_insight_service.rebuild_user_insights`（`session_insight_service.py:101`） | 规则提取最近 **80** 条消息 + 历史分析；`user_id` 唯一一行（`session_insight.py:34`） |
| 模型侧压缩 | `compact_history`（`context.py:8`） | system 置顶不裁，非 system 滑动窗口 |

`compact_history` 原有 **6 个调用点、4 套参数**，靠人工记忆维护（已收敛为 3 个命名档位，见第十六节）：

- `coordinator.py:180`、`coordinator.py:406`、`general_chat/adapter.py:62`、`adapter.py:164` → `6 条 / 3000 字符`
- `general_chat/pipeline.py:343` → `6 条 / 4500 字符`
- `general_chat/planner.py:58` → `4 条 / 2000 字符`

### 2.2 具体缺陷

| # | 缺陷 | 证据 | 多智能体下后果 |
|---|---|---|---|
| D1 | 单份 blob 下发给所有下游 | `_build_merged_history` 返回一个 list，直接喂给 coordinator / pipeline | 5 个分析师各自复制同一份历史，token ×5，且违反"分析师零通信" |
| D2 | 无可见性概念 | 组装结果对谁都可读 | 红队能看到主分析师推理 → 红队失效（深度研究文档四节要求强制隔离） |
| D3 | 记忆作用域单一 | `SessionInsight.user_id` unique（`session_insight.py:34`） | 无法按 stock / dimension 取记忆，分析师拿到的是全站噪声 |
| D4 | 纯字符裁剪，破坏结构 | `context.py:27` `per_message_limit = max_chars // len(kept)` 等分 | 等分给 system 段与闲聊同样额度，关键约束被截断；不看 markdown 结构 |
| D5 | system 段无总量上限 | `context.py:18-26` pinned 全保留 | 偏好+洞察+历史摘要叠加可能超预算，且永远不缩 |
| D6 | 无 token 计量 | `_estimate_token_count`（`record_service.py:44`）只用于落库统计 | 深度研究 `token_budget=160k` 无据可依，无法事前分配 |
| D7 | 每轮全量重扫 80 条 | `rebuild_user_insights` 每轮调用（`chat_service.py:268`） | 深通道一轮产出多份 artifact，写放大严重 |
| D8 | 规则提取覆盖面窄 | 正则 `[036]\d{5}`（`session_insight_service.py:22`） | 多市场（港股/美股）标的识别不到；无权重、无衰减、无置信度 |
| D9 | 组装在流式生成器内同步执行 | `_build_merged_history` 在 `iter_chat_stream_events` 中 | 与 LangGraph 图节点耦合，无法在节点级按需取上下文 |

> 注意：`memory_service.py` 是**仪表盘快照缓存**（`data/memory/dashboard_state.json`），与对话无关，本设计不涉及。这点现状文档已有明确注释（`memory_service.py:2-6`）。

---

## 三、目标模型：Context Block 契约

### 3.1 块定义

```python
class ContextScope(str, Enum):
    USER = "user"          # 跨会话长期：偏好、画像
    STOCK = "stock"        # 按标的：该票的历史结论、用户态度
    SESSION = "session"    # 按会话：本轮对话历史
    RUN = "run"            # 按任务：本次深通道的 brief / 中间结论

class ContextBlock(BaseModel):
    id: str
    scope: ContextScope
    kind: str                      # preference / insight / stock_memory / dialogue / evidence / brief
    audience: list[str]            # 可见角色白名单，["*"] 表示全部
    priority: int                  # 0=最高（预算不足时最后被裁）
    token_budget: int              # 本块上限
    max_age_seconds: int | None = None   # 时效；None 表示不过期
    content: str = ""
    hard_constraint: bool = False  # 投资禁令类硬约束，永不裁剪
```

### 3.2 组装契约

```python
class ContextRequest(BaseModel):
    audience: str                  # "supervisor" / "analyst:fundamental" / "reviewer" / "synthesizer"
    user_id: str
    session_id: int | None = None
    stock_code: str | None = None
    run_id: str | None = None
    total_budget: int              # 该角色本次可用 token
    required_kinds: list[str] = [] # 强制要求的块，缺失要记 gap
```

`ContextAssembler.assemble(request) -> list[ContextBlock]` 的规则：

1. 按 `audience` 过滤（不在白名单的块直接丢弃）——**这是 D1/D2 的唯一修复点，不在节点里写 if**。
2. 过滤过期块（`max_age_seconds`）。
3. 按 `priority` 升序填充直到 `total_budget` 用尽；`hard_constraint=True` 的块无论预算如何都保留（若与预算冲突，先缩其他块，最后才缩它并在事件里告警）。
4. 单块超预算时用 `truncate_at_natural_boundary`（`agents/text_truncation.py`）在自然边界裁剪，替代现有等分截断。
5. 产出 `ContextReport`（各块实际用量、被裁/被丢原因），随 trace 事件下发，便于排查"模型为什么不知道某个信息"。

### 3.3 与现有代码的关系

- `_build_merged_history` 保留为**兼容壳**：内部改为调用 `ContextAssembler`，`audience="legacy"`，保证迁移期行为等价。
- `compact_history` 保留并已改造：6 个既有调用点改用 `planner` / `standard` / `wide` 命名档位（见第十六节），后续图化时继续复用同一档位；`ContextAssembler` 落地后再在其内部按块预算调用。
- `PlanDecision.topic_type` 等既有字段不动。

---

## 四、多智能体可见性矩阵

这是本设计的核心，直接决定红队与独立性是否成立。

| 块 kind | supervisor | analyst:* | valuation | reviewer（红队） | synthesizer |
|---|:--:|:--:|:--:|:--:|:--:|
| `preference`（用户偏好，硬约束） | ✅ | ✅ | ✅ | ✅ | ✅ |
| `insight`（长期洞察，含风险偏好） | ✅ | ⚠️ 仅主题/风格摘要 | ✅ | ❌ | ✅ |
| `stock_memory`（该票历史结论） | ✅ | ⚠️ 仅本维度切片 | ✅ | ✅ 只读摘要 | ✅ |
| `brief`（ResearchBrief） | ✅ | ✅ | ✅ | ✅ | ✅ |
| `dialogue`（本轮会话消息） | ✅ | ❌ | ❌ | ❌ | ⚠️ 仅用户原始命题 |
| `evidence`（黑板快照） | ⚠️ 计数 | ❌ | ✅ | ✅ | ✅ |
| `analyst_result`（其他分析师结论） | ✅ | ❌ | ✅ | ⚠️ 仅结论不含推理 | ✅ |
| `reviewer_challenges` | ✅ | ❌ | ❌ | ❌ | ✅ 强制 |
| `arbitration`（仲裁结果） | ✅ | ❌ | ❌ | ❌ | ✅ |

三条硬规则（必须在组装器里强制，不能只靠 prompt）：

1. **analyst 之间互相不可见**：`audience="analyst:x"` 永远匹配不到 `analyst_result`。
2. **reviewer 看不到主分析师推理**：只能拿 `evidence` + `stock_memory` 摘要；`analyst_result` 仅结论、不含 `scores` 推导过程。
3. **`preference` 对所有角色可见**：投资禁令（排除行业、最大仓位、风险承受度）属于硬约束，红队也必须知道才能判定越界。

> 这条矩阵与深度研究文档第四节"红队与决策互不可见"一致，此处把它落到**实现层**（组装器白名单），而不是停留在编排层约定。

---

## 五、预算与压缩策略

### 5.1 预算分配

不再用"每调用点一套 magic number"，改为按角色声明默认预算（写死在代码，不做配置开关）：

| 角色 | 总预算（token） | 说明 |
|---|---|---|
| `supervisor` | 3000 | 只需路由所需 |
| `planner` | 2000 | 与现状 `4 条/2000` 对齐 |
| `analyst:*` | 8000 | 单维度数据 + 本维度记忆 |
| `valuation` | 12000 | 需全量 evidence 摘要 |
| `reviewer` | 8000 | 独立上下文，可多给 |
| `synthesizer` | 20000 | 全量 evidence + 红队 + 仲裁 |
| `legacy`（快通道） | 3000 | 与现状 `6 条/3000` 对齐，保证不回归 |

深通道整体 `token_budget=160k`（见深度研究文档 8.2）作为**上限**，各角色预算之和不得超过它；超限时按 `priority` 逐级降级并记 `deep.budget.exceeded` 事件。

### 5.2 压缩策略变化

| 现状 | 改为 |
|---|---|
| 按消息条数窗口 | 按块 `token_budget` 填充 |
| 字符等分截断（`max_chars // len(kept)`） | `truncate_at_natural_boundary` 自然边界 |
| system 段永不裁 | 硬约束块（`hard_constraint`）永不裁；普通 system 块按优先级可缩 |
| 无 token 计量 | 用 `_estimate_token_count`（CJK 友好）统一计量，日志与 trace 都报 |

---

## 六、记忆作用域升级

### 6.1 三级作用域

把现在"每用户一行"拆成三级，均为**同表不同 scope 字段**（新增 `scope` + `scope_key`，`user_id` 不再唯一）：

| scope | scope_key | 内容 | 更新频率 |
|---|---|---|---|
| `user` | 空 | 风险偏好线索、关注主题、待跟踪问题（现 `SessionInsight` 语义） | 每轮增量 |
| `stock` | 6 位代码 | 该票历史结论摘要、用户态度（关注/回避）、最近分析时间 | 该票有新分析时 |
| `run` | thread_id | 本次深通道 brief 与阶段结论（可随 checkpoint 一起清） | run 内 |

`run` 作用域**优先落 checkpoint**，仅在需要跨请求展示时写库；避免把执行态写进长期记忆。

### 6.2 提取方式

保留规则提取（快、可测、零成本），但做两处升级：

1. **标的识别扩展**：现有正则 `(?<!\d)(?:[036]\d{5})(?!\d)` 只覆盖 A 股；补 `[0-9]{5}`（港股）/ `[A-Z]{1,5}`（美股）需配合 `market_code.py` 的市场判定，避免误匹配。**仅在 multi-market 计划落地时启用**，本期不提前做。
2. **增量更新**：不再每轮扫 80 条全量重算，改为读「上次处理到的 message_id」水位，只处理新增消息后与旧洞察合并（主题/标的按计数衰减，避免永久累积）。水位存 `SessionInsight` 新字段 `last_message_id`。

LLM 摘要作为**可选增强**，仅在 `stock` 作用域且该票分析记录 ≥ 3 条时触发一次，避免每轮烧 token。默认关闭，不引入配置开关，按条件自动判定。

### 6.3 时效

- `preference`：永不过期（用户显式设定）。
- `insight`：`max_age_seconds=7 天`，超期降优先级而非直接丢弃。
- `stock_memory`：`max_age_seconds=1 天`（行情类结论时效短）；超期仅保留"用户态度"部分。
- `dialogue`：按会话内窗口，不做跨会话拼接（现状已如此，`get_chat_context_messages` 在 `session_id` 存在时不取 chat 历史）。

---

## 七、写入路径与性能

现状 `_persist_turn` 在 `finally` 里同步调用 `rebuild_user_insights`（`chat_service.py:268`），阻塞流结束。

改为：

1. 落 `conversation_messages`（保持同步，保证不丢消息）。
2. 洞察重建改为**投递到后台线程**（复用 `dashboard_warmup` 的 `asyncio.to_thread` 模式），失败只记日志不回传。
3. 增量水位保证重建成本与新增消息数成正比，而非固定扫描 80 条。

深通道一轮会产出多份 artifact，这些**不进 `conversation_messages`**（用户对话只有一轮提问 + 一份最终回答），中间结论只进 `analysis_artifacts` 与 checkpoint。这样对话表不会被多智能体过程数据污染。

---

## 八、与 LangGraph / 深度研究的接口

### 8.1 与 LangGraph

- **checkpointer** 存执行态（图位置、interrupt 待恢复、`events` 游标），终态清理。
- **Store**（`langgraph.store.postgres.PostgresStore`）承载长期记忆（`user` / `stock` 作用域），跨 thread 可读。这样 LangGraph 原生能力直接复用，不自建第二套记忆存取。
- **ContextAssembler 在节点内调用**，输入 `ContextRequest`，输出块列表；不把全量 state 塞进每步 checkpoint（避免 checkpoint 膨胀）。

`preference` / `insight` / `stock_memory` 的物理表仍是现有 PostgreSQL 表（可读性、可查、可后台修）；`PostgresStore` 作为缓存层镜像，避免每节点重复查库。**表是权威，Store 是缓存**，保持这条不变式。

### 8.2 与深度研究多智能体

| 深通道角色 | 取哪些块 | 来源 |
|---|---|---|
| `Orchestrator` | `preference`、`insight(主题/风格)`、`dialogue(最近 1 轮)` | Assembler，`audience="supervisor"` |
| 5 个分析师 | `brief`、`preference`、`stock_memory(本维度切片)` | Assembler，`audience="analyst:<dim>"` |
| `valuation` / `reviewer` | `brief`、`evidence` 快照、`preference` | Assembler，**不含 dialogue、不含其他 analyst 推理** |
| `synthesizer` | `evidence`、`analyst_result`、`reviewer_challenges`、`arbitration`、`preference` | Assembler，`audience="synthesizer"` |

深通道"黑板只写不互传上下文"的落地就是：分析师**不读** `evidence` 块（只写），后续角色**只读**快照。

---

## 九、数据模型变更

### 9.1 `session_insights`（`backend/app/models/session_insight.py`）

- 移除 `user_id` 的 `unique=True`，改为联合唯一 `(user_id, scope, scope_key)`。
- 新增：`scope`（`String(16)`，默认 `user`）、`scope_key`（`String(32)`，默认 `""`）、`last_message_id`（`Integer`，可空，增量水位）。
- 现有索引 `ix_session_insights_user_updated` 保留，新增 `ix_session_insights_scope`。

### 9.2 不改的表

`conversation_sessions` / `conversation_messages` / `analysis_runs` / `analysis_events` / `analysis_artifacts` 结构不变（`analysis_runs.thread_id` 由 LangGraph 文档负责新增）。`memory_service` 完全不动。

### 9.3 迁移

无 Alembic，`init_db()` 用 `create_all` 只建表不改表。因此需要在 `main.py` 的 `lifespan` 里加一次**幂等迁移**：检测列是否存在，缺则 `ALTER TABLE`。这是本项目首次出现结构变更，必须显式处理，不能靠重建表。

---

## 十、分阶段实施

| 阶段 | 内容 | 验收 |
|---|---|---|
| **M0** | `ContextBlock` / `ContextRequest` / `ContextAssembler` + 可见性矩阵 + 预算表；`_build_merged_history` 改为内部调用（`audience=legacy`） | 快通道事件序列与输出与现状一致；token 用量可观测 |
| **M1** | 替换 `compact_history` 调用点；删掉等分截断逻辑 | **已完成**（见第十六节）：6 个调用点收敛为命名档位 |
| **M2** | `session_insights` 三级作用域 + 增量水位 + 幂等迁移 | 老数据自动归入 `scope=user`；重建耗时随新增消息线性 |
| **M3** | 洞察重建异步化 | 流结束不被写库阻塞；失败不影响回答 |
| **M4** | 接入 `PostgresStore` 作缓存层 | 表仍为权威；Store 未命中回查表 |

M0/M1 依赖 LangGraph 文档的 Phase 0（事件适配器），因为 `ContextReport` 要走 trace 事件。M2/M3 可并行。M4 依赖 LangGraph Phase 0 的 checkpointer 基础设施。

---

## 十一、明确不做

| 不做 | 原因 |
|---|---|
| 引入向量库 / RAG 检索记忆 | 当前记忆量级（每用户数百条）用结构化字段足够，向量化是过早优化 |
| 每轮调用 LLM 做记忆摘要 | 成本与延迟不可接受；规则提取已满足"记得用户关注什么" |
| 把 checkpoint 当成对话历史来源 | 二者语义不同，混用会导致恢复后历史重复或丢失 |
| 记忆层做权限/多租户隔离 | 现有 JWT + `user_id` 已足够，不提前抽象 |
| 为预算数值加配置开关 | 预算是产品判断，写死 + 回归测试 |
| 改写 `memory_service` | 它是仪表盘缓存，与本设计无关 |

---

## 十二、风险

| 风险 | 应对 |
|---|---|
| 可见性矩阵写错导致红队拿不到必要上下文 | 矩阵 + 验收用例（见下）双覆盖；trace 里输出每角色实际拿到的块 id |
| 预算过紧导致回答变差 | `legacy` 组按现状参数起步，先保证不回归，再逐步收紧 |
| 三级作用域迁移影响现有洞察 | 幂等迁移 + 老数据默认 `scope=user`，读取逻辑先兼容两种 |
| `PostgresStore` 与现有表不一致 | 明确"表权威、Store 缓存"；缓存失效即回查，不做双写事务 |
| 组装器增加一次查库开销 | 同一请求内按 `(user, session, stock)` 缓存组装结果，多个 analyst 复用同一次查询 |

---

## 十三、验收用例

| # | 场景 | 期望 |
|---|---|---|
| 1 | 快通道普通提问 | 上下文块与现状等价，回答无回归 |
| 2 | 深通道 fundamental 分析师 | 拿到 `brief` + `preference` + 本维度 `stock_memory`，**拿不到** `dialogue` 与其他分析师结果 |
| 3 | 深通道 reviewer | 拿到 `evidence` + 结论摘要，**拿不到** 分析师推理过程与 `scores` 推导 |
| 4 | 用户在偏好里排除"白酒" | 5 个分析师 + 红队 + 综合均能读到该硬约束；红队据此判定越界 |
| 5 | 同一用户第二次问同一只票 | 命中 `stock_memory`，不重复注入全量历史 |
| 6 | 洞察超过 7 天 | 降优先级而非直接消失；trace 标明 stale |
| 7 | 预算不足以装下全部块 | 按 priority 裁剪，硬约束块保留，trace 报被丢块与原因 |
| 8 | 老库升级 | 幂等迁移成功，老洞察自动 `scope=user`，读取正常 |
| 9 | 深通道单轮产出 6 份 artifact | `conversation_messages` 只增 2 条（问 + 答） |

---

## 十四、与两份既有文档的衔接

- **`docs/langgraph-orchestration-design.md`**：本节补第 5.3（状态与记忆的边界）、第 8 节（Store 引入）、Phase 0 增 M0 依赖。
- **`docs/deep-research-multi-agent-design.md`**：第三节"黑板模式"从"约定"升级为"组装器白名单强制"；第四节补「上下文可见性（实现层强制）」；8.2 预算表补角色级上下文预算；第十节新增 `memory/blocks.py`、`memory/assembler.py`、`memory/budget.py`。
- **代码落点**：`agents/langchain_runtime/memory/`（`blocks.py` / `assembler.py` / `budget.py`）。不放 `context/`，因为 `agents/langchain_runtime/context.py` 已存在，同名包会导入冲突；`compact_history` 继续留在 `context.py` 作为组装器内部工具被调用。
- 三份文档的共同不变式：**对话表是事实、checkpoint 是过程、记忆层是观点**。

---

## 十五、三个核心问题的可行性论证

结论：三个都能支持，且都不需要新架构，只需在现有 `AgentState` / `MemoryContext` / `SessionInsight` 上补三处机制。下面逐条给出机制、代码形态与可执行的验证方式。

### 15.1 P1：一份 blob 被复制进每个子 Agent

**根因**：上下文是"共享的产物"，而不是"按观众投影的视图"。

**机制：一次加载、多次投影（load once, project many）。**

```python
# agents/langchain_runtime/memory/assembler.py
class ContextCorpus(BaseModel):
    """一次请求的全部候选上下文块，与观众无关。"""
    blocks: list[ContextBlock]

class ContextBundle(BaseModel):
    """某个角色专属的上下文视图，已过滤、已裁剪。"""
    messages: list[dict]        # 可直接喂 LLM 的 chat messages
    report: ContextReport       # 各块用量、被丢/被裁原因

class ContextAssembler:
    def __init__(self, loader: ContextLoader) -> None: ...

    def load(self, *, user_id: str, session_id: int | None, stock_code: str | None) -> ContextCorpus:
        """一次查库，产出全部候选块。"""

    def project(self, corpus: ContextCorpus, request: ContextRequest) -> ContextBundle:
        """按 audience 过滤 + 按预算裁剪，纯内存，无 IO。"""

    def assemble(self, request: ContextRequest) -> ContextBundle:
        """便捷方法：load + project（单 Agent 链路用）。"""
```

**关键在 `corpus` 是共享的、`bundle` 是个体的**：深通道 5 个分析师并行时，图节点里 `load()` 只调用 1 次，5 个 `Send` 各自 `project(corpus, audience=f"analyst:{dim}")`。IO 成本 O(1)，上下文内容 O(N) 各不相同——这正好消除了"N² 复制"里的重复**查询**与重复**注入**两重浪费。

**接入点（最小改动）**：`GeneralChatAdapter.build_context` 当前返回

```python
return {
    "history": compact_history(self.history, max_messages=6, max_chars=3000),
    "user_preferences": "",     # ← 硬编码空串
    "session_insights": "",     # ← 硬编码空串
    "stock_context": {},
}
```

（`general_chat/adapter.py:60-66`）改为：

```python
def build_context(self, request: UserRequest) -> dict:
    bundle = self._assembler.assemble(
        ContextRequest(audience="legacy", user_id=request.user_id,
                       session_id=request.session_id, total_budget=LEGACY_BUDGET)
    )
    return bundle.to_memory_context()
```

`MemoryContext` 的字段本来就够（`history` / `user_preferences` / `session_insights` / `stock_context`），不需要改状态模型。

**验证**：单测断言深通道并行 5 个分析师时 `loader.load` 调用计数 == 1，且 5 个 bundle 的 `messages` 两两不同；断言每个 bundle 的 token 数 ≤ 该角色预算。

### 15.2 P2：没有可见性概念，红队失效

**根因**：可见性被当成 prompt 里的"约定"，而约定对 LLM 不具约束力。

**机制：把可见性下沉成"数据分块 + 白名单 + 源里没有"三层，任一层单独失效也不至于泄露。**

1. **数据分块**：`AnalystResult` 落 corpus 时拆成两个块——

   | 块 kind | 内容 | audience |
   |---|---|---|
   | `analyst_conclusion` | `verdict` / `confidence` / `evidence_ids` | `["supervisor", "valuation", "reviewer", "synthesizer"]` |
   | `analyst_reasoning` | `scores` 推导过程、推理链 | `["supervisor", "valuation", "synthesizer"]` |

   红队的 `audience` 里**根本没有** `analyst_reasoning`。
2. **白名单硬过滤**：`project()` 第一步就按 `audience` 丢弃，不进入任何后续环节。
3. **源里没有**：即使有人绕过白名单直接读 corpus，`reviewer` 那条路径上也不存在 reasoning 块——因为它是**两条不同的查询投影**，不是同一段文本加不同提示词。

一句话：红队拿不到推理，不是因为它"被要求别看"，而是因为**没有代码路径把它交给红队**。

**同一条机制顺手解决 `dialogue` 泄露**：当前会话原文（`dialogue` 块）的 audience 不含任何 `analyst:*` 与 `reviewer`，只有 supervisor 与 synthesizer（且 synthesizer 只拿用户原始命题）。这就是"分析师之间零通信"的实现形态。

**验证**：三条断言式单测，不依赖人工审阅——

```python
assert "scores" not in reviewer_bundle.raw_text
assert all(b.kind != "dialogue" for b in fundamental_bundle.blocks)
assert preference_block in every_bundle.blocks   # 硬约束对所有人可见
```

### 15.3 P3：记忆作用域只有"用户"一级

**根因**：`session_insights` 表结构把 `user_id` 设成 unique（`session_insight.py:34`），一行承载全部记忆。

**机制：复合唯一键 + 作用域键复用已有实体，不新造标识体系。**

```sql
-- 1) 加列（带默认值，老行自动落入 user 作用域）
ALTER TABLE session_insights
  ADD COLUMN IF NOT EXISTS scope             VARCHAR(16) NOT NULL DEFAULT 'user',
  ADD COLUMN IF NOT EXISTS scope_key         VARCHAR(32) NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS last_message_id   INTEGER;

-- 2) 动态查出现有 user_id 唯一约束的真实名字（SQLAlchemy 生成的名称不保证固定）
--    SELECT conname FROM pg_constraint
--     WHERE conrelid = 'session_insights'::regclass AND contype = 'u';
-- 再执行：ALTER TABLE session_insights DROP CONSTRAINT <上一步查到的 conname>;

-- 3) 建复合唯一索引
CREATE UNIQUE INDEX IF NOT EXISTS ux_session_insights_scope
  ON session_insights (user_id, scope, scope_key);
```

> 第 2 步的约束名必须运行期查 `pg_constraint` 得到，**不能硬编码**——现有模型的 `unique=True` 由 SQLAlchemy 建约束，实际名称依赖 PG 默认规则，硬编码会在不同环境失效。迁移脚本写成"查不到就跳过并打日志"，避免因约束名不符中断启动。

现有 `user_id` 本就唯一，每用户仅一行，所以迁移**不可能冲突**；老数据自动变成 `scope='user', scope_key=''`。

**作用域键不需要新发明**：

| scope | scope_key 来源 | 已有产出点 |
|---|---|---|
| `user` | `''` | — |
| `stock` | `Entity.code`（6 位代码） | `GeneralChatAdapter.perceive` 已产出 `entities`（`adapter.py:89-99`） |
| `run` | `thread_id` | LangGraph 编排文档新增的 `AnalysisRun.thread_id` |

**读取**：`ContextLoader.load` 按 `(user_id, stock_code)` 一次取回 `user` + `stock` 两类行，各自成块；没有 `stock_code` 时只取 `user`。分析师拿到的是"本维度切片"，不是全站噪声——切片的依据是块的 `kind` 与 `scope_key`，不是让分析师自己去猜。

**写入**：`rebuild_user_insights` 拆成两个函数——

```python
async def rebuild_user_scope(user_id: str) -> dict:    # 现逻辑，从最近消息聚合
async def rebuild_stock_scope(user_id: str, code: str) -> dict:  # 该票的分析记录聚合
```

`stock` 作用域只在「该票有新分析记录」时触发，避免每轮全量扫描。

**验证**：

- 迁移后老用户读到的洞察与迁移前等价（对比快照）。
- 同一用户问 A 票与 B 票，`stock` 块内容不同且互不污染。
- 无 `stock_code` 时 `stock` 块为空，不报错。

### 15.4 落地顺序（按"可独立验证 + 风险递增"排）

| 步 | 做什么 | 为什么这个顺序 | 可独立验证 |
|---|---|---|---|
| 1 | `ContextAssembler` + `memory/` 包 + 可见性矩阵（P1+P2 骨架） | 纯新增，不改表；`audience=legacy` 保证现状等价 | 快通道输出与现状一致；并行投影计数正确 |
| 2 | `GeneralChatAdapter.build_context` 接上组装器 | 最小一行改动，立刻让偏好/洞察进入 core runtime 链路（当前是空串） | 回答里能体现用户排除行业等约束 |
| 3 | `analyst_conclusion` / `analyst_reasoning` 分块 | 依赖步 1 的块模型；是红队有效性的前提 | 三条断言式单测 |
| 4 | `session_insights` 加列 + 复合唯一索引 | 结构变更，但迁移无冲突风险（user_id 已唯一） | 老数据等价性快照对比 |
| 5 | `stock` 作用域读写 | 依赖步 4 | 两票互不污染 |

**第 1、2 步就可以单独交付**：不改任何表结构，只让偏好与长期洞察真正进入 core runtime 链路——这是当前 `adapter.py:63-64` 空串导致的实际功能缺失，修它不需要等深通道。后续三步按需推进。

---

## 十六、已落地的修复（第一批）

第十五节的 P1/P2/P3 与第二节 D1–D9 中的压缩类问题已按最小改动落地，范围限定在「现有线性链路不再受损」，尚未引入 `ContextAssembler`。

| 原问题 | 修复方式 | 落点 |
|---|---|---|
| D1 上下文压缩参数散落 | 收敛为 `planner` / `standard` / `wide` 三个命名档位，调用点只引用档位名 | `agents/langchain_runtime/context.py` + 6 处调用点 |
| D4 字符等分截断 | 删除 `max_chars // len(kept)` 等分；system 段拿 `pinned_share` 独立预算按序装入，只用 `truncate_at_natural_boundary` | 同上 |
| D5 system 段无总量上限 | `pinned_share=0.6` 给 system 段硬上限；对话段拿剩余额度并从**最新**消息往前装 | 同上 |
| D6 token 不参与预算 | `estimate_tokens()` 成为唯一口径；`compact_history` 增加 `max_tokens` 校验，超限从最旧对话丢，system 不动 | `agents/text_truncation.py`、`record_service._estimate_token_count` 改为委托 |
| D7 每轮全量重扫 80 条 | 用 `source_ids` 里已有的 `conversation_message:{id}` / `analysis_history:{id}` 推导增量水位，只查 `id > 水位` 的记录 | `backend/app/services/session_insight_service.py` |
| D8 标的识别只覆盖 A 股 | 增加 `hk00700` / `usAAPL` 这类 storage_code 前缀识别（与 `market_code.py` 一致）；**不猜裸字母 ticker**，避免与 ROE/PE/AI 冲突 | 同上 |

### 行为变化（调用方需知）

- `compact_history` 签名改为 keyword-only，新增 `profile`；旧的 `max_messages=` / `max_chars=` 仍可覆盖档位，不影响既有调用。
- 未知档位直接抛 `KeyError`（快速暴露），不做静默回退。
- `rebuild_user_insights` 不再每次重算全量：以「新发现优先 + 旧值兜底」合并，旧关注标的/主题/问题不会因增量而丢失；无新增记录时直接返回并带 `skipped=True`。
- 风险偏好线索在本轮无信号时沿用旧判断，不再被一次「无信号」清空。

### 未做（有意保留）

- **真正的计数衰减**：表里只存去重后的字符串列表、未存出现次数，无法按频次衰减；当前用「新发现优先 + 限长」抑制无限增长。要做衰减需额外存计数，属独立改动。
- D2/D3（可见性、三级作用域）依赖 `ContextAssembler`，仍按第十五节顺序推进。

### 验证

- 临时脚本覆盖 24 项断言（等分回归、最新优先、token 上限、口径一致、水位、多市场识别、合并语义）全部通过。
- `cd backend; python -m pytest -q`：**129 passed / 7 failed**。7 个失败全部是本机缺 `pytest-asyncio` 导致的 `async def functions are not natively supported`，与本次改动无关（失败集合与改造前一致）。

> 注：AGENTS.md 记录的基线 119 passed 已过时（仓库在此期间新增了 market_code 等测试），实际基线按本次改造前的 129 passed / 7 failed 计。
