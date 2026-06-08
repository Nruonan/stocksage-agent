"""Dependency-aware tool execution for the Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from time import perf_counter

from agents.langchain_runtime.core.state import AgentState, ToolExecutionResult, ToolStep


ToolFunc = Callable[[str], str]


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
) -> list[ToolExecutionResult]:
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
                    indexed_results[index] = _skip_step_failed_dependencies(step, failed_deps)
                else:
                    steps_to_execute.append((index, step))

            if len(steps_to_execute) == 1:
                index, step = steps_to_execute[0]
                indexed_results[index] = _execute_step(step, tool_funcs)
            elif steps_to_execute:
                max_workers = max(1, min(len(steps_to_execute), max_parallel_tools))
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = [executor.submit(_execute_step, step, tool_funcs) for _, step in steps_to_execute]
                    for (index, _), future in zip(steps_to_execute, futures, strict=True):
                        indexed_results[index] = future.result()

            batch_results = [indexed_results[index] for index in range(len(batch))]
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


def _execute_step(step: ToolStep, tool_funcs: dict[str, ToolFunc]) -> ToolExecutionResult:
    started_at = datetime.now(timezone.utc).isoformat()
    started = perf_counter()
    tool_func = tool_funcs.get(step.tool)

    if tool_func is None:
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            status="skipped",
            error=f"工具 {step.tool} 不可用",
            started_at=started_at,
            duration_ms=_elapsed_ms(started),
        )

    try:
        output = tool_func(step.input)
    except Exception as exc:
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            output=f"{step.tool} 查询失败: {exc}",
            status="error",
            error=str(exc),
            started_at=started_at,
            duration_ms=_elapsed_ms(started),
        )

    return ToolExecutionResult(
        step_id=step.id,
        tool=step.tool,
        input=step.input,
        output=output,
        status="ok",
        started_at=started_at,
        duration_ms=_elapsed_ms(started),
    )


def _skip_step_failed_dependencies(step: ToolStep, failed_deps: list[str]) -> ToolExecutionResult:
    started_at = datetime.now(timezone.utc).isoformat()
    started = perf_counter()
    return ToolExecutionResult(
        step_id=step.id,
        tool=step.tool,
        input=step.input,
        status="skipped",
        error=f"依赖步骤失败: {', '.join(failed_deps)}",
        started_at=started_at,
        duration_ms=_elapsed_ms(started),
    )


def _elapsed_ms(started: float) -> int:
    return max(0, int((perf_counter() - started) * 1000))
