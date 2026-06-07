"""General financial chat pipeline driven by semantic planning and evidence."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.advisor import run_advisor
from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings
from agents.langchain_runtime.observability import llm_done_event, llm_error_event, llm_start_event, start_timer
from agents.langchain_runtime.tools.buffett import buffett_query
from agents.langchain_runtime.tools.current_time import current_time_query
from agents.langchain_runtime.tools.mx_data import mx_data_query
from agents.langchain_runtime.tools.mx_search import mx_search_query
from agents.langchain_runtime.tools.tavily_search import tavily_search_query

from .entity_resolution import lookup_stock_candidates, resolve_stock_candidates
from .evidence import (
    EvidenceItem,
    ToolExecutionResult,
    build_evidence,
    format_data_gaps_for_chat,
    format_evidence_context,
    format_web_sources_for_chat,
)
from .executor import execute_tool_plan
from .planner import plan_general_chat
from .prompts import FINAL_ANSWER_PROMPT
from .sentiment import run_sentiment_on_evidence
from .tool_plan import build_tool_plan


GENERAL_CHAT_EXTRA_BODY = {"enable_thinking": False}


def general_chat_stream(
    user_message: str,
    history: list | None = None,
    selected_tools: list[str] | None = None,
) -> Iterator[dict]:
    """Run the semantic general chat pipeline and emit existing NDJSON-compatible events."""
    history = history or []
    selected_tools = selected_tools or []
    yield {"type": "status", "stage": "planning", "content": "正在判断是否需要工具...\n"}

    decision = plan_general_chat(user_message, _history_for_planner(history), selected_tools=selected_tools)
    resolution = resolve_stock_candidates(user_message, decision, candidate_lookup=lookup_stock_candidates)
    if resolution.needs_clarification:
        yield {"type": "status", "stage": "clarification_needed", "content": "需要确认股票标的。\n"}
        yield {"type": "delta", "content": resolution.clarification}
        return

    plan = build_tool_plan(decision, selected_tools=selected_tools, resolved_entities=resolution.entities)
    plan.gaps.extend(gap for gap in resolution.gaps if gap not in plan.gaps)

    if plan.needs_clarification:
        yield {"type": "status", "stage": "clarification_needed", "content": "需要补充关键信息。\n"}
        yield {"type": "delta", "content": plan.clarification}
        return

    if plan.steps:
        yield {"type": "status", "stage": "tool_execution", "content": "正在获取并汇总金融证据...\n"}
    tool_results = execute_tool_plan(
        plan,
        user_message,
        {
            "current_time": lambda _: current_time_query(),
            "mx_data": mx_data_query,
            "mx_search": mx_search_query,
            "tavily_search": _latest_tavily_search_query,
            "sentiment_ai": run_sentiment_on_evidence,
            "advisor": lambda query: run_advisor(query, max_answer_chars=1600),
            "buffett": buffett_query,
        },
    )
    evidence = build_evidence(tool_results, plan.gaps)
    unresolved_gaps = _collect_gaps(evidence)
    if unresolved_gaps:
        yield {"type": "status", "stage": "gap_search", "content": "正在补充检索信息缺口...\n"}
        supplemental_results = _search_gaps_with_tavily(user_message, unresolved_gaps)
        supplemental_evidence = build_evidence(supplemental_results, [])
        evidence.extend(supplemental_evidence)
        if _has_successful_supplemental_web_evidence(supplemental_evidence):
            unresolved_gaps = []
        else:
            unresolved_gaps = _dedupe([*unresolved_gaps, *_collect_gaps(supplemental_evidence)])

    evidence_context = format_evidence_context(evidence, unresolved_gaps)

    yield {"type": "status", "stage": "evidence_merge", "content": "正在生成综合回答...\n"}
    yield from _stream_final_answer(user_message, history, evidence_context)
    source_text = format_web_sources_for_chat(evidence)
    gap_text = format_data_gaps_for_chat([], unresolved_gaps)
    if source_text:
        yield {"type": "delta", "content": f"\n\n{source_text}"}
    if gap_text:
        yield {"type": "delta", "content": f"\n\n{gap_text}"}


def _latest_tavily_search_query(query: str) -> str:
    try:
        return tavily_search_query(query, max_results=5, time_range="month")
    except TypeError:
        return tavily_search_query(query)


def _search_gaps_with_tavily(user_message: str, gaps: list[str]) -> list[ToolExecutionResult]:
    query = (
        f"用户问题: {user_message}\n"
        "信息缺口:\n"
        + "\n".join(f"- {gap}" for gap in gaps[:5])
        + "\n请搜索最新公开网页资料补充这些缺口。"
    )
    return [
        ToolExecutionResult(
            tool="tavily_search",
            input=query,
            output=_latest_tavily_search_query(query),
            category="web_search",
        )
    ]


def _collect_gaps(evidence: list[EvidenceItem]) -> list[str]:
    gaps: list[str] = []
    for item in evidence:
        for gap in item.gaps:
            if gap not in gaps:
                gaps.append(gap)
    return gaps


def _has_successful_supplemental_web_evidence(evidence: list[EvidenceItem]) -> bool:
    for item in evidence:
        if item.source == "tavily_search" and item.confidence >= 0.7 and (item.web_sources or item.raw_excerpt):
            return True
    return False


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen = set()
    for value in values:
        normalized = (value or "").strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _history_for_planner(history: list) -> list:
    return [item for item in history or [] if not (isinstance(item, dict) and item.get("role") == "system")]


def _stream_final_answer(user_message: str, history: list, evidence_context: str) -> Iterator[dict]:
    try:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=1600)
        yield llm_start_event("chat.general.pipeline", settings)
        started_at = start_timer()
        messages = [{"role": "system", "content": FINAL_ANSWER_PROMPT}]
        messages.extend(compact_history(history, max_messages=6, max_chars=3000))
        messages.append({"role": "system", "content": evidence_context})
        messages.append({"role": "user", "content": user_message})

        model = create_chat_model(streaming=True, settings=settings, extra_body=GENERAL_CHAT_EXTRA_BODY)
        last_chunk = None
        emitted_delta = False
        for chunk in model.stream(messages):
            last_chunk = chunk
            content = final_text_from_result(chunk)
            if content:
                emitted_delta = True
                yield {"type": "delta", "content": content}

        if not emitted_delta:
            fallback_model = create_chat_model(streaming=False, settings=settings, extra_body=GENERAL_CHAT_EXTRA_BODY)
            fallback_result = fallback_model.invoke(messages)
            content = final_text_from_result(fallback_result).strip()
            if content:
                emitted_delta = True
                last_chunk = fallback_result
                yield {"type": "delta", "content": content}

        if not emitted_delta:
            yield {
                "type": "delta",
                "content": "模型本次没有返回有效内容，请稍后重试，或换一种更具体的问法。",
            }

        yield llm_done_event("chat.general.pipeline", settings, started_at, last_chunk)
    except Exception as exc:
        yield llm_error_event("chat.general.pipeline", locals().get("settings"), exc, locals().get("started_at"))
        yield {
            "type": "delta",
            "content": "通用聊天生成失败。请稍后重试，或提供更具体的问题和股票代码。",
        }
