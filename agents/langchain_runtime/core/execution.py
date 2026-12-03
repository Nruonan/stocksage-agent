"""Dependency-aware tool execution for the Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from time import perf_counter

from agents.langchain_runtime.core.state import AgentState, ToolExecutionResult, ToolStep
from agents.langchain_runtime.core.tool_params import validate_tool_input
from agents.langchain_runtime.core.tool_result import normalize_tool_result
from agents.langchain_runtime.tool_registry import all_tool_descriptors

ToolEventHandler = Callable[[dict], None]

ToolFunc = Callable[[str], str]
_RETRYABLE_TOOLS = {"tavily_search", "mx_search", "structured_market_data"}
_MAX_RETRIES = 1
# 复用有界线程池：批量并行与单个工具调用都不再每次新建池，超时后孤儿线程也有上限
_BATCH_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agent-batch")
_TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="agent-tool")


def build_tool_batches(steps: list[ToolStep]) -> list[list[ToolStep]]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for step in steps:
        if step.id in seen and step.id not in duplicates:
            duplicates.append(step.id)
        seen.add(step.id)
    if duplicates:
        raise ValueError(f"重复工具步骤 id: {', '.join(duplicates)}")

    batches: list[list[ToolStep]] = []
    completed: set[str] = set()
    remaining = list(steps)

    while remaining:
        batch = [step for step in remaining if all(dependency in completed for dependency in step.depends_on)]
        if not batch:
            raise ValueError("工具计划存在无法满足的依赖")

        batches.append(batch)
        completed.update(step.id for step in batch)
        batch_ids = {step.id for step in batch}
        remaining = [step for step in remaining if step.id not in batch_ids]

    return batches


def execute_plan(
    state: AgentState,
    tool_funcs: dict[str, ToolFunc],
    max_parallel_tools: int = 4,
    on_event: ToolEventHandler | None = None,
) -> list[ToolExecutionResult]:
    """按依赖分批执行工具；`on_event` 收到每一次工具开始/结束的实时事件。"""
    started = perf_counter()
    try:
        try:
            batches = build_tool_batches(state.plan.steps)
        except ValueError as exc:
            state.execution.errors.append(str(exc))
            raise

        state.execution.tool_batches = batches

        results: list[ToolExecutionResult] = []
        failed_step_ids: set[str] = set()
        for batch in batches:
            indexed_results: dict[int, ToolExecutionResult] = {}
            steps_to_execute: list[tuple[int, ToolStep]] = []
            for index, step in enumerate(batch):
                failed_deps = [dependency for dependency in step.depends_on if dependency in failed_step_ids]
                if failed_deps:
                    skipped = _skip_step_failed_dependencies(step, failed_deps)
                    indexed_results[index] = skipped
                    _emit_started(on_event, step)
                    _emit_result(on_event, skipped)
                else:
                    steps_to_execute.append((index, step))

            if len(steps_to_execute) == 1:
                index, step = steps_to_execute[0]
                indexed_results[index] = _run_step(step, tool_funcs, on_event)
            elif steps_to_execute:
                futures = [
                    (index, _BATCH_EXECUTOR.submit(_run_step, step, tool_funcs, on_event))
                    for index, step in steps_to_execute
                ]
                for index, future in futures:
                    indexed_results[index] = future.result()

            batch_results = [indexed_results[index] for index in range(len(batch))]
            batch_results.extend(_execute_fallbacks(batch_results, tool_funcs, on_event))
            results.extend(batch_results)
            state.execution.tool_results = list(results)
            failed_step_ids.update(result.step_id for result in batch_results if result.status != "ok")

        state.execution.tool_results = results
        for result in results:
            if result.status in {"error", "skipped"}:
                message = result.error or result.output
                if message:
                    state.execution.errors.append(message)
        return results
    finally:
        state.execution.duration_ms = _elapsed_ms(started)


def _run_step(
    step: ToolStep,
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None = None,
) -> ToolExecutionResult:
    """执行单个工具步骤，并在开始/结束各推一次事件。"""
    _emit_started(on_event, step)
    result = _execute_step(step, tool_funcs)
    _emit_result(on_event, result)
    return result


def _emit_started(on_event: ToolEventHandler | None, step: ToolStep) -> None:
    _emit(
        on_event,
        {
            "name": "tool_call_started",
            "step_id": step.id,
            "tool": step.tool,
            "input": step.input,
            "reason": step.reason,
            "required": step.required,
        },
    )


def _emit_result(on_event: ToolEventHandler | None, result: ToolExecutionResult) -> None:
    base = {
        "step_id": result.step_id,
        "tool": result.tool,
        "status": result.status,
        "duration_ms": result.duration_ms,
    }
    retry_count = int(result.metadata.get("retry_count") or 0)
    for attempt in range(retry_count):
        _emit(on_event, {"name": "tool_call_retried", **base, "attempt": attempt + 1})
    if result.metadata.get("fallback_from"):
        _emit(
            on_event,
            {
                "name": "tool_call_fallback",
                **base,
                "fallback_from": result.metadata.get("fallback_from"),
                "fallback_from_tool": result.metadata.get("fallback_from_tool"),
            },
        )
    if result.status == "ok":
        _emit(on_event, {"name": "tool_call_completed", **base})
    else:
        _emit(on_event, {"name": "tool_call_failed", **base, "error": result.error})


def _emit(on_event: ToolEventHandler | None, event: dict) -> None:
    if on_event is None:
        return
    on_event(event)


def _execute_step(step: ToolStep, tool_funcs: dict[str, ToolFunc]) -> ToolExecutionResult:
    started_at = datetime.now(timezone.utc).isoformat()
    started = perf_counter()
    tool_func = tool_funcs.get(step.tool)
    metadata = _step_metadata(step)

    if tool_func is None:
        error = f"工具 {step.tool} 不可用"
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            status="skipped",
            error=error,
            started_at=started_at,
            duration_ms=_elapsed_ms(started),
            metadata=_with_tool_result(
                metadata,
                tool=step.tool,
                status="skipped",
                input_text=step.input,
                output="",
                error=error,
            ),
        )

    validation = validate_tool_input(step.tool, step.input)
    metadata.update(validation.metadata)
    if validation.error:
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            status="skipped",
            error=validation.error,
            started_at=started_at,
            duration_ms=_elapsed_ms(started),
            metadata=_with_tool_result(
                metadata,
                tool=step.tool,
                status="skipped",
                input_text=step.input,
                output="",
                error=validation.error,
            ),
        )

    max_retries = _max_retries_for_tool(step.tool)
    retry_count = 0
    last_error = ""
    for attempt in range(max_retries + 1):
        try:
            output = _call_tool_with_timeout(tool_func, validation.input, step.timeout_seconds)
        except TimeoutError as exc:
            error = f"工具 {step.tool} 调用超时：{exc}"
            metadata.update({"retry_count": retry_count, "last_error": error, "timeout": True})
            return ToolExecutionResult(
                step_id=step.id,
                tool=step.tool,
                input=validation.input,
                output=f"{step.tool} 查询失败: {error}",
                status="error",
                error=error,
                started_at=started_at,
                duration_ms=_elapsed_ms(started),
                metadata=_with_tool_result(
                    metadata,
                    tool=step.tool,
                    status="error",
                    input_text=validation.input,
                    output=f"{step.tool} 查询失败: {error}",
                    error=error,
                ),
            )
        except Exception as exc:
            last_error = str(exc)
            if attempt < max_retries and _is_retryable_error(last_error):
                retry_count += 1
                continue
            metadata.update({"retry_count": retry_count, "last_error": last_error})
            fallback_tools = _fallback_tools_for_step(step, tool_funcs)
            if fallback_tools:
                metadata["fallback_tools"] = list(fallback_tools)
            return ToolExecutionResult(
                step_id=step.id,
                tool=step.tool,
                input=validation.input,
                output=f"{step.tool} 查询失败: {exc}",
                status="error",
                error=str(exc),
                started_at=started_at,
                duration_ms=_elapsed_ms(started),
                metadata=_with_tool_result(
                    metadata,
                    tool=step.tool,
                    status="error",
                    input_text=validation.input,
                    output=f"{step.tool} 查询失败: {exc}",
                    error=str(exc),
                ),
            )

        normalized = normalize_tool_result(
            tool=step.tool,
            status="ok",
            input_text=validation.input,
            output=output,
            error="",
            metadata=metadata,
        )
        if not normalized.success:
            last_error = normalized.error or normalized.summary
            if attempt < max_retries and _is_retryable_error(last_error):
                retry_count += 1
                continue
            metadata.update({"retry_count": retry_count, "last_error": last_error})
            fallback_tools = _fallback_tools_for_step(step, tool_funcs)
            if fallback_tools:
                metadata["fallback_tools"] = list(fallback_tools)
            return ToolExecutionResult(
                step_id=step.id,
                tool=step.tool,
                input=validation.input,
                output=output,
                status="error",
                error=last_error,
                started_at=started_at,
                duration_ms=_elapsed_ms(started),
                metadata=_with_tool_result(
                    metadata,
                    tool=step.tool,
                    status="error",
                    input_text=validation.input,
                    output=output,
                    error=last_error,
                ),
            )

        metadata.update({"retry_count": retry_count})
        if last_error:
            metadata["last_error"] = last_error
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=validation.input,
            output=output,
            status="ok",
            started_at=started_at,
            duration_ms=_elapsed_ms(started),
            metadata=_with_tool_result(
                metadata,
                tool=step.tool,
                status="ok",
                input_text=validation.input,
                output=output,
                error="",
            ),
        )
    raise RuntimeError("unreachable tool execution state")


def _execute_fallbacks(
    batch_results: list[ToolExecutionResult],
    tool_funcs: dict[str, ToolFunc],
    on_event: ToolEventHandler | None = None,
) -> list[ToolExecutionResult]:
    fallback_results: list[ToolExecutionResult] = []
    for result in batch_results:
        fallback_tools = result.metadata.get("fallback_tools") or []
        if result.status == "ok" or not fallback_tools:
            continue
        for fallback_tool in fallback_tools:
            fallback_step = ToolStep(
                id=f"{result.step_id}__fallback_{fallback_tool}",
                tool=fallback_tool,
                input=result.input,
                reason=f"{result.tool} 失败后的受限 fallback",
                required=False,
                timeout_seconds=30,
            )
            _emit_started(on_event, fallback_step)
            fallback_result = _execute_step(fallback_step, tool_funcs)
            fallback_result.metadata.update(
                {
                    "fallback_from": result.step_id,
                    "fallback_from_tool": result.tool,
                    "fallback_reason": result.error,
                }
            )
            fallback_result.metadata = _refresh_tool_result_metadata(fallback_result)
            _emit_result(on_event, fallback_result)
            fallback_results.append(fallback_result)
            break
    return fallback_results


def _skip_step_failed_dependencies(step: ToolStep, failed_deps: list[str]) -> ToolExecutionResult:
    started_at = datetime.now(timezone.utc).isoformat()
    started = perf_counter()
    error = f"依赖步骤失败: {', '.join(failed_deps)}"
    metadata = _step_metadata(step)
    return ToolExecutionResult(
        step_id=step.id,
        tool=step.tool,
        input=step.input,
        status="skipped",
        error=error,
        started_at=started_at,
        duration_ms=_elapsed_ms(started),
        metadata=_with_tool_result(
            metadata,
            tool=step.tool,
            status="skipped",
            input_text=step.input,
            output="",
            error=error,
        ),
    )


def _step_metadata(step: ToolStep) -> dict:
    return {
        "reason": step.reason,
        "depends_on": list(step.depends_on),
        "required": step.required,
        "timeout_seconds": step.timeout_seconds,
    }


def _with_tool_result(
    metadata: dict,
    *,
    tool: str,
    status: str,
    input_text: str,
    output: str,
    error: str,
) -> dict:
    result_metadata = dict(metadata)
    result_metadata["tool_result"] = normalize_tool_result(
        tool=tool,
        status=status,
        input_text=input_text,
        output=output,
        error=error,
        metadata=metadata,
    ).model_dump()
    return result_metadata


def _refresh_tool_result_metadata(result: ToolExecutionResult) -> dict:
    metadata = dict(result.metadata)
    metadata.pop("tool_result", None)
    return _with_tool_result(
        metadata,
        tool=result.tool,
        status=result.status,
        input_text=result.input,
        output=result.output,
        error=result.error,
    )


def _call_tool_with_timeout(tool_func: ToolFunc, query: str, timeout_seconds: int) -> str:
    future = _TOOL_EXECUTOR.submit(tool_func, query)
    try:
        return future.result(timeout=timeout_seconds)
    except TimeoutError:
        future.cancel()
        raise TimeoutError(f"工具调用超时：超过 {timeout_seconds} 秒")


def _max_retries_for_tool(tool: str) -> int:
    return _MAX_RETRIES if tool in _RETRYABLE_TOOLS else 0


def _fallback_tools_for_step(step: ToolStep, tool_funcs: dict[str, ToolFunc]) -> tuple[str, ...]:
    descriptor = _tool_descriptor_by_name().get(step.tool)
    if descriptor is None:
        return ()
    return tuple(name for name in descriptor.fallback_tools if name in tool_funcs)


def _tool_descriptor_by_name() -> dict:
    return {descriptor.name: descriptor for descriptor in all_tool_descriptors()}


def _is_retryable_error(error: str) -> bool:
    text = (error or "").lower()
    retryable_keywords = ("timeout", "timed out", "network", "connection", "429", "500", "502", "503", "504")
    non_retryable_keywords = ("未配置", "缺少配置", "股票代码", "参数", "不能为空", "不支持 target_type")
    return any(keyword in text for keyword in retryable_keywords) and not any(
        keyword.lower() in text for keyword in non_retryable_keywords
    )


def _elapsed_ms(started: float) -> int:
    return max(0, int((perf_counter() - started) * 1000))
