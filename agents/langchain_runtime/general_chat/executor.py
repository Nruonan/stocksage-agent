"""Deterministic tool execution for the general chat pipeline."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutureTimeoutError
from time import perf_counter
from typing import Callable
from agents.text_truncation import truncate_at_natural_boundary

from .evidence import ToolExecutionResult
from .tool_plan import ToolPlanResult, ToolStep


ToolFunc = Callable[[str], str]
ToolEventHandler = Callable[[dict], None]
CATEGORY_BY_TOOL = {
    "current_time": "time",
    "stock_resolver": "entity",
    "structured_market_data": "structured_market_data",
    "structured_stock_data": "structured_stock_data",
    "mx_data": "market_data",
    "mx_search": "sentiment",
    "tavily_search": "web_search",
    "sentiment_ai": "sentiment_analysis",
    "advisor": "advisor",
    "buffett": "value_investing",
}


# 工具调用专用有界线程池，避免每次调用新建线程；LLM 类工具给更长超时
_TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="gc-tool")
_LLM_TOOL_TIMEOUT = 200
_DEFAULT_TOOL_TIMEOUT = 45


def _call_tool_with_timeout(func: ToolFunc, query: str, tool: str) -> str:
    timeout = _LLM_TOOL_TIMEOUT if tool in {"advisor", "buffett", "sentiment_ai"} else _DEFAULT_TOOL_TIMEOUT
    future = _TOOL_EXECUTOR.submit(func, query)
    try:
        return future.result(timeout=timeout)
    except FutureTimeoutError:
        future.cancel()
        raise TimeoutError(f"工具 {tool} 调用超时：超过 {timeout} 秒")

def execute_tool_plan(
    plan: ToolPlanResult,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None = None,
) -> list[ToolExecutionResult]:
    """按计划的阶段顺序执行工具；`on_event` 收到每次工具开始/结束的实时事件。"""
    results: list[ToolExecutionResult] = []

    for step in plan.steps:
        if step.tool in {"current_time", "stock_resolver"}:
            results.append(_run_step(step, user_message, tool_funcs, results, on_event))

    parallel_steps = [
        step for step in plan.steps if step.tool in {"structured_market_data", "structured_stock_data", "mx_data", "mx_search", "tavily_search"}
    ]
    if parallel_steps:
        max_workers = max(1, min(len(parallel_steps), 3))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_run_step, step, user_message, tool_funcs, results, on_event): step.tool
                for step in parallel_steps
            }
            for future in as_completed(futures):
                results.append(future.result())

    if plan.needs_sentiment_analysis:
        results.append(
            _run_step(
                ToolStep(
                    tool="sentiment_ai",
                    reason="基于已获取的新闻、公告、研报和行业 evidence 做舆情分析。",
                ),
                user_message,
                tool_funcs,
                results,
                on_event,
            )
        )

    for step in plan.steps:
        if step.tool in {"advisor", "buffett"}:
            results.append(_run_step(step, user_message, tool_funcs, results, on_event))

    return results


def _run_step(
    step: ToolStep,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    previous_results: list[ToolExecutionResult],
    on_event: ToolEventHandler | None = None,
) -> ToolExecutionResult:
    """执行单个步骤，并在开始/结束各推一次事件。"""
    _emit(on_event, {"name": "tool_call_started", "tool": step.tool, "reason": step.reason})
    started = perf_counter()
    result = _execute_step(step, user_message, tool_funcs, previous_results)
    _emit(
        on_event,
        {
            "name": "tool_call_completed" if result.status == "ok" else "tool_call_failed",
            "tool": step.tool,
            "status": result.status,
            "error": result.error,
            "duration_ms": max(0, int((perf_counter() - started) * 1000)),
        },
    )
    return result


def _emit(on_event: ToolEventHandler | None, event: dict) -> None:
    if on_event is not None:
        on_event(event)


def _execute_step(
    step: ToolStep,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    previous_results: list[ToolExecutionResult],
) -> ToolExecutionResult:
    if step.tool == "stock_resolver":
        return ToolExecutionResult(
            tool=step.tool,
            input=step.input,
            output=f"已识别股票: {step.input}",
            category=CATEGORY_BY_TOOL[step.tool],
        )

    func = tool_funcs.get(step.tool)
    if func is None:
        return ToolExecutionResult(
            tool=step.tool,
            input=step.input,
            output=f"错误：工具 {step.tool} 不可用。",
            category=CATEGORY_BY_TOOL.get(step.tool, "general"),
            status="error",
        )

    query = _build_query(step, user_message, previous_results)
    try:
        return ToolExecutionResult(
            tool=step.tool,
            input=query,
            output=_call_tool_with_timeout(func, query, step.tool),
            category=CATEGORY_BY_TOOL.get(step.tool, "general"),
        )
    except Exception as exc:
        return ToolExecutionResult(
            tool=step.tool,
            input=query,
            output=f"{step.tool} 查询失败: {exc}",
            category=CATEGORY_BY_TOOL.get(step.tool, "general"),
            status="error",
            error=str(exc),
        )


def _build_query(step: ToolStep, user_message: str, previous_results: list[ToolExecutionResult]) -> str:
    if step.tool == "current_time":
        return ""
    if step.tool == "structured_market_data":
        base = step.input or user_message
        return f"{base}; question={user_message}" if user_message and "question=" not in base else base
    if step.tool == "advisor":
        evidence_text = "\n\n".join(
            f"## {item.tool}\n{truncate_at_natural_boundary(item.output, 1800, '...')}"
            for item in previous_results
            if item.tool in {
                "structured_market_data",
                "structured_stock_data",
                "mx_data",
                "mx_search",
                "tavily_search",
                "current_time",
                "sentiment_ai",
            }
        )
        return f"用户问题: {user_message}\n\n以下是已获取证据：\n{evidence_text}\n\n请生成投资参考，包含结论、依据、风险和观察条件。"
    if step.tool == "sentiment_ai":
        evidence_text = "\n\n".join(
            f"## {item.tool}\n{truncate_at_natural_boundary(item.output, 1800, '...')}"
            for item in previous_results
            if item.tool in {"mx_search", "tavily_search", "current_time"}
        )
        return f"用户问题: {user_message}\n\n以下是已获取资讯和行业 evidence：\n{evidence_text}\n\n请仅基于这些 evidence 做舆情分析。"
    return step.input or user_message
