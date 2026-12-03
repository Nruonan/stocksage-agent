"""Deterministic tool execution for the general chat pipeline."""

from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutureTimeoutError
from time import perf_counter
from typing import Callable

from agents.langchain_runtime.core.slots import slot_for_tool, slot_label
from agents.text_truncation import truncate_at_natural_boundary

from .evidence import ToolExecutionResult
from .scoring_context import build_scoring_context
from .sufficiency import evidence_is_sufficient, satisfied_slots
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


logger = logging.getLogger(__name__)

# 工具调用专用有界线程池，避免每次调用新建线程；LLM 类工具给更长超时。
# 超时后线程无法被回收（cancel 对已开始的调用无效），池容量必须远大于并发上限，
# 否则慢调用会把 worker 占满，后续所有步骤一起超时。
_TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=32, thread_name_prefix="gc-tool")
# 同时在等的调用数上限；超时即释放，统计的是"被等待的调用"而非"仍在跑的线程"
_TOOL_CONCURRENCY = threading.BoundedSemaphore(8)
_TOOL_QUEUE_TIMEOUT = 30
_LLM_TOOL_TIMEOUT = 200
_DEFAULT_TOOL_TIMEOUT = 45
# #54：if_ok 惰性段最多执行的步数，与 tool_plan.MAX_IF_OK_SLOTS 对齐
MAX_LAZY_STEPS = 2

# #26：失败时给出替代路径，避免最终回答只剩"无法获取数据"
TOOL_FALLBACK_HINTS: dict[str, str] = {
    "structured_market_data": "行情接口受限，已尝试备用源；如需精确数值请稍后重试，或提供 6 位股票代码重试。",
    "structured_stock_data": "结构化数据接口受限，可改用妙想行情兜底，或稍后重试。",
    "mx_data": "妙想行情接口受限，若降级到过期快照请在回答中注明数据时点。",
    "mx_search": "A 股资讯接口受限，已改用公开网页检索补充。",
    "tavily_search": "联网检索未返回，回答仅基于 A 股数据源。",
    "sentiment_ai": "舆情分析不可用，改为直接引用原始资讯证据。",
    "advisor": "投资参考生成失败，可基于已有证据自行判断，或稍后重试。",
    "buffett": "巴菲特评估不可用，请确认已启用该工具且提供 6 位 A 股代码。",
}


def _call_tool_with_timeout(func: ToolFunc, query: str, tool: str) -> str:
    """提交工具调用并限时等待。

    并发额度在超时时立即释放：已开始的调用拿不回来，但不必让它继续占住
    "被等待"的名额，否则单点慢调用会拖垮整轮（缺陷：超时后共享池饥饿）。
    """
    timeout = _LLM_TOOL_TIMEOUT if tool in {"advisor", "buffett", "sentiment_ai"} else _DEFAULT_TOOL_TIMEOUT
    if not _TOOL_CONCURRENCY.acquire(timeout=_TOOL_QUEUE_TIMEOUT):
        raise TimeoutError(f"工具 {tool} 排队超时：并发已满且等待超过 {_TOOL_QUEUE_TIMEOUT} 秒")
    try:
        future = _TOOL_EXECUTOR.submit(func, query)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError:
            future.cancel()  # 仅对尚未开始的任务有效，已开始的会自行跑完并丢弃结果
            logger.warning(
                "工具调用超时: tool=%s timeout=%ss queued=%s",
                tool,
                timeout,
                _pool_depth(),
            )
            raise TimeoutError(f"工具 {tool} 调用超时：超过 {timeout} 秒")
    finally:
        _TOOL_CONCURRENCY.release()


def _pool_depth() -> int:
    """线程池排队数；取不到返回 -1（仅用于日志定位）。"""
    try:
        return _TOOL_EXECUTOR._work_queue.qsize()  # noqa: SLF001 — 标准库无公开接口
    except Exception:
        return -1

def execute_tool_plan(
    plan: ToolPlanResult,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None = None,
) -> list[ToolExecutionResult]:
    """先跑 must 批（保持并行），再按充分性判定惰性执行 if_ok 步骤。"""
    results = _run_must_batch(plan, user_message, tool_funcs, on_event)
    results.extend(_run_lazy_steps(plan, user_message, tool_funcs, on_event, results))
    return results


def _run_must_batch(
    plan: ToolPlanResult,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None,
) -> list[ToolExecutionResult]:
    """must 段：时点/实体前置，数据类并行，衍生类收尾。结构保持不变。"""
    results: list[ToolExecutionResult] = []

    for step in plan.steps:
        if step.tool in {"current_time", "stock_resolver"}:
            results.append(_run_step(step, user_message, tool_funcs, results, on_event))

    parallel_steps = [
        step
        for step in plan.steps
        if step.tool in {"structured_market_data", "structured_stock_data", "mx_data", "mx_search", "tavily_search"}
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


def _run_lazy_steps(
    plan: ToolPlanResult,
    user_message: str,
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None,
    results: list[ToolExecutionResult],
) -> list[ToolExecutionResult]:
    """if_ok 段：已满足的槽位直接跳过，剩余按预算串行执行（最多 MAX_LAZY_STEPS 个）。"""
    lazy_steps = list(plan.lazy_steps)
    if plan.lazy_needs_sentiment_analysis:
        lazy_steps.append(
            ToolStep(tool="sentiment_ai", reason="舆情槽位为 if_ok，must 证据不足时补做舆情分析。")
        )
    if not lazy_steps:
        return []

    if os.getenv("GENERAL_CHAT_LAZY_TOOLS", "1").strip() == "0":
        executed: list[ToolExecutionResult] = []
        for step in lazy_steps:
            executed.append(_run_step(step, user_message, tool_funcs, [*results, *executed], on_event))
        return executed

    done = satisfied_slots(results)
    sufficient = evidence_is_sufficient(results)
    executed: list[ToolExecutionResult] = []
    budget = MAX_LAZY_STEPS
    for step in lazy_steps:
        slot = slot_for_tool(step.tool)
        if slot and slot in done:
            _emit_skip(on_event, step, f"{slot_label(slot)}已由 must 证据满足")
            continue
        # 行情与财务已到手时，资讯/联网类 if_ok 步骤不再补做
        if sufficient and slot in {"sentiment", "web"}:
            _emit_skip(on_event, step, "行情与财务证据已足够回答，跳过资讯补查")
            continue
        if budget <= 0:
            _emit_skip(on_event, step, "惰性预算已用尽")
            continue
        budget -= 1
        executed.append(_run_step(step, user_message, tool_funcs, [*results, *executed], on_event))
    return executed


def _emit_skip(on_event: ToolEventHandler | None, step: ToolStep, reason: str) -> None:
    _emit(
        on_event,
        {
            "name": "tool_call_skipped",
            "tool": step.tool,
            "slot": slot_for_tool(step.tool),
            "reason": reason,
        },
    )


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
            error=f"tool_not_available:{step.tool}",
            hint=TOOL_FALLBACK_HINTS.get(step.tool, ""),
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
            hint=TOOL_FALLBACK_HINTS.get(step.tool, ""),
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
        scoring = build_scoring_context(previous_results)
        scoring_block = f"\n\n{scoring}\n" if scoring else ""
        return (
            f"用户问题: {user_message}\n"
            f"{scoring_block}"
            f"\n以下是已获取证据：\n{evidence_text}\n\n"
            "请生成投资参考，包含结论、依据、风险和观察条件。"
            "若确定性结论块给出评分或目标价，必须引用且不得与其冲突。"
        )
    if step.tool == "sentiment_ai":
        evidence_text = "\n\n".join(
            f"## {item.tool}\n{truncate_at_natural_boundary(item.output, 1800, '...')}"
            for item in previous_results
            if item.tool in {"mx_search", "tavily_search", "current_time"}
        )
        return f"用户问题: {user_message}\n\n以下是已获取资讯和行业 evidence：\n{evidence_text}\n\n请仅基于这些 evidence 做舆情分析。"
    return step.input or user_message
