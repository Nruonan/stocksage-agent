"""Reflection helpers for bounded Agent Core Runtime recovery."""

from __future__ import annotations

from agents.langchain_runtime.core.state import AgentState, ToolStep


def build_gap_recovery_plan(
    state: AgentState,
    *,
    recovery_tool: str = "tavily_search",
    max_attempts: int = 1,
) -> list[ToolStep]:
    """Build one bounded recovery step for evidence gaps."""
    if state.reflection.recovery_attempts >= max_attempts:
        return []

    gaps = _collect_unique_gaps(state)
    if not gaps:
        return []

    state.reflection.recovery_attempts += 1
    step = ToolStep(
        id=_next_recovery_step_id(state),
        tool=recovery_tool,
        input=_format_recovery_input(state.request.message, gaps[:5]),
        reason="对 evidence 缺口做一次有限补查。",
        required=False,
    )
    state.reflection.gap_recovery_actions.append(step)
    return [step]


def _next_recovery_step_id(state: AgentState) -> str:
    used_ids = {step.id for step in state.plan.steps}
    used_ids.update(step.id for step in state.reflection.gap_recovery_actions)

    index = 1
    while f"gap_recovery_{index}" in used_ids:
        index += 1
    return f"gap_recovery_{index}"


def _collect_unique_gaps(state: AgentState) -> list[str]:
    gaps: list[str] = []
    gaps.extend(state.evidence.data_gaps)
    for item in state.evidence.items:
        gaps.extend(item.gaps)

    result: list[str] = []
    seen: set[str] = set()
    for gap in gaps:
        normalized = gap.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _format_recovery_input(user_message: str, gaps: list[str]) -> str:
    lines = [
        f"用户问题: {user_message}",
        "Evidence 缺口:",
    ]
    lines.extend(f"- {gap}" for gap in gaps)
    return "\n".join(lines)
