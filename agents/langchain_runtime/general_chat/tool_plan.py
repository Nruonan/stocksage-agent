"""Normalize planner output into deterministic tool steps."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .entities import StockEntity, resolve_stock_entities
from .planner import PlannerDecision


class ToolStep(BaseModel):
    tool: str
    input: str = ""
    reason: str = ""
    depends_on: list[str] = Field(default_factory=list)
    required: bool = False


class ToolPlanResult(BaseModel):
    steps: list[ToolStep] = Field(default_factory=list)
    entities: list[StockEntity] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    needs_sentiment_analysis: bool = False
    needs_clarification: bool = False
    clarification: str = ""


def build_tool_plan(
    decision: PlannerDecision,
    selected_tools: list[str] | None = None,
    resolved_entities: list[StockEntity] | None = None,
) -> ToolPlanResult:
    selected = set(selected_tools or [])
    entities = resolved_entities if resolved_entities is not None else resolve_stock_entities(decision.stock_codes, decision.stock_mentions)
    has_stock_code = any(entity.code for entity in entities)
    gaps: list[str] = []
    steps: list[ToolStep] = []

    if decision.needs_stock_resolution and decision.stock_mentions:
        steps.append(
            ToolStep(
                tool="stock_resolver",
                input=", ".join(decision.stock_mentions),
                reason="用户提供股票名称，需要补全 6 位 A 股代码。",
                required=True,
            )
        )

    if decision.needs_current_time:
        steps.append(ToolStep(tool="current_time", reason="需要确认当前日期和数据时点。", required=True))

    stock_label = _stock_label(entities)
    stock_deps = ["stock_resolver"] if decision.needs_stock_resolution and decision.stock_mentions else []

    if (decision.needs_market_data or decision.needs_financial_data or decision.needs_advisor) and has_stock_code:
        steps.append(
            ToolStep(
                tool="mx_data",
                input=f"{stock_label} 行情 估值 财务",
                reason="需要行情、估值或财务证据。",
                depends_on=stock_deps,
                required=decision.needs_market_data or decision.needs_financial_data,
            )
        )
    elif decision.needs_market_data or decision.needs_financial_data:
        gaps.append("需要行情或财务数据，但缺少明确 6 位 A 股股票代码。")

    if decision.needs_sentiment or decision.needs_advisor:
        steps.append(
            ToolStep(
                tool="mx_search",
                input=f"{stock_label} 最新 资讯 公告 研报".strip(),
                reason="需要 A 股新闻、公告、研报或舆情证据。",
                depends_on=stock_deps,
            )
        )

    is_stock_analysis = bool(entities) or decision.needs_stock_resolution or decision.needs_market_data or decision.needs_financial_data
    if is_stock_analysis or decision.needs_web_search or decision.needs_sentiment or decision.needs_advisor:
        steps.append(
            ToolStep(
                tool="tavily_search",
                input=f"{stock_label} 最新 金融 市场 行业".strip(),
                reason="需要宏观、行业、海外或跨市场最新信息。",
                depends_on=stock_deps,
            )
        )

    if decision.needs_advisor:
        steps.append(
            ToolStep(
                tool="advisor",
                reason="需要基于证据和用户偏好生成投资参考。",
                depends_on=["mx_data", "mx_search", "tavily_search"],
            )
        )

    if decision.needs_buffett:
        if "buffett" not in selected:
            gaps.append("Planner 判断适合巴菲特框架，但用户未显式启用 buffett 工具。")
        elif has_stock_code:
            steps.append(
                ToolStep(
                    tool="buffett",
                    input=f"{stock_label} 巴菲特价值投资评估",
                    reason="用户显式启用巴菲特工具。",
                    depends_on=stock_deps,
                )
            )
        else:
            gaps.append("已启用 buffett 工具，但缺少明确 6 位 A 股股票代码。")

    unresolved = [entity.name for entity in entities if entity.name and not entity.code]
    needs_stock_bound_tool = decision.needs_market_data or decision.needs_financial_data or decision.needs_advisor or decision.needs_buffett
    if unresolved and needs_stock_bound_tool:
        return ToolPlanResult(
            steps=steps,
            entities=entities,
            gaps=[*gaps, f"无法确认股票代码: {', '.join(unresolved)}"],
            needs_sentiment_analysis=decision.needs_sentiment,
            needs_clarification=True,
            clarification=f"我识别到 {', '.join(unresolved)}，但无法确认 6 位 A 股代码，请补充股票代码后再继续。",
        )

    return ToolPlanResult(
        steps=_dedupe_steps(steps),
        entities=entities,
        gaps=gaps,
        needs_sentiment_analysis=decision.needs_sentiment,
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


def _dedupe_steps(steps: list[ToolStep]) -> list[ToolStep]:
    result: list[ToolStep] = []
    seen = set()
    for step in steps:
        if step.tool in seen:
            continue
        seen.add(step.tool)
        result.append(step)
    return result
