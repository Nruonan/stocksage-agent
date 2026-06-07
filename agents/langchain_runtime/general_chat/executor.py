"""Deterministic tool execution for the general chat pipeline."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from agents.text_truncation import truncate_at_natural_boundary

from .evidence import ToolExecutionResult
from .tool_plan import ToolPlanResult, ToolStep


ToolFunc = Callable[[str], str]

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


def execute_tool_plan(
    plan: ToolPlanResult,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
) -> list[ToolExecutionResult]:
    results: list[ToolExecutionResult] = []

    for step in plan.steps:
        if step.tool in {"current_time", "stock_resolver"}:
            results.append(_execute_step(step, user_message, tool_funcs, results))

    parallel_steps = [
        step for step in plan.steps if step.tool in {"structured_market_data", "structured_stock_data", "mx_data", "mx_search", "tavily_search"}
    ]
    if parallel_steps:
        max_workers = max(1, min(len(parallel_steps), 3))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_execute_step, step, user_message, tool_funcs, results): step.tool
                for step in parallel_steps
            }
            for future in as_completed(futures):
                results.append(future.result())

    if plan.needs_sentiment_analysis:
        results.append(
            _execute_step(
                ToolStep(
                    tool="sentiment_ai",
                    reason="基于已获取的新闻、公告、研报和行业 evidence 做舆情分析。",
                ),
                user_message,
                tool_funcs,
                results,
            )
        )

    for step in plan.steps:
        if step.tool in {"advisor", "buffett"}:
            results.append(_execute_step(step, user_message, tool_funcs, results))

    return results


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
            output=func(query),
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
