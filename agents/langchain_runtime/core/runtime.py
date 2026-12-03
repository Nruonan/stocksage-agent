"""Agent Core Runtime orchestration."""

from __future__ import annotations

import queue
import threading
from collections.abc import Generator, Iterator, Mapping
from typing import Any

from agents.langchain_runtime.core.events import runtime_event, to_ndjson_event
from agents.langchain_runtime.core.evidence import build_evidence
from agents.langchain_runtime.core.execution import execute_plan
from agents.langchain_runtime.core.policy import apply_policy
from agents.langchain_runtime.core.slots import slot_label
from agents.langchain_runtime.core.state import (
    AgentState,
    ExecutionPlan,
    MemoryContext,
    PerceptionResult,
    UserRequest,
)
from agents.langchain_runtime.core.synthesis import synthesize_with_adapter



class _ExecutionAborted(Exception):
    """消费方已取消，工具执行线程收到该异常即停手。"""


class AgentRuntime:
    """Orchestrates a domain adapter through the standard runtime stages."""

    def __init__(self, adapter):
        self.adapter = adapter

    def stream(self, request: UserRequest) -> Iterator[dict[str, Any]]:
        state = AgentState(request=request)

        yield self._event(state, "runtime.stage.started", "memory", "正在加载上下文...")
        try:
            context_data = self.adapter.build_context(request)
            state.context = MemoryContext.model_validate(context_data or {})
        except Exception as exc:
            yield self._failed(state, "memory", exc)
            return
        yield self._event(state, "runtime.stage.completed", "memory", "上下文已加载。")

        yield self._event(state, "runtime.stage.started", "perception", "正在解析输入...")
        try:
            state.perception = PerceptionResult.model_validate(self.adapter.perceive(state))
        except Exception as exc:
            yield self._failed(state, "perception", exc)
            return
        yield self._trace(
            state,
            "planner.decision",
            "intent",
            "识别意图",
            {
                "intent": state.perception.intent,
                "target_type": state.perception.target_type,
                "entities": [entity.model_dump() for entity in state.perception.entities],
                "confidence": state.perception.confidence,
            },
        )

        yield self._event(state, "runtime.stage.started", "planning", "正在生成工具计划...")
        try:
            state.plan = ExecutionPlan.model_validate(self.adapter.plan(state))
        except Exception as exc:
            yield self._failed(state, "planning", exc)
            return
        yield self._event(state, "runtime.stage.completed", "planning", "工具计划已生成。")

        yield self._event(state, "runtime.stage.started", "policy", "正在执行策略检查...")
        try:
            allowed_tools = list(getattr(self.adapter, "allowed_tools", []))
            if state.policy.needs_clarification:
                state.policy.allowed_tools = allowed_tools
            else:
                apply_policy(
                    state,
                    allowed_tools=allowed_tools,
                    env_requirements=dict(getattr(self.adapter, "env_requirements", {})),
                )
        except Exception as exc:
            yield self._failed(state, "policy", exc)
            return
        yield self._trace(
            state,
            "policy.gate",
            "policy",
            "策略检查",
            {
                "allowed_tools": state.policy.allowed_tools,
                "blocked_tools": state.policy.blocked_tools,
                "blocked_steps": state.policy.blocked_steps,
                "gaps": state.policy.gaps,
                "needs_clarification": state.policy.needs_clarification,
            },
        )

        if state.policy.needs_clarification:
            clarification = state.policy.clarification
            state.synthesis.final_answer = clarification
            yield self._delta(state, clarification)
            yield self._completion(state)
            return

        yield self._event(state, "runtime.stage.started", "tool_execution", "正在执行工具计划...")
        try:
            tool_funcs = self._tool_funcs(state)
        except Exception as exc:
            yield self._failed(state, "tool_execution", exc)
            return
        executed = yield from self._stream_tool_execution(state, tool_funcs)
        if not executed:
            return

        yield self._event(state, "runtime.stage.started", "evidence", "正在归并证据...")
        try:
            build_evidence(state)
        except Exception as exc:
            yield self._failed(state, "evidence", exc)
            return
        yield self._trace(
            state,
            "evidence.normalized",
            "evidence_merge",
            "证据汇总",
            {
                "sources": [item.source for item in state.evidence.items],
                "items": [
                    {
                        "source": item.source,
                        "slot": item.slot,
                        "slotLabel": slot_label(item.slot),
                        "summary": item.summary,
                        "freshness": item.freshness,
                        "reliability": item.reliability,
                        "asOf": item.as_of,
                    }
                    for item in state.evidence.items
                ],
                "gaps": state.evidence.data_gaps,
            },
        )

        yield self._event(state, "runtime.stage.started", "synthesis", "正在生成综合回答...")
        synthesis_errors: list[Exception] = []
        emitted_synthesis_error = False
        for chunk in synthesize_with_adapter(state, self.adapter, on_error=synthesis_errors.append):
            if synthesis_errors and not emitted_synthesis_error:
                emitted_synthesis_error = True
                yield self._failed(state, "synthesis", synthesis_errors[0])
            state.synthesis.final_answer += chunk
            yield self._delta(state, chunk)
        yield self._completion(state)

    def _tool_funcs(self, state: AgentState) -> dict:
        tool_funcs = self.adapter.tool_funcs(state)
        if tool_funcs is None:
            return {}
        if not isinstance(tool_funcs, Mapping):
            raise TypeError("adapter.tool_funcs(state) must return a mapping")
        return dict(tool_funcs)

    def _stream_tool_execution(
        self, state: AgentState, tool_funcs: dict
    ) -> Generator[dict[str, Any], None, bool]:
        """在线程里跑 execute_plan，把每次工具开始/结束实时转成 trace 事件。

        消费方被取消（GeneratorExit）时置中止标志，worker 在下一次工具事件回调处抛出，
        立即停手，避免断线后仍把剩下的工具（含 LLM 工具）跑完。
        """
        events: queue.Queue = queue.Queue()
        errors: list[Exception] = []
        abort = threading.Event()

        def _on_event(event: dict) -> None:
            if abort.is_set():
                raise _ExecutionAborted
            events.put(event)

        def _worker() -> None:
            try:
                execute_plan(state, tool_funcs, on_event=_on_event)
            except _ExecutionAborted:
                pass
            except Exception as exc:
                errors.append(exc)
            finally:
                events.put(None)

        worker = threading.Thread(target=_worker, daemon=True, name="agent-tool-exec")
        worker.start()
        try:
            while True:
                item = events.get()
                if item is None:
                    break
                yield self._tool_event(state, item)
        finally:
            if worker.is_alive():
                abort.set()
            worker.join(timeout=5)
        if errors:
            yield self._failed(state, "tool_execution", errors[0])
            return False
        yield self._trace(
            state,
            "tool.result",
            "tool_results",
            "工具结果",
            {
                "ok_tools": [result.tool for result in state.execution.tool_results if result.status == "ok"],
                "gap_tools": [result.tool for result in state.execution.tool_results if result.status != "ok"],
                "results": [result.model_dump() for result in state.execution.tool_results],
                "summary": _tool_execution_summary(state),
                "tool_events": _tool_execution_events(state),
            },
        )
        return True

    def _tool_event(self, state: AgentState, item: dict[str, Any]) -> dict[str, Any]:
        """把 execution 回调的原始事件转成 NDJSON trace 事件（stage 即事件名）。"""
        name = str(item.get("name") or "tool_call_started")
        return self._trace(state, name, name, _tool_event_content(item), item)
    def _event(
        self,
        state: AgentState,
        name: str,
        stage: str,
        content: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event = runtime_event(name, stage=stage, content=content, payload=payload)
        state.events.append(event)
        return to_ndjson_event(event)

    def _trace(
        self,
        state: AgentState,
        name: str,
        stage: str,
        content: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self._event(state, name, stage, content, payload)

    def _delta(self, state: AgentState, content: str) -> dict[str, Any]:
        return self._event(state, "synthesis.delta", "", content)

    def _failed(self, state: AgentState, stage: str, exc: Exception) -> dict[str, Any]:
        state.execution.errors.append(str(exc))
        return self._event(
            state,
            "runtime.stage.failed",
            stage,
            f"{stage} 阶段失败",
            {"stage": stage, "error": str(exc), "error_type": type(exc).__name__},
        )

    def _completion(self, state: AgentState) -> dict[str, Any]:
        return self._event(
            state,
            "synthesis.completed",
            "llm_done",
            "",
            {"operation": "agent.core", "answer_length": len(state.synthesis.final_answer)},
        )


def _tool_event_content(item: dict[str, Any]) -> str:
    """工具事件的一句话描述，给 trace 卡片直接展示。"""
    tool = item.get("tool") or "工具"
    name = item.get("name")
    if name == "tool_call_started":
        return f"正在执行 {tool}…"
    if name == "tool_call_completed":
        return f"{tool} 完成（{item.get('duration_ms', 0)}ms）"
    if name == "tool_call_failed":
        return f"{tool} 失败: {item.get('error') or '未知错误'}"
    if name == "tool_call_retried":
        return f"{tool} 第 {item.get('attempt', 1)} 次重试"
    return f"{tool} 已降级到备用工具 {item.get('fallback_from_tool') or ''}".strip()

def _tool_execution_summary(state: AgentState) -> dict[str, int]:
    results = state.execution.tool_results
    return {
        "total_tools": len(results),
        "ok_tools": sum(1 for result in results if result.status == "ok"),
        "error_tools": sum(1 for result in results if result.status == "error"),
        "skipped_tools": sum(1 for result in results if result.status == "skipped"),
        "fallback_tools": sum(1 for result in results if result.metadata.get("fallback_from")),
        "retry_count": sum(int(result.metadata.get("retry_count") or 0) for result in results),
        "duration_ms": state.execution.duration_ms,
    }


def _tool_execution_events(state: AgentState) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for result in state.execution.tool_results:
        base = {
            "step_id": result.step_id,
            "tool": result.tool,
            "status": result.status,
            "duration_ms": result.duration_ms,
        }
        events.append({"name": "tool_call_started", **base})
        retry_count = int(result.metadata.get("retry_count") or 0)
        for attempt in range(retry_count):
            events.append({"name": "tool_call_retried", **base, "attempt": attempt + 1})
        if result.metadata.get("fallback_from"):
            events.append(
                {
                    "name": "tool_call_fallback",
                    **base,
                    "fallback_from": result.metadata.get("fallback_from"),
                    "fallback_from_tool": result.metadata.get("fallback_from_tool"),
                    "fallback_reason": result.metadata.get("fallback_reason", ""),
                }
            )
        if result.status == "ok":
            events.append({"name": "tool_call_completed", **base})
        else:
            events.append({"name": "tool_call_failed", **base, "error": result.error})
    return events
