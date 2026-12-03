"""Turn planner slots into a budgeted, deterministic tool plan.

槽位 → 工具的唯一映射发生在这里：
- `must` 一律立项，进 `steps`；
- `if_ok` 进 `lazy_steps`，由 must 结果返回后的充分性判定决定是否执行（#54）；
- `optional` 本轮不执行，只登记为跳过的槽位。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from agents.langchain_runtime.core.slots import SlotGap, slot_label

from .entities import StockEntity, resolve_stock_entities
from .planner import PlannerDecision


# if_ok 槽位预算：超出预算的槽位记缺口，不拉工具
MAX_IF_OK_SLOTS = 2
# 单轮工具数量上限（must + if_ok）
MAX_TOTAL_TOOLS = 6


class ToolStep(BaseModel):
    tool: str
    input: str = ""
    reason: str = ""
    depends_on: list[str] = Field(default_factory=list)
    required: bool = False


class ToolPlanResult(BaseModel):
    steps: list[ToolStep] = Field(default_factory=list)
    # #54：if_ok 步骤下沉为惰性计划，must 结果足够时不再执行
    lazy_steps: list[ToolStep] = Field(default_factory=list)
    entities: list[StockEntity] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    slot_gaps: list[SlotGap] = Field(default_factory=list)
    skipped_slots: list[str] = Field(default_factory=list)
    needs_sentiment_analysis: bool = False
    lazy_needs_sentiment_analysis: bool = False
    needs_clarification: bool = False
    clarification: str = ""


def build_tool_plan(
    decision: PlannerDecision,
    selected_tools: list[str] | None = None,
    resolved_entities: list[StockEntity] | None = None,
) -> ToolPlanResult:
    selected = set(selected_tools or [])
    entities = (
        resolved_entities
        if resolved_entities is not None
        else resolve_stock_entities(decision.stock_codes, decision.stock_mentions)
    )
    has_stock_code = any(entity.code for entity in entities)
    stock_label = _stock_label(entities)
    target_label = _target_label(decision, stock_label)

    plan = ToolPlanResult(entities=entities)
    chosen, skipped = _select_slots(decision)
    plan.skipped_slots = skipped
    sentiment_priority = decision.slot_priority("sentiment") if "sentiment" in chosen else ""
    plan.needs_sentiment_analysis = sentiment_priority == "must"
    plan.lazy_needs_sentiment_analysis = bool(sentiment_priority) and sentiment_priority != "must"

    stock_deps = ["stock_resolver"] if "entity" in chosen else []
    sections = _structured_sections(chosen, decision)
    structured_done = False
    # structured_market_data 同时服务 quote/financial，只要有一个是 must 就必须在前段执行
    structured_must = any(
        decision.slot_priority(slot_id) == "must" for slot_id in ("quote", "financial") if slot_id in chosen
    )

    for slot in decision.slots:
        if slot.id not in chosen:
            continue
        lazy = slot.priority != "must"
        if slot.id == "entity":
            if decision.stock_mentions:
                _target(plan, lazy).append(
                    ToolStep(
                        tool="stock_resolver",
                        input=", ".join(decision.stock_mentions),
                        reason="用户提供股票名称，需要补全 6 位 A 股代码。",
                        required=True,
                    )
                )
        elif slot.id == "time":
            _target(plan, lazy).append(
                ToolStep(tool="current_time", reason="需要确认当前日期和数据时点。", required=True)
            )
        elif slot.id in {"quote", "financial"}:
            if structured_done:
                continue
            structured_done = True
            _add_structured_step(
                plan,
                decision,
                chosen=chosen,
                stock_label=stock_label,
                sections=sections,
                stock_deps=stock_deps,
                has_stock_code=has_stock_code,
                slot_id=slot.id,
                lazy=not structured_must,
            )
        elif slot.id == "sentiment":
            _target(plan, lazy).append(
                ToolStep(
                    tool="mx_search",
                    input=f"{target_label} 最新 资讯 公告 研报".strip(),
                    reason=f"需要{_target_type_label(decision.target_type)}相关资讯、公告、研报或舆情证据。",
                    depends_on=stock_deps,
                    required=slot.priority == "must",
                )
            )
        elif slot.id == "web":
            _target(plan, lazy).append(
                ToolStep(
                    tool="tavily_search",
                    input=f"{target_label} 最新 金融 市场 行业".strip(),
                    reason="需要宏观、行业、海外或跨市场最新信息。",
                    depends_on=stock_deps,
                    required=slot.priority == "must",
                )
            )
        elif slot.id == "advisor":
            _target(plan, lazy).append(
                ToolStep(
                    tool="advisor",
                    reason="需要基于证据和用户偏好生成投资参考。",
                    depends_on=_advisor_dependencies([*plan.steps, *plan.lazy_steps]),
                    required=slot.priority == "must",
                )
            )
        elif slot.id == "buffett":
            if "buffett" not in selected:
                _add_gap(
                    plan,
                    "Planner 判断适合巴菲特框架，但用户未显式启用 buffett 工具。",
                    slot="buffett",
                )
            elif has_stock_code:
                _target(plan, lazy).append(
                    ToolStep(
                        tool="buffett",
                        input=f"{stock_label} 巴菲特价值投资评估",
                        reason="用户显式启用巴菲特工具。",
                        depends_on=stock_deps,
                        required=True,
                    )
                )
            else:
                _add_gap(
                    plan,
                    "已启用 buffett 工具，但缺少明确 6 位 A 股股票代码。",
                    slot="buffett",
                )

    unresolved = [
        entity.name
        for entity in entities
        if entity.name and not entity.code and decision.target_type == "single_stock"
    ]
    needs_stock_bound_tool = bool(chosen & {"quote", "financial", "advisor", "buffett"})
    if unresolved and needs_stock_bound_tool:
        _add_gap(plan, f"无法确认股票代码: {', '.join(unresolved)}", slot="entity")
        plan.needs_clarification = True
        plan.clarification = f"我识别到 {', '.join(unresolved)}，但无法确认 6 位 A 股代码，请补充股票代码后再继续。"

    plan.steps = _dedupe_steps(plan.steps)
    must_tools = {step.tool for step in plan.steps}
    plan.lazy_steps = [step for step in _dedupe_steps(plan.lazy_steps) if step.tool not in must_tools]
    return plan


def _select_slots(decision: PlannerDecision) -> tuple[set[str], list[str]]:
    """按预算裁剪槽位：must 全保留，if_ok 受预算限制，optional 一律跳过。"""
    chosen = {slot.id for slot in decision.slots if slot.priority == "must"}
    skipped: list[str] = []
    if_ok_used = 0
    for slot in decision.slots:
        if slot.priority == "optional":
            skipped.append(slot.id)
            continue
        if slot.priority != "if_ok":
            continue
        if if_ok_used >= MAX_IF_OK_SLOTS or len(chosen) >= MAX_TOTAL_TOOLS:
            skipped.append(slot.id)
            continue
        chosen.add(slot.id)
        if_ok_used += 1
    return chosen, skipped


def _target(plan: ToolPlanResult, lazy: bool) -> list[ToolStep]:
    return plan.lazy_steps if lazy else plan.steps


def _add_structured_step(
    plan: ToolPlanResult,
    decision: PlannerDecision,
    *,
    chosen: set[str],
    stock_label: str,
    sections: str,
    stock_deps: list[str],
    has_stock_code: bool,
    slot_id: str,
    lazy: bool = False,
) -> None:
    if _supports_structured_market_data(decision):
        reason = f"需要结构化查询{_target_type_label(decision.target_type)}的行情、基本面或历史对比数据。"
        query = _structured_market_data_query_for_target(decision, stock_label)
    elif decision.target_type == "single_stock" and has_stock_code:
        reason = "需要通过后端结构化接口查询个股行情、财务、公司概况和股东数据。"
        query = f"target_type=single_stock; target={stock_label}"
        if sections:
            query = f"{query}; sections={sections}"
    else:
        _add_gap(
            plan,
            "需要行情或财务数据，但缺少明确 6 位 A 股股票代码。",
            slot=slot_id,
            priority=decision.slot_priority(slot_id),
        )
        return
    _target(plan, lazy).append(
        ToolStep(
            tool="structured_market_data",
            input=query,
            reason=reason,
            depends_on=list(stock_deps),
            required="quote" in chosen or "financial" in chosen,
        )
    )


def _structured_sections(chosen: set[str], decision: PlannerDecision) -> str:
    """个股按槽位裁剪要拉的数据段，避免"问股价"也把财报/股东全查一遍。"""
    if decision.target_type != "single_stock":
        return ""
    sections = ["quote"]
    if "financial" in chosen:
        sections.append("financial")
    if "advisor" in chosen or decision.answer_shape == "stock_analysis":
        sections.extend(["profile", "holders"])
    return ",".join(dict.fromkeys(sections))


def _add_gap(plan: ToolPlanResult, reason: str, *, slot: str = "", priority: str = "") -> None:
    if reason in plan.gaps:
        return
    plan.gaps.append(reason)
    plan.slot_gaps.append(
        SlotGap(slot=slot, label=slot_label(slot), reason=reason, priority=priority)
    )


def _stock_label(entities: list[StockEntity]) -> str:
    labels = []
    for entity in entities:
        if entity.code and entity.name:
            labels.append(f"{entity.name}({entity.code})")
        elif entity.code:
            labels.append(entity.code)
        elif entity.name:
            labels.append(entity.name)
    return " ".join(labels)


def _target_label(decision: PlannerDecision, stock_label: str) -> str:
    if decision.target_type == "single_stock":
        return stock_label
    if decision.targets:
        return " ".join(target for target in decision.targets if target)
    labels = {
        "market": "A股市场",
        "macro": "宏观政策",
        "concept": "金融概念",
        "general_chat": "通用问题",
    }
    return labels.get(decision.target_type, "")


def _supports_structured_market_data(decision: PlannerDecision) -> bool:
    return decision.target_type in {"sector", "industry", "index", "fund", "market"} and (
        decision.has_slot("quote") or decision.has_slot("financial") or decision.has_slot("advisor")
    )


def _structured_market_data_query_for_target(decision: PlannerDecision, fallback_label: str) -> str:
    target = _target_label(decision, fallback_label).strip() or fallback_label.strip()
    return f"target_type={decision.target_type}; target={target}"


def _target_type_label(target_type: str) -> str:
    labels = {
        "single_stock": "个股",
        "sector": "板块",
        "industry": "行业",
        "index": "指数",
        "fund": "基金",
        "market": "市场",
        "macro": "宏观",
        "concept": "概念",
        "general_chat": "通用问题",
    }
    return labels.get(target_type, "目标")


def _advisor_dependencies(steps: list[ToolStep]) -> list[str]:
    available_tools = {step.tool for step in steps}
    return [
        tool
        for tool in ["structured_market_data", "mx_search", "tavily_search"]
        if tool in available_tools
    ]


def _dedupe_steps(steps: list[ToolStep]) -> list[ToolStep]:
    result: list[ToolStep] = []
    seen = set()
    for step in steps:
        if step.tool in seen:
            continue
        seen.add(step.tool)
        result.append(step)
    return result
