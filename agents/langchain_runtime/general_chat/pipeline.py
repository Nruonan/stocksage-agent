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

from .evidence import build_evidence, format_evidence_context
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

    decision = plan_general_chat(user_message, history, selected_tools=selected_tools)
    plan = build_tool_plan(decision, selected_tools=selected_tools)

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
            "tavily_search": tavily_search_query,
            "sentiment_ai": run_sentiment_on_evidence,
            "advisor": lambda query: run_advisor(query, max_answer_chars=1600),
            "buffett": buffett_query,
        },
    )
    evidence = build_evidence(tool_results, plan.gaps)
    evidence_context = format_evidence_context(evidence, plan.gaps)

    yield {"type": "status", "stage": "evidence_merge", "content": "正在生成综合回答...\n"}
    yield from _stream_final_answer(user_message, history, evidence_context)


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
