"""General chat adapter for Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Iterator

from agents.langchain_runtime.advisor import run_advisor
from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.core.state import (
    AgentState,
    Entity,
    ExecutionPlan,
    PerceptionResult,
    ToolStep,
    UserRequest,
)
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings
from agents.langchain_runtime.tools.buffett import buffett_query
from agents.langchain_runtime.tools.current_time import current_time_query
from agents.langchain_runtime.tools.mx_search import mx_search_query
from agents.langchain_runtime.tools.structured_stock_data import structured_market_data_query
from agents.langchain_runtime.tools.tavily_search import tavily_search_query
from agents.text_truncation import truncate_at_natural_boundary

from .entity_resolution import lookup_stock_candidates, resolve_stock_candidates
from .pipeline import _resolve_clarification_selection
from .planner import plan_general_chat
from .prompts import FINAL_ANSWER_PROMPT
from .sentiment import run_sentiment_on_evidence
from .tool_plan import build_tool_plan


GENERAL_CHAT_CORE_EXTRA_BODY = {"enable_thinking": False}


class GeneralChatAdapter:
    """Adapt the existing general_chat v2 pipeline to Agent Core Runtime."""

    allowed_tools = [
        "current_time",
        "structured_market_data",
        "mx_search",
        "tavily_search",
        "sentiment_ai",
        "advisor",
        "buffett",
    ]
    env_requirements = {
        "structured_market_data": ("MX_APIKEY",),
        "mx_search": ("MX_APIKEY",),
        "tavily_search": ("TAVILY_API_KEY",),
    }

    def __init__(self, history: list | None = None, selected_tools: list[str] | None = None):
        self.history = history or []
        self.selected_tools = selected_tools or []
        self._decision = None
        self._effective_message = ""
        self._resolution = None

    def build_context(self, request: UserRequest) -> dict:
        return {
            "history": compact_history(self.history, max_messages=6, max_chars=3000),
            "user_preferences": "",
            "session_insights": "",
            "stock_context": {},
        }

    def perceive(self, state: AgentState) -> PerceptionResult:
        self._effective_message = _resolve_clarification_selection(state.request.message, self.history)
        decision = plan_general_chat(
            self._effective_message,
            _history_for_planner(self.history),
            selected_tools=state.request.selected_tools or self.selected_tools,
        )
        self._decision = decision
        resolution = (
            resolve_stock_candidates(
                self._effective_message,
                decision,
                candidate_lookup=lookup_stock_candidates,
            )
            if decision.target_type == "single_stock"
            else None
        )
        self._resolution = resolution

        entities = []
        if resolution is not None:
            entities = [
                Entity(
                    type="stock",
                    value=item.code or item.name,
                    code=item.code,
                    name=item.name,
                    confidence=item.confidence,
                    source=item.source,
                )
                for item in resolution.entities
            ]

        missing_fields = list(decision.missing_fields)
        if resolution is not None and resolution.needs_clarification and "stock_code" not in missing_fields:
            missing_fields.append("stock_code")

        return PerceptionResult(
            intent=decision.topic_type,
            target_type=decision.target_type,
            entities=entities,
            confidence=decision.confidence,
            missing_fields=missing_fields,
            reason=decision.reason,
        )

    def plan(self, state: AgentState) -> ExecutionPlan:
        decision = self._decision
        if decision is None:
            self._effective_message = _resolve_clarification_selection(state.request.message, self.history)
            decision = plan_general_chat(
                self._effective_message,
                _history_for_planner(self.history),
                selected_tools=state.request.selected_tools or self.selected_tools,
            )
            self._decision = decision

        resolution = self._resolution
        resolved_entities = list(resolution.entities) if resolution is not None else []
        tool_plan = build_tool_plan(
            decision,
            selected_tools=state.request.selected_tools or self.selected_tools,
            resolved_entities=resolved_entities,
        )
        if resolution is not None:
            tool_plan.gaps.extend(gap for gap in resolution.gaps if gap not in tool_plan.gaps)
            if resolution.needs_clarification:
                tool_plan.needs_clarification = True
                tool_plan.clarification = resolution.clarification

        state.policy.gaps.extend(gap for gap in tool_plan.gaps if gap not in state.policy.gaps)
        if tool_plan.needs_clarification:
            state.policy.needs_clarification = True
            state.policy.clarification = tool_plan.clarification

        steps = [_core_step(step, self._message(state)) for step in tool_plan.steps]
        if tool_plan.needs_sentiment_analysis:
            steps.append(_sentiment_step(steps))
        steps = _normalize_core_steps(steps)

        return ExecutionPlan(goal=self._message(state), steps=steps, confidence=decision.confidence)

    def tool_funcs(self, state: AgentState) -> dict:
        return {
            "current_time": current_time_query,
            "structured_market_data": structured_market_data_query,
            "mx_search": mx_search_query,
            "tavily_search": _latest_tavily_search_query,
            "sentiment_ai": lambda query: run_sentiment_on_evidence(_evidence_query(state, "sentiment")),
            "advisor": lambda query: run_advisor(_evidence_query(state, "advisor"), max_answer_chars=1600),
            "buffett": buffett_query,
        }

    def synthesize(self, state: AgentState) -> Iterator[str]:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=60000)
        messages = [{"role": "system", "content": FINAL_ANSWER_PROMPT}]
        messages.extend(compact_history(self.history, max_messages=6, max_chars=3000))
        messages.append({"role": "system", "content": state.evidence.context_text})
        messages.append({"role": "user", "content": self._message(state)})
        model = create_chat_model(
            streaming=True,
            settings=settings,
            extra_body=GENERAL_CHAT_CORE_EXTRA_BODY,
        )
        for chunk in model.stream(messages):
            content = final_text_from_result(chunk)
            if content:
                yield content

    def _message(self, state: AgentState) -> str:
        return self._effective_message or state.request.message


def _core_step(step, user_message: str) -> ToolStep:
    return ToolStep(
        id=step.tool,
        tool=step.tool,
        input=_step_input(step, user_message),
        reason=step.reason,
        depends_on=list(step.depends_on),
        required=step.required,
    )


def _step_input(step, user_message: str) -> str:
    if step.tool != "structured_market_data":
        return step.input
    base = step.input or user_message
    return f"{base}; question={user_message}" if user_message and "question=" not in base else base


def _sentiment_step(steps: list[ToolStep]) -> ToolStep:
    deps = [
        step.id
        for step in steps
        if step.tool in {"current_time", "mx_search", "tavily_search"}
    ]
    return ToolStep(
        id="sentiment_ai",
        tool="sentiment_ai",
        reason="基于已获取的新闻、公告、研报和行业 evidence 做舆情分析。",
        depends_on=deps,
    )


def _normalize_core_steps(steps: list[ToolStep]) -> list[ToolStep]:
    without_resolver = [step for step in steps if step.tool != "stock_resolver"]
    existing_ids = {step.id for step in without_resolver}
    has_sentiment = "sentiment_ai" in existing_ids
    normalized: list[ToolStep] = []
    for step in without_resolver:
        depends_on = [dependency for dependency in step.depends_on if dependency in existing_ids]
        if step.tool == "advisor" and has_sentiment and "sentiment_ai" not in depends_on:
            depends_on.append("sentiment_ai")
        normalized.append(step.model_copy(update={"depends_on": depends_on}))
    return normalized


def _latest_tavily_search_query(query: str) -> str:
    try:
        return tavily_search_query(query, max_results=5, time_range="month")
    except TypeError:
        return tavily_search_query(query)


def _evidence_query(state: AgentState, mode: str) -> str:
    evidence_text = "\n\n".join(
        f"## {item.tool}\n{truncate_at_natural_boundary(item.output, 1800, '...')}"
        for item in state.execution.tool_results
        if item.status == "ok"
    )
    if mode == "sentiment":
        return (
            f"用户问题: {state.plan.goal or state.request.message}\n\n"
            f"以下是已获取资讯和行业 evidence：\n{evidence_text}\n\n"
            "请仅基于这些 evidence 做舆情分析。"
        )
    return (
        f"用户问题: {state.plan.goal or state.request.message}\n\n"
        f"以下是已获取证据：\n{evidence_text}\n\n"
        "请生成投资参考，包含结论、依据、风险和观察条件。"
    )


def _history_for_planner(history: list) -> list:
    return [item for item in history or [] if not (isinstance(item, dict) and item.get("role") == "system")]
