"""General financial chat pipeline driven by semantic planning and evidence."""

from __future__ import annotations

import queue
import re
import threading
from typing import Iterator

from agents.langchain_runtime.advisor import run_advisor
from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.core.slots import slot_label
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings
from agents.langchain_runtime.observability import llm_done_event, llm_error_event, llm_start_event, start_timer
from agents.langchain_runtime.tools.buffett import buffett_query
from agents.langchain_runtime.tools.current_time import current_time_query
from agents.langchain_runtime.tools.mx_search import mx_search_query
from agents.langchain_runtime.tools.structured_stock_data import structured_market_data_query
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
    effective_message = _resolve_clarification_selection(user_message, history)
    yield {"type": "status", "stage": "planning", "content": "正在判断是否需要工具...\n"}

    decision = plan_general_chat(effective_message, _history_for_planner(history), selected_tools=selected_tools)
    yield _trace_intent(decision)
    resolution = (
        resolve_stock_candidates(effective_message, decision, candidate_lookup=lookup_stock_candidates)
        if decision.target_type == "single_stock"
        else _empty_resolution()
    )
    yield _trace_entity_resolution(resolution)
    if resolution.needs_clarification:
        yield {"type": "status", "stage": "clarification_needed", "content": "需要确认股票标的。\n"}
        yield {"type": "delta", "content": resolution.clarification}
        return

    plan = build_tool_plan(decision, selected_tools=selected_tools, resolved_entities=resolution.entities)
    plan.gaps.extend(gap for gap in resolution.gaps if gap not in plan.gaps)
    yield _trace_tool_plan(plan)

    if plan.needs_clarification:
        yield {"type": "status", "stage": "clarification_needed", "content": "需要补充关键信息。\n"}
        yield {"type": "delta", "content": plan.clarification}
        return

    if plan.steps:
        yield {"type": "status", "stage": "tool_execution", "content": "正在获取并汇总金融证据...\n"}
    sink: dict = {}
    yield from _iter_tool_progress(
        plan,
        effective_message,
        {
            "current_time": lambda _: current_time_query(),
            "structured_market_data": structured_market_data_query,
            "mx_search": mx_search_query,
            "tavily_search": _latest_tavily_search_query,
            "sentiment_ai": run_sentiment_on_evidence,
            "advisor": lambda query: run_advisor(query, max_answer_chars=1600),
            "buffett": buffett_query,
        },
        sink,
    )
    if sink.get("error") is not None:
        yield {"type": "error", "content": f"工具执行失败: {sink['error']}"}
        return
    tool_results = sink.get("results") or []
    yield _trace_tool_results(tool_results)
    evidence = build_evidence(tool_results, plan.gaps, plan.slot_gaps)
    unresolved_gaps = _collect_gaps(evidence)
    if unresolved_gaps:
        yield {"type": "status", "stage": "gap_search", "content": "正在补充检索信息缺口...\n"}
        yield _trace_gap_search(unresolved_gaps)
        supplemental_results = _search_gaps_with_tavily(effective_message, unresolved_gaps)
        supplemental_evidence = build_evidence(supplemental_results, [])
        evidence.extend(supplemental_evidence)
        if _has_successful_supplemental_web_evidence(supplemental_evidence):
            unresolved_gaps = []
        else:
            unresolved_gaps = _dedupe([*unresolved_gaps, *_collect_gaps(supplemental_evidence)])

    evidence_context = format_evidence_context(evidence, unresolved_gaps)

    yield _evidence_event(evidence, unresolved_gaps)
    yield {"type": "status", "stage": "evidence_merge", "content": "正在生成综合回答...\n"}
    yield from _stream_final_answer(effective_message, history, evidence_context)
    source_text = format_web_sources_for_chat(evidence)
    gap_text = format_data_gaps_for_chat([], unresolved_gaps)
    if source_text:
        yield {"type": "delta", "content": f"\n\n{source_text}"}
    if gap_text:
        yield {"type": "delta", "content": f"\n\n{gap_text}"}


def _trace_event(stage: str, title: str, items: list[str], payload: dict) -> dict:
    content = f"**{title}**\n" + "\n".join(f"- {item}" for item in items if item)
    return {"type": "trace", "stage": stage, "title": title, "content": content, "payload": payload}


def _empty_resolution():
    from .entity_resolution import StockResolutionResult

    return StockResolutionResult()


def _evidence_event(evidence, gaps: list[str]) -> dict:
    """证据折叠块：前端展示来源、采集时点、A/B/C 分级与时效。"""
    items = [
        {
            "source": item.source,
            "slot": item.slot,
            "slotLabel": slot_label(item.slot),
            "category": item.category,
            "summary": item.summary,
            "sourceKind": item.source_kind,
            "freshness": item.freshness,
            "reliability": item.reliability,
            "asOf": item.as_of,
            "evidenceId": f"E{idx}",
            "grade": item.grade,
            "fresh": item.fresh,
            "webSources": [
                {"title": source.title, "url": source.url, "publishedDate": source.published_date}
                for source in item.web_sources
            ],
        }
        for idx, item in enumerate(evidence, start=1)
    ]
    return {"type": "evidence", "items": items, "gaps": gaps}


def _trace_intent(decision) -> dict:
    slot_items = [
        f"{slot_label(slot.id)}（{slot.priority}）" for slot in decision.slots
    ]
    return _trace_event(
        "intent",
        "识别意图",
        [
            f"问题类型: {decision.topic_type}",
            f"回答形态: {decision.answer_shape}",
            f"置信度: {decision.confidence:.2f}",
            f"证据槽位: {', '.join(slot_items) if slot_items else '无需外部数据'}",
        ],
        {
            "target_type": decision.target_type,
            "targets": decision.targets,
            "answer_mode": decision.answer_mode,
            "answer_shape": decision.answer_shape,
            "topic_type": decision.topic_type,
            "confidence": decision.confidence,
            "slots": [slot.model_dump() for slot in decision.slots],
            "stock_mentions": decision.stock_mentions,
            "stock_codes": decision.stock_codes,
        },
    )


def _trace_entity_resolution(resolution) -> dict:
    entities = [
        {"code": item.code, "name": item.name, "confidence": item.confidence, "source": item.source}
        for item in resolution.entities
    ]
    candidates = [
        {
            "code": item.code,
            "name": item.name,
            "market": item.market,
            "confidence": item.confidence,
            "source": item.source,
        }
        for item in resolution.candidates
    ]
    labels = [f"{item['name']}({item['code']}) 置信度 {item['confidence']:.2f}" for item in entities]
    if not labels and candidates:
        labels = [f"候选: {item['name']}({item['code']}) 置信度 {item['confidence']:.2f}" for item in candidates[:5]]
    return _trace_event(
        "entity_resolution",
        "股票解析",
        labels or ["未识别到明确股票标的"],
        {
            "entities": entities,
            "candidates": candidates,
            "needs_clarification": resolution.needs_clarification,
            "gaps": resolution.gaps,
        },
    )


def _trace_tool_plan(plan) -> dict:
    tools = [step.tool for step in plan.steps]
    items = [f"{step.tool}: {step.reason}" for step in plan.steps]
    if plan.skipped_slots:
        items.append(f"本轮跳过槽位: {', '.join(slot_label(slot) for slot in plan.skipped_slots)}")
    if plan.gaps:
        items.extend(f"缺口: {gap}" for gap in plan.gaps)
    return _trace_event(
        "tool_plan",
        "工具计划",
        items or ["无需调用外部工具"],
        {
            "tools": tools,
            "steps": [step.model_dump() for step in plan.steps],
            "gaps": plan.gaps,
            "slot_gaps": [gap.model_dump() for gap in plan.slot_gaps],
            "skipped_slots": plan.skipped_slots,
        },
    )


def _iter_tool_progress(plan, user_message: str, tool_funcs: dict, sink: dict):
    """在线程里跑工具计划，边跑边 yield 工具进度事件；结果与异常写入 sink。"""
    events: queue.Queue = queue.Queue()

    def _worker() -> None:
        try:
            sink["results"] = execute_tool_plan(
                plan, user_message, tool_funcs, on_event=events.put
            )
        except Exception as exc:
            sink["error"] = exc
        finally:
            events.put(None)

    worker = threading.Thread(target=_worker, daemon=True, name="gc-tool-stream")
    worker.start()
    try:
        while True:
            item = events.get()
            if item is None:
                break
            yield _tool_progress_trace(item)
    finally:
        worker.join(timeout=5)


def _tool_progress_trace(item: dict) -> dict:
    """把执行器的工具事件转成 trace 事件，stage 即事件名（WS 层据此映射 chat.tool_*）。"""
    name = str(item.get("name") or "tool_call_started")
    tool = item.get("tool") or "工具"
    if name == "tool_call_started":
        content = f"正在执行 {tool}…"
    elif name == "tool_call_completed":
        content = f"{tool} 完成（{item.get('duration_ms', 0)}ms）"
    else:
        content = f"{tool} 失败: {item.get('error') or '未知错误'}"
    return {"type": "trace", "stage": name, "title": "工具执行", "content": content, "payload": item}


def _trace_tool_results(tool_results: list[ToolExecutionResult]) -> dict:
    ok_tools = [item.tool for item in tool_results if item.status == "ok" and not _looks_like_tool_gap(item.output)]
    gap_tools = [item.tool for item in tool_results if item.status != "ok" or _looks_like_tool_gap(item.output)]
    items = []
    if ok_tools:
        items.append(f"成功: {', '.join(ok_tools)}")
    if gap_tools:
        items.append(f"存在缺口: {', '.join(gap_tools)}")
    return _trace_event(
        "tool_results",
        "工具结果",
        items or ["工具未返回可用结果"],
        {"ok_tools": ok_tools, "gap_tools": gap_tools},
    )


def _looks_like_tool_gap(text: str) -> bool:
    return any(keyword in (text or "") for keyword in ["错误", "异常", "未配置", "未返回", "查询失败", "未找到", "失败"])


def _trace_gap_search(gaps: list[str]) -> dict:
    return _trace_event(
        "gap_search",
        "缺口补查",
        [f"使用 Tavily 补查: {gap}" for gap in gaps[:5]],
        {"gaps": gaps[:5], "tool": "tavily_search"},
    )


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


def _resolve_clarification_selection(user_message: str, history: list) -> str:
    selection = (user_message or "").strip()
    last_assistant_idx = -1
    selected_label = ""
    choice = int(selection) if re.fullmatch(r"[1-5]", selection) else None
    for idx in range(len(history or []) - 1, -1, -1):
        item = history[idx]
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = item.get("content") or ""
        if "请选择要分析的股票" in content and choice is not None:
            selected_label = _candidate_label_from_clarification(content, choice)
        elif _is_stock_code_clarification(content):
            selected_label = selection
        else:
            continue
        if selected_label:
            last_assistant_idx = idx
            break
    if not selected_label:
        return user_message
    original_question = _previous_user_question(history, last_assistant_idx)
    if original_question:
        return f"{selected_label} {original_question}"
    return selected_label


def _is_stock_code_clarification(content: str) -> bool:
    text = content or ""
    return "无法确认" in text and ("股票代码" in text or "A 股代码" in text or "A股代码" in text)


def _candidate_label_from_clarification(content: str, choice: int) -> str:
    pattern = rf"^\s*{choice}\.\s*([\u4e00-\u9fa5A-Za-z0-9·\s]+)\(((?:00|30|60|68)\d{{4}})\)"
    for line in (content or "").splitlines():
        match = re.search(pattern, line)
        if match:
            name = re.sub(r"\s+", "", match.group(1))
            code = match.group(2)
            return f"{name}({code})"
    return ""


def _previous_user_question(history: list, before_idx: int) -> str:
    for idx in range(before_idx - 1, -1, -1):
        item = history[idx]
        if isinstance(item, dict) and item.get("role") == "user":
            return (item.get("content") or "").strip()
    return ""


def _stream_final_answer(user_message: str, history: list, evidence_context: str) -> Iterator[dict]:
    try:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=100000)
        yield llm_start_event("chat.general.pipeline", settings)
        started_at = start_timer()
        messages = [{"role": "system", "content": FINAL_ANSWER_PROMPT}]
        messages.extend(compact_history(history, profile="wide"))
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
