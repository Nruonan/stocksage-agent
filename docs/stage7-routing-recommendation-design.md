# 阶段 7 设计：意图路由、惰性调度、推荐与手册

> 本文是对 `重构优化项.md` 阶段 7 的重新设计，替代原一行式排序（`#24 → #54 → #25 → #26 → #27~#31`）。
> 设计依据为 2026-12 对代码的逐项核对，凡"现状"均标注文件与行号。
> 原编号保留（#24/#25/#26/#27~#31/#41/#42/#54），新增 #15r 并入本阶段。

---

## 一、为什么重排

原排序存在四处结构性问题，不是执行顺序微调能解决的：

| 问题 | 具体表现 | 后果 |
|---|---|---|
| #54 前置依赖缺失 | #54 要求"每步工具返回后评估是否继续"，但 `entity_resolution.py:34` 只解析当前句，标的在第二步仍未定时，每步评估都要先处理"标的未定" | 惰性调度写成"标的未定就追问"，多轮对话反复追问代码 |
| #54 字面定义会退化 | 原文"主智能体逐工具判断"若照字面实现，会把 `executor.py:61-69` 的 must 组并行打回串行 | 常规问题（问股价）延迟从 1 次并行变为 2~3 次串行 |
| #30 排位靠后 | 免责注入是合规红线，当前只有 `prompts.py:83` 一行 prompt 约束，无代码保障 | 推荐引擎上线前若模型不遵守 prompt，输出即违规 |
| #15r 未纳入 | #28 的建议区间/止损必须复用 `deep_research/valuation.py` 与 `scoring.py`，而 #15r 正是把这两者接进 advisor | 阶段 7 内出现两套评分/估值实现 |

重排后的原则：**先合规与地基（改动小、无歧义），再省调用（可量化收益），最后做推荐（合规敏感、依赖前两步），手册收尾（纯质量项）**。

---

## 二、分批与顺序

```
7A 合规与对话地基   #30 免责注入 → #25 实体继承 → #26 失败话术
7B 省调用           #24 意图路由前置 → #54 惰性调度
7C 推荐与买入建议   #15r advisor 接评分卡 → #27 推荐引擎 → #28 买入建议 → #31 回测 → #29 卡片
7D 方法论手册       #41 手册落地 → #42 按需加载
```

分批理由：

- **7A 先行**：#30 是 10 行代码的合规兜底；#25 是 7B 的前置（无稳定标的则惰性评估无意义）；#26 与 #25 同处 `executor`/`entity_resolution` 层，一起改一起测。
- **7B 是收益主体**：#24 省掉一次 planner LLM 调用（`pipeline.py:52`，max_tokens=700，闲聊类问题纯浪费），#54 省掉 if_ok 工具。二者合计覆盖阶段 7 的主要性能目标。
- **7C 依赖 7B**：推荐路由是 #24 的一个分支（`route.kind == "recommend"`），推荐卡片是 #29 的事件出口；先做路由才有稳定的推荐入口。
- **7D 独立**：#41/#42 只影响回答质量，不阻塞前三个分批，放最后避免与推荐同期改动 `prompts.py` 造成冲突。

---

## 三、7A 合规与对话地基

### #30 免责声明强制注入

**现状**：`prompts.py:83` 与 `coordinator.py` 的 `GENERAL_CHAT_PROMPT` 各有一句"仅供参考，不构成投资建议"，纯 prompt 约束，模型不遵守即失效。

**设计**：

- 新增 `agents/langchain_runtime/disclaimer.py`：`DISCLAIMER_TEXT` 常量 + `ensure_disclaimer(text) -> str`，幂等尾部追加。
- 注入点在**流出口**，不在 prompt：
  - `general_chat/pipeline.py`：`_stream_final_answer` 之后、来源/缺口段之后，追加一次 delta。
  - `coordinator.py`：`_stream_aggregated_response` 结束后追加，**两个分支都要覆盖**——单结果直推（`coordinator.py:324-327`）与多结果合并，漏掉前者会导致单 Agent 场景不注入。
- 深通道不需要改：`deep_research/orchestrator.py:310` 已在编排层追加免责，`synthesizer.py:129` 的风险门文案也自带声明，均为代码级而非 prompt 约束。
- 幂等规则：正文已含"不构成投资建议"则不再追加；流式场景在末尾整段判断一次，**不做逐 chunk 判断**（避免半句截断导致漏判或重复）。
- 覆盖范围：所有快通道回答，不做"仅投资判断才注入"的条件分支——条件分支会漏，合规项不接受漏。

**验收**：`backend/tests/test_disclaimer.py` 两例——含免责正文不重复；不含则恰好追加一次。

### #25 实体继承

**现状**：`entity_resolution.py:34` 只取当前句的 `codes`/`mentions`；`chat_ws.py:157` 的 `stock_code` 由前端每轮透传，会话层不记忆。因此"它怎么样""这只还能拿吗"必然丢标的。

**设计**：

- **会话级标的来源**（按优先级）：
  1. 本轮 payload 的 `stock_code`（前端显式带标的）；
  2. 会话记录里的 `stock_code`（`get_or_create_conversation_session` 已有该字段，本轮未带时回落到它）；
  3. 当前句解析出的 code/mention。
- **指代识别**：`_ANAPHORA_TERMS = ("它", "这只", "这个股票", "该股", "那基金", "这个板块", "上面那只", "刚才那只")`。
- **继承条件**（三者同时满足才继承）：
  - 当前句无 6 位代码；
  - 当前句无可用股票名（`detect_known_stock_mentions` 为空）；
  - 命中指代词。
- **反向约束**：当前句出现任何具体标的（代码或已知名），一律不继承，避免"那比亚迪呢"被错接到上一只。
- **传递链路**：`iter_general_chat_stream_events(stock_code, stock_name)` → `general_chat_stream(session_entity=...)` → `resolve_stock_candidates(session_entity=...)`。
- 继承成功时 entity 的 `source="session_inherit"`，`confidence=0.75`，trace 的 `entity_resolution` 事件标注"继承会话标的"，前端可见。

**验收**：`test_entity_inheritance.py` 三例——"它现在多少钱"继承上一轮 600519；"那比亚迪呢"不继承；无会话标的时既不继承也不追问代码。

### #26 失败兜底话术

**现状**：`executor.py:157` 只拼 `"{tool} 查询失败: {exc}"`；`evidence.py:62` 把它当 gap、置信度 0.35，最终回答里表现为"无法获取数据"。

**设计**：

- `executor.py` 增加 `TOOL_FALLBACK_HINTS: dict[str, str]`，按工具给出替代路径：
  - `structured_market_data` → "行情接口受限，已尝试备用源；如需精确数值请稍后重试或提供 6 位代码"；
  - `mx_search` → "资讯接口受限，改用公开网页检索补充"；
  - `tavily_search` → "联网检索未返回，仅基于 A 股数据源回答"。
- `ToolExecutionResult` 增 `hint` 字段，`_execute_step` 失败时填充；`evidence.build_evidence` 把 `hint` 并入 `gaps`，使缺口文案进入 Evidence Context 与前端缺口块。
- `prompts.py` 的 `FINAL_ANSWER_PROMPT` 增补一条：缺口必须区分**接口失败**与**数据本身缺失**，并给出用户可执行的下一步，禁止写"无法获取具体数据"。
- 区分依据：`status != "ok"` 且 `error` 非空 → 接口失败；`status == "ok"` 但内容为空/无匹配字段 → 数据缺失。

**验收**：`test_tool_failure_hint.py` 断言失败结果 `output` 与 `gaps` 均含 hint；回答侧加回归用例，禁止出现"无法获取具体数据"。

---

## 四、7B 意图路由与惰性调度

### #24 意图路由前置

**现状**：`pipeline.py:50-52` 每轮无条件调 planner LLM；"你好""什么是市盈率"也走完整链路（planner → 工具计划 → 证据 → 合成）。

**设计**：新增 `agents/langchain_runtime/general_chat/router.py`，**纯确定性、不调 LLM**，放在 planner 之前。

```
RouteKind = "chat" | "concept" | "fact" | "analysis" | "recommend"
```

判定顺序（先命中先返回）：

| 顺序 | 条件 | kind | 后续 |
|---|---|---|---|
| 1 | 含"推荐/选股/买什么/有什么好票/值得关注" | recommend | 进入 7C 推荐引擎 |
| 2 | 含 6 位代码，或行情/财务字段词 | fact | 进入 planner + 工具链 |
| 3 | 含"是什么/什么意思/怎么理解/解释一下" 且无标的 | concept | **跳过 planner 与工具**，直答 |
| 4 | 含投资判断词（"能买/值得/风险/怎么看"）且有标的 | analysis | 进入 planner + 工具链 |
| 5 | 短句问候、无金融词、无标的 | chat | **跳过 planner 与工具**，直答 |
| 6 | 其余 | analysis | 回落 planner（保守） |

- **短路收益**：`chat`/`concept` 跳过 planner（约 0.6~1.2s + 700 tokens）与全部工具调用，仅保留 `current_time`（概念题不需要，闲聊也不需要，故一并跳过）。
- **安全阀**：`confidence < 0.6` 一律回落 planner。宁可多花一次 LLM，不可误杀"这只票还能拿吗"这类需要数据的问句。
- **可观测**：新增 trace 事件 `route`（`stage="route"`），payload 含 `kind`/`confidence`/`reason`，前端显示"路由：闲聊直答"。
- **不做的事**：不在 router 里判断 `deep`（深通道由前端显式 `mode=deep` 触发，不参与自动路由）。

**验收**：`backend/tests/test_chat_router.py` 20 条用例，必含边界——"你好"→chat、"什么是市盈率"→concept、"600519 现在多少钱"→fact、"推荐几只半导体"→recommend、"它还能拿吗"→analysis（有会话标的时）、"市盈率高好还是低好"→concept（不含标的但含金融词，不得判成 fact）。

### #54 按需工具调度（must 并行 + if_ok 惰性）

**现状**：`tool_plan.py:167` 在执行前定满清单；`executor.py:54-88` 固定四段批执行——`current_time`/`stock_resolver` → 并行组（`structured_market_data`/`mx_search`/`tavily_search`）→ `sentiment_ai` → `advisor`/`buffett`。已立项的 if_ok 必跑。

**设计**（明确保留并行，不做全串行）：

1. **计划分组**：`ToolPlanResult` 增 `lazy_steps: list[ToolStep]`。原 `must` 步骤进 `steps`，原 `if_ok` 步骤进 `lazy_steps`（`optional` 仍只记 `skipped_slots`）。分组在 `_select_slots` 后按 `slot.priority` 一次完成，不改槽位映射逻辑。
2. **执行分两段**：
   - 第一段 `_run_must_batch`：**完全沿用**现有并行结构（`current_time`/`stock_resolver` 前置，其余并行，`max_workers` 保持 3）。
   - 第二段 `_run_lazy_steps`：must 全部返回后，调用确定性充分性判定，只执行"未满足"的 lazy 步骤。
3. **充分性判定**（`sufficiency.py`，确定性，不调 LLM）——两级判定：

   | 判定 | 条件 | 作用 |
   |---|---|---|
   | `satisfied_slots` | 见下表 | 返回已被前序证据满足的槽位 |
   | `evidence_is_sufficient` | `quote` 与 `financial` 同时满足 | 视为"足以回答"，跳过资讯/联网类 lazy 步骤 |

   槽位满足条件：

   | 槽位 | 满足条件 |
   |---|---|
   | quote | 结构化结果含价格与涨跌幅 |
   | financial | 含报告期与净利润/营收任一 |
   | sentiment | 返回 ≥3 条且含发布时间 |
   | web | 返回 ≥3 条网页来源 |

   > 实施时的关键修正：槽位与工具是**一对一**映射（`SLOT_TOOLS`），因此"该槽位已满足"永远无法跳过同一工具自己的步骤。真正可省的是"行情+财务已到手后仍要补的资讯/联网检索"，故以 `evidence_is_sufficient` 作为实际收敛依据。

   判定复用 `evidence.py` 的 `_looks_like_gap` 与现有字段正则，不引入新解析器。
4. **预算**：lazy 最多执行 2 步（沿用 `MAX_IF_OK_SLOTS`），超出的记 `skipped_slots`。
5. **事件**：lazy 步骤照发 `tool_call_started/completed`；判定为已满足而跳过时发 `tool_call_skipped`（payload 含 `tool`/`slot`/`reason`）。WS 侧 `_to_ws_event` 已有 `chat.{type}` 兜底，**无需改映射表**。
6. **回退开关**：`GENERAL_CHAT_LAZY_TOOLS=0` 时走原全量批执行，一行判断，便于线上对照与快速止血。

**不做的事**：不让 LLM 决定"下一步调不调"——那会把确定性调度变回每步一次 LLM 调用，与 #24 的省调用目标相反。

**验收**：`test_tool_lazy_plan.py` 四例——must 已满足时 lazy 零执行；must 有缺口时 lazy 按预算执行；`GENERAL_CHAT_LAZY_TOOLS=0` 行为与改造前一致；并行段用 `sleep` 计时断言总耗时显著小于串行和（证明未退化）。

---

## 五、7C 推荐与买入建议

### #15r advisor 接评分卡与风险门（前置）

**设计**：`advisor` 的确定性块由**调用方拼进 prompt**，`run_advisor` 签名不变。

- 新增 `general_chat/scoring_context.py`：从 `structured_market_data` 的 markdown 段还原 `quote`/`metrics` dict，调 `deep_research/scoring.py` 与 `valuation.py` 生成"确定性结论块"。
- `general_chat/executor.py` 的 `_build_query` 在 advisor 分支把该块前置到 prompt，并要求"不得与其冲突"。
- 未改 `run_advisor` 签名，因此 `coordinator.py:119`（analysis 模式）、`general_chat/adapter.py:157`（core 模式）、`agent_system.py:64` 与 `general_advisor_agent.py:16`（兼容层）行为完全不变。
- 降级：解析不到结构化段时返回空串，advisor 退回纯 prompt，不阻塞回答。
- 收益：#28 的区间/止损直接复用同一套 valuation，不写第二套。

> 实现方式相对初版有调整：初版计划给 `run_advisor` 加可选入参，但该函数有 5 个调用方，加参数会扩散到 analysis 与兼容层；改为调用侧拼 prompt 后影响面收敛为 1 处。

### #27 推荐引擎

**设计**：新增 `backend/app/services/recommend_service.py`。

- **输入**：`RecommendRequest(user_id, market, filters{industry, pe_max, roe_min, market_cap_min}, limit=5, style)`
- **流程**：`screener_service` 全市场过滤（复用现有快照与财务条件）→ 打分 → 排序 → top-N。
- **打分**：复用 `deep_research/scoring.py` 的 `compute_score_card`（沿用其 6 维权重，不另设一套），仅把 screener 归一化字段映射成 `quote`/`metrics` 入参。
- **不新增数据源**：全部走 `akshare_service` 与 `screener_service`，**不另开线程池、不绕过限速队列**（akShare 限速是全进程共享，新开池只会排队并放大封禁风险）。
- **缓存**：全市场快照已有 `data/stock_cache`；推荐结果按 `(filters, as_of)` 缓存 30 分钟。
- **输出**：`Recommendation(candidates[{code, name, score, score_breakdown, reasons[], risks[], data_gaps[]}], as_of, universe_size, filters_applied)`。
- **硬约束**：`coverage_pct < 60%` 的候选不进 top-N，避免用半份数据推荐。
- **降级**：条件筛选未生效（自然语言条件无法解析或接口异常）时退回全市场快照，并在 `degraded` 字段说明原因，不静默按未生效条件出结果。

### #28 买入建议生成

同一 service 内 `build_buy_advice(code, style, preference)`：

| 字段 | 算法 | 兜底 |
|---|---|---|
| 建议区间 | 下沿 = max(近 60 日低点, MA20, BOLL 下轨) − 0.5×ATR(14)；上沿 = min(现价, 近 60 日高点, MA60) | 无 K 线则不给区间 |
| 仓位 | 风险承受度映射（保守 5% / 稳健 10% / 积极 15%），且不超过 `preference_service` 的 `max_position` | 无偏好则取 5% 并标注"默认保守" |
| 止损 | max(入场价 − 2×ATR, MA20 下沿) | 同上 |
| 周期 | 短 5~10 / 中 20~40 / 长 60~120 交易日 | 按 `horizon` 参数 |
| 风险提示 | 估值分位 >80%、近 20 日波动 >40%、预亏、商誉占比过高等条件命中即列 | 无条件命中则写"未触发硬性风险条件" |

- **硬约束**：数据不足（无 K 线或无财务）时**只给观察条件、不给区间与仓位**，禁止编造。
- 复用 `preference_service` 读取偏好，不新增偏好表。

### #31 回测 sanity check

- 脚本 `scripts/backtest_recommend.py`：取过去 20 个交易日采样点，每点跑一次推荐（用当日快照），统计 5/10/20 日胜率与相对沪深 300 的平均超额。
- 结果落 `quality_check_results`（`source="recommend_backtest"`）。
- **不阻塞上线**，但胜率 <50% 时推荐卡片固定标注"策略处于观察期"。
- 文档须写明局限：采样点少、未计手续费与滑点、存在幸存者偏差。禁止把结果表述为"策略有效"。

### #29 推荐卡片结构化输出

- 事件：pipeline 在 `route.kind == "recommend"` 时发 `{"type": "recommendation", "candidates": [...], "as_of": ...}`。
- WS：`_to_ws_event` 对未知类型有 `chat.{type}` 兜底，直接得到 `chat.recommendation`，**不改映射表**。
- 前端：新增 `ChatRecommendation.vue`（名称/代码/评分/理由/买入区间/风险等级），点击跳个股页；卡片底部固定免责文案，与 #30 共用同一常量（前端从事件 payload 的 `disclaimer` 字段取，不在前端硬编码第二份）。

---

## 六、7D 方法论手册

### #41 手册落地

`skills/个股分析/`（新增）下三篇，每篇 3~5KB，带 front-matter：

| 文件 | 内容 | `applies_to` |
|---|---|---|
| `01-analysis-flow.md` | Step 0-8 分析流程（数据核对 → 结构判断 → 估值 → 风险 → 结论） | `stock_analysis`, `research` |
| `02-source-grading.md` | 信源分级（A/B/C）、冲突裁决顺序、时效阈值 | 全部 |
| `03-pitfalls.md` | 常见误区拦截（唯 PE 论、单季外推、忽略现金流、把 C 级当事实） | 全部 |

现状 `skills/` 六个目录均无个股分析手册，此为纯新增，不改动既有目录（`skills/` 内第三方妙想脚本不手工编辑）。

### #42 按需加载

- 新增 `general_chat/manual.py`：`load_manual(answer_shape, dims) -> str`，按 `applies_to` 匹配，按文件 mtime 缓存（改手册无需重启）。
- 注入点：仅 `general_chat/prompts.py`，在 system 段插入 `## 分析方法论`。
- 约束：`quick_quote`（问股价）**不注入**任何手册，避免为一行行情塞 5KB 方法论。
- 篇幅：单次注入上限 6KB，超出按 `truncate_at_natural_boundary` 截断并记 trace。

> **深通道不接入**：`deep_research/` 当前与 `general_chat/` 无任何代码依赖（仅 `orchestrator.py:3` 注释说明事件结构同构）。让 `deep_research/prompts.py` 复用同一 loader 会新增耦合，且改变深通道 synthesizer 的输出风格，而深通道有 #53 的 A/B 盲评门槛。深通道手册接入单列为待评估项，不进阶段 7 交付。

**验收**：`test_manual_loader.py` 三例——`quick_quote` 注入为空；`stock_analysis` 注入 `01`；二次调用命中缓存（断言不重复读盘）。

---

## 七、出口验收

| 维度 | 门槛 | 测量方式 |
|---|---|---|
| 闲聊/概念首字延迟 | P95 ≤1.5s（当前含 planner 约 +0.6~1.2s） | 本地 20 次采样，`chat.trace` 的 `route` 与首个 `delta` 时间差 |
| 工具调用数 | 事实类 ≤2；分析类 ≤4（当前上限 6） | trace 的 `tool_plan` 事件统计 |
| 惰性未退化 | must 段耗时与改造前差异 ≤10% | `test_tool_lazy_plan.py` 计时断言 |
| 推荐接口 | P95 ≤3s；缓存命中 ≤300ms | 本地压测 20 次 |
| 合规 | 回答 100% 含免责；推荐卡片 100% 含风险提示 | `test_disclaimer.py` + 前端快照检查 |
| 测试 | 新增用例 ≥40；全量 `pytest` 无新增失败（基线 210 passed / 3 failed） | `cd backend; python -m pytest -q` |

---

## 八、风险与对策

| 风险 | 对策 |
|---|---|
| 惰性调度退化为串行，常规问题变慢 | must 段保留并行；lazy 仅处理 if_ok；`GENERAL_CHAT_LAZY_TOOLS=0` 可回退；计时断言进测试 |
| 路由误杀（该查数据的判成闲聊） | confidence 阈值 0.6 + 回落 planner；20 条回归用例含边界句 |
| 实体继承串台（把上一只接到新问题） | 当前句有任一具体标的一律不继承；继承打 `session_inherit` 标记，trace 可见 |
| 推荐被当成投资建议 | 免责代码级注入（#30 先做）+ 卡片固定风险提示 + 回测观察期标注 + 数据不足不给区间 |
| 推荐触发 akShare 限流 | 复用现有快照与全局限速队列，不新开线程池；结果按 `(filters, as_of)` 缓存 30 分钟 |
| 评分卡两套实现 | #15r 前置，推荐与 advisor 共用 `scoring.py` / `valuation.py` |
| 手册注入膨胀 prompt | 单次上限 6KB；`quick_quote` 不注入；按 mtime 缓存 |

---

## 九、与主文档的差异

`重构优化项.md` 阶段 7 原排序为 `#24 → #54 → #25 → #26 → #27~#31 → #41~#42`，本文调整为：

- `#54` 后移到 `#25` 之后（惰性调度依赖稳定标的）；
- `#30` 前移到批次首位（合规红线，且是 #27~#29 的前置）；
- 新增 `#15r`（避免评分卡/估值两套实现）；
- `#31` 前移到 `#29` 之前（先有回测结论，再决定卡片是否标注观察期）。

---

## 十、与既有三条链路的边界

系统当前有三条独立链路，阶段 7 只改其中一条：

| 链路 | 入口 | 内核 | 阶段 7 是否触及 |
|---|---|---|---|
| 快通道（通用金融聊天 v2） | `chat_ws.py` `mode=general` → `iter_general_chat_stream_events` → `coordinator.coordinator_general_chat_stream` → `general_chat/pipeline.py` | planner → tool_plan → executor → evidence → 合成 | **是**，全部改动集中在此 |
| 快通道（core 模式） | 同上，但 `GENERAL_CHAT_PIPELINE=core`（`coordinator.py:141-153`） | `GeneralChatAdapter` + `AgentRuntime` | **否**（见下方盲区） |
| analysis（协调者多智能体） | `chat_ws.py` `mode=analysis` → `coordinator.coordinator_chat_stream` | `_select_agents` → data/sentiment 并行 → advisor → 合并 | 仅 #30 追加免责、#15r 可选入参（不传则不变） |
| 深通道（多智能体深度研究） | `chat_ws.py` `mode=deep` → `iter_deep_research_stream_events` → `deep_research/orchestrator.py` | 黑板 + 编排器 + 5 分析师 + 仲裁 R1~R4 | **否**，零改动 |

**覆盖盲区（需在实施时决策）**：`GENERAL_CHAT_PIPELINE=core` 分支不经过 `general_chat/pipeline.py`，因此 #24 路由与 #54 惰性调度对它无效。若该模式仍在线上使用，会出现两条链路行为不一致。处理选项：a) 同步改造 adapter 路径；b) 在阶段 7 内标记为废弃并移除该分支。**默认取 b**，因为 core 模式仅 `coordinator.py:144` 一处使用，且无独立测试覆盖。

**明确不动的部分**：

- `coordinator._extract_stock_info`（`coordinator.py:679-690`）的实体识别仍是正则 `[603]\d{5}` + 名称白名单，analysis 模式的标的识别弱点不随 #25 改善（#25 只覆盖快通道 v2）。
- `deep_research/scoring.py`、`valuation.py`、`arbitration.py` 只被**读取**（#15r、#27 复用算分与估值），不修改。
- `tool_registry.py` 的 6 个工具契约不变；#54 只改"何时调用"，不改"调用什么"。
