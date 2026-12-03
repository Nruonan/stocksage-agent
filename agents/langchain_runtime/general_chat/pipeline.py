"""General financial chat pipeline driven by semantic planning and evidence."""

from __future__ import annotations

import queue
import re
import threading
from typing import Iterator

from agents.langchain_runtime.advisor import run_advisor
from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.core.events import error_event
from agents.langchain_runtime.core.slots import slot_label
from agents.langchain_runtime.disclaimer import DISCLAIMER_TEXT, disclaimer_delta, has_disclaimer
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings
from agents.langchain_runtime.observability import llm_done_event, llm_error_event, llm_start_event, start_timer
from agents.langchain_runtime.tools.buffett import buffett_query
from agents.langchain_runtime.tools.current_time import current_time_query
from agents.langchain_runtime.tools.mx_search import mx_search_query
from agents.langchain_runtime.tools.recommend import recommend_query
from agents.langchain_runtime.tools.structured_stock_data import structured_market_data_query
from agents.langchain_runtime.tools.tavily_search import tavily_search_query

from .entities import (
    StockEntity,
    detect_known_stock_mentions,
    extract_stock_codes,
    find_stock_code_in_history,
    split_stock_prefix,
)
from .entity_resolution import lookup_stock_candidates, resolve_stock_candidates
from .evidence import (
    EvidenceItem,
    ToolExecutionResult,
    build_evidence,
    format_data_gaps_for_chat,
    format_evidence_context,
    format_web_sources_for_chat,
    looks_like_tool_failure,
)
from .executor import execute_tool_plan
from .manual import load_manual
from .planner import plan_general_chat
from .prompts import FINAL_ANSWER_PROMPT
from .router import ROUTE_MIN_CONFIDENCE, route_message
from .sentiment import run_sentiment_on_evidence
from .tool_plan import build_tool_plan


GENERAL_CHAT_EXTRA_BODY = {"enable_thinking": False}

# #24：闲聊/概念直答时的证据占位，明确禁止编造实时数据
DIRECT_ANSWER_CONTEXT = (
    "## Evidence Context\n"
    "本次问题不需要外部数据，请基于通用金融知识回答。\n"
    "不要编造实时行情、最新财务数据或新闻；若需要具体数值，说明需要用户提供标的或代码。"
)

# 指代词：命中且当前句无明确标的时，继承会话标的
_ANAPHORA_TERMS = ("它", "这只", "这个股票", "该股", "那基金", "这个板块", "上面那只", "刚才那只")
# "其它/其他" 含 "它"，先剔除再判断指代
_ANAPHORA_EXCLUDE = ("其它", "其他", "它人")


def general_chat_stream(
    user_message: str,
    history: list | None = None,
    selected_tools: list[str] | None = None,
    session_entity: StockEntity | None = None,
) -> Iterator[dict]:
    """Run the semantic general chat pipeline and emit existing NDJSON-compatible events."""
    history = history or []
    selected_tools = selected_tools or []
    # 前缀标的只作上下文，先剥离再解析：否则"比亚迪呢"会带着页面标的的代码进入解析，
    # 用旧标的的数据回答新标的
    message_body, page_entity = split_stock_prefix(user_message)
    effective_message = _resolve_clarification_selection(message_body, history)
    effective_message, inherited_label = _apply_session_reference(
        effective_message, session_entity or page_entity or _entity_from_history(history)
    )
    yield {"type": "status", "stage": "planning", "content": "正在判断是否需要工具...\n"}

    route = route_message(effective_message)
    yield _trace_route(route)
    if route.kind == "recommend" and route.confidence >= ROUTE_MIN_CONFIDENCE:
        # 双重护栏：带明确标的（或来自个股页）的问句必须走个股分析，不能进选股引擎
        if _has_explicit_target(effective_message) or page_entity is not None:
            yield _trace_event(
                "route",
                "路由修正",
                ["命中推荐词但已指定标的，改走个股分析"],
                {"kind": "analysis", "reason": "recommend_with_target", "confidence": route.confidence},
            )
        else:
            yield from _stream_recommendation(effective_message, history)
            return
    if route.needs_tools is False and route.confidence >= ROUTE_MIN_CONFIDENCE:
        yield from _stream_direct_answer(effective_message, history)
        return

    decision = plan_general_chat(effective_message, _history_for_planner(history), selected_tools=selected_tools)
    yield _trace_intent(decision)
    resolution = (
        resolve_stock_candidates(effective_message, decision, candidate_lookup=lookup_stock_candidates)
        if decision.target_type == "single_stock"
        else _empty_resolution()
    )
    if decision.target_type == "single_stock" and not resolution.entities and page_entity is not None:
        # 本句没提新标的时，页面标的作为上下文兜底（不覆盖用户新提的标的）
        resolution = resolution.model_copy(update={"entities": [page_entity]})
        inherited_label = inherited_label or f"{page_entity.name}({page_entity.code})"
    yield _trace_entity_resolution(resolution, inherited_label=inherited_label)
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
        yield error_event("tool_failed", f"工具执行失败: {sink['error']}", stage="tool_execution")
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
            # 网页补查只能消解联网类缺口：代码缺失、财务缺失等仍要如实披露
            web_gaps = _web_gap_texts(evidence)
            unresolved_gaps = [gap for gap in unresolved_gaps if gap not in web_gaps]
        else:
            unresolved_gaps = _dedupe([*unresolved_gaps, *_collect_gaps(supplemental_evidence)])

    evidence_context = format_evidence_context(evidence, unresolved_gaps)

    yield _evidence_event(evidence, unresolved_gaps)
    yield {"type": "status", "stage": "evidence_merge", "content": "正在生成综合回答...\n"}
    answer_parts: list[str] = []
    for event in _stream_final_answer(
        effective_message,
        history,
        evidence_context,
        answer_shape=decision.answer_shape,
        dims=[slot.id for slot in decision.slots],
    ):
        if event.get("type") == "delta":
            answer_parts.append(event.get("content") or "")
        yield event
    source_text = format_web_sources_for_chat(evidence)
    gap_text = format_data_gaps_for_chat([], unresolved_gaps)
    if source_text:
        yield {"type": "delta", "content": f"\n\n{source_text}"}
    if gap_text:
        yield {"type": "delta", "content": f"\n\n{gap_text}"}
    # #30：免责声明在出口强制补齐，不依赖模型是否遵守 prompt
    if not has_disclaimer("".join(answer_parts)):
        yield {"type": "delta", "content": disclaimer_delta()}


def _stream_recommendation(message: str, history: list) -> Iterator[dict]:
    """#27/#29：推荐意图走推荐引擎，先发结构化候选，再生成自然语言解读。"""
    yield {"type": "status", "stage": "recommend", "content": "正在筛选候选标的...\n"}
    try:
        result = recommend_query(message, limit=5)
    except Exception as exc:
        yield {"type": "delta", "content": f"推荐引擎暂不可用：{exc}。请提供板块名称或财务条件后重试。"}
        yield {"type": "delta", "content": disclaimer_delta()}
        return

    candidates = result.get("candidates") or []
    if not candidates:
        reason = result.get("degraded") or "未筛出满足条件的标的"
        yield {"type": "delta", "content": f"本轮未筛出候选：{reason}。可以放宽估值或 ROE 条件后重试。"}
        yield {"type": "delta", "content": disclaimer_delta()}
        return

    yield {
        "type": "recommendation",
        "as_of": result.get("as_of"),
        "universe_size": result.get("universe_size"),
        "filters_applied": result.get("filters_applied") or [],
        "degraded": result.get("degraded") or "",
        "candidates": candidates,
        "disclaimer": DISCLAIMER_TEXT,
    }
    yield _trace_event(
        "recommend",
        "推荐候选",
        [f"{item['name']}({item['code']}) 评分 {item['score']}" for item in candidates],
        {"candidates": candidates, "as_of": result.get("as_of")},
    )

    context = _format_recommendation_context(candidates, result)
    answer_parts: list[str] = []
    for event in _stream_final_answer(
        message, history, context, answer_shape="stock_analysis", dims=["quote", "financial", "advisor"]
    ):
        if event.get("type") == "delta":
            answer_parts.append(event.get("content") or "")
        yield event
    if not has_disclaimer("".join(answer_parts)):
        yield {"type": "delta", "content": disclaimer_delta()}


def _format_recommendation_context(candidates: list[dict], result: dict) -> str:
    lines = [
        "## Evidence Context",
        "以下候选由后端推荐引擎确定性算分（分数不可改写），只能在此基础上解释，不得新增标的。",
        f"筛选条件: {'；'.join(result.get('filters_applied') or []) or '无'}",
        f"候选池: {result.get('universe_size') or 0} 只；数据时点: {result.get('as_of') or '未知'}",
    ]
    for idx, item in enumerate(candidates, start=1):
        lines.append(f"\n### {idx}. {item['name']}({item['code']}) 评分 {item['score']}/100（{item['tier']}）")
        lines.append(f"coverage: {item['coverage_pct']}%")
        lines.append("reasons:")
        lines.extend(f"- {reason}" for reason in item.get("reasons") or [])
        lines.append("risks:")
        lines.extend(f"- {risk}" for risk in item.get("risks") or [])
        if item.get("data_gaps"):
            lines.append(f"data_gaps: {', '.join(item['data_gaps'])}")
    return "\n".join(lines)


def _trace_route(route) -> dict:
    return _trace_event(
        "route",
        "意图路由",
        [
            f"类型: {route.kind}",
            f"置信度: {route.confidence:.2f}",
            f"依据: {route.reason}",
        ],
        {
            "kind": route.kind,
            "needs_tools": route.needs_tools,
            "confidence": route.confidence,
            "reason": route.reason,
        },
    )


def _stream_direct_answer(message: str, history: list) -> Iterator[dict]:
    """#24 直答：跳过 planner 与工具链，仅做一次合成。"""
    answer_parts: list[str] = []
    for event in _stream_final_answer(message, history, DIRECT_ANSWER_CONTEXT, answer_shape="chat"):
        if event.get("type") == "delta":
            answer_parts.append(event.get("content") or "")
        yield event
    if not has_disclaimer("".join(answer_parts)):
        yield {"type": "delta", "content": disclaimer_delta()}


def _entity_from_history(history: list) -> StockEntity | None:
    """会话记录未落标的时，从历史用户消息回退推断最近提到的代码。"""
    code = find_stock_code_in_history(history)
    return StockEntity(code=code, confidence=0.7, source="history_inherit") if code else None


def _has_explicit_target(message: str) -> bool:
    return bool(extract_stock_codes(message) or detect_known_stock_mentions(message))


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


def _trace_entity_resolution(resolution, inherited_label: str = "") -> dict:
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
    if inherited_label:
        labels = [f"继承会话标的: {inherited_label}", *labels]
    return _trace_event(
        "entity_resolution",
        "股票解析",
        labels or ["未识别到明确股票标的"],
        {
            "entities": entities,
            "candidates": candidates,
            "needs_clarification": resolution.needs_clarification,
            "gaps": resolution.gaps,
            "inherited_from_session": bool(inherited_label),
        },
    )


def _trace_tool_plan(plan) -> dict:
    tools = [step.tool for step in plan.steps]
    lazy_tools = [step.tool for step in plan.lazy_steps]
    items = [f"{step.tool}: {step.reason}" for step in plan.steps]
    if lazy_tools:
        items.append(f"惰性候选（证据足够则跳过）: {', '.join(lazy_tools)}")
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
            "lazy_tools": lazy_tools,
            "steps": [step.model_dump() for step in plan.steps],
            "lazy_steps": [step.model_dump() for step in plan.lazy_steps],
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
    elif name == "tool_call_skipped":
        content = f"跳过 {tool}：{item.get('reason') or '前序证据已足够'}"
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
    return looks_like_tool_failure(text)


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


def _web_gap_texts(evidence: list[EvidenceItem]) -> set[str]:
    """归因到联网槽位的缺口文本；只有这些能被网页补查消解。"""
    return {gap for item in evidence if item.slot == "web" for gap in item.gaps}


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


def _apply_session_reference(message: str, session_entity: StockEntity | None) -> tuple[str, str]:
    """#25：指代句补全会话标的，返回（补全后文本, 继承的标的标签）。

    只在当前句完全没有明确标的时才继承，避免"那比亚迪呢"被接到上一只。
    """
    text = (message or "").strip()
    if not session_entity or not session_entity.code:
        return message, ""
    if extract_stock_codes(text) or detect_known_stock_mentions(text):
        return message, ""
    probe = text
    for word in _ANAPHORA_EXCLUDE:
        probe = probe.replace(word, "")
    if not any(term in probe for term in _ANAPHORA_TERMS):
        return message, ""
    label = f"{session_entity.name}({session_entity.code})" if session_entity.name else session_entity.code
    return f"{label} {text}", label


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


def _stream_final_answer(
    user_message: str,
    history: list,
    evidence_context: str,
    answer_shape: str = "",
    dims: list[str] | None = None,
) -> Iterator[dict]:
    try:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=100000)
        yield llm_start_event("chat.general.pipeline", settings)
        started_at = start_timer()
        messages = [{"role": "system", "content": FINAL_ANSWER_PROMPT}]
        messages.extend(compact_history(history, profile="wide"))
        # #42：按回答形态按需注入方法论手册，quick_quote/chat 不注入
        manual = load_manual(answer_shape, dims or [])
        if manual:
            messages.append({"role": "system", "content": f"## 分析方法论\n{manual}"})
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
