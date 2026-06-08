"""Policy gate for Agent Core Runtime execution plans."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from agents.langchain_runtime.core.state import AgentState, PolicyDecision, ToolStep


def apply_policy(
    state: AgentState,
    *,
    allowed_tools: Iterable[str],
    env_requirements: Mapping[str, Iterable[str]],
) -> PolicyDecision:
    """Apply runtime policy checks and mutate state with the accepted plan."""

    allowed_tool_list = list(allowed_tools)
    allowed_tool_set = set(allowed_tool_list)
    decision = PolicyDecision(
        allowed_tools=allowed_tool_list,
        gaps=list(state.policy.gaps),
        risk_flags=list(state.policy.risk_flags),
    )

    if _requires_stock_code_clarification(state):
        decision.needs_clarification = True
        decision.clarification = "请补充 6 位 A 股股票代码"
        decision.gaps.append("缺少 6 位 A 股股票代码")
        decision.risk_flags.append("missing_required_stock_code")
        state.plan.steps = []
        state.policy = decision
        return decision

    accepted_steps: list[ToolStep] = []
    blocked_step_ids: set[str] = set()
    for step in state.plan.steps:
        reason = _block_reason(
            step,
            allowed_tool_set=allowed_tool_set,
            selected_tools=state.request.selected_tools,
            env_requirements=env_requirements,
        )
        if reason:
            decision.blocked_tools[step.tool] = reason
            decision.gaps.append(f"{step.tool}: {reason}")
            decision.blocked_steps.append({"id": step.id, "tool": step.tool, "reason": reason})
            blocked_step_ids.add(step.id)
            continue

        accepted_steps.append(step)

    accepted_steps = _block_steps_with_blocked_dependencies(accepted_steps, blocked_step_ids, decision)
    state.plan.steps = accepted_steps
    state.policy = decision
    return decision


def _block_steps_with_blocked_dependencies(
    steps: list[ToolStep],
    blocked_step_ids: set[str],
    decision: PolicyDecision,
) -> list[ToolStep]:
    accepted = list(steps)
    while True:
        next_accepted: list[ToolStep] = []
        changed = False
        for step in accepted:
            blocked_deps = [dependency for dependency in step.depends_on if dependency in blocked_step_ids]
            if blocked_deps:
                reason = f"依赖步骤被策略阻止: {', '.join(blocked_deps)}"
                decision.blocked_tools[step.tool] = reason
                decision.gaps.append(f"{step.tool}: {reason}")
                decision.blocked_steps.append({"id": step.id, "tool": step.tool, "reason": reason})
                blocked_step_ids.add(step.id)
                changed = True
                continue
            next_accepted.append(step)
        accepted = next_accepted
        if not changed:
            return accepted


def _requires_stock_code_clarification(state: AgentState) -> bool:
    return (
        state.perception.target_type == "single_stock"
        and "stock_code" in state.perception.missing_fields
        and any(step.required for step in state.plan.steps)
    )


def _block_reason(
    step: ToolStep,
    *,
    allowed_tool_set: set[str],
    selected_tools: list[str],
    env_requirements: Mapping[str, Iterable[str]],
) -> str:
    if step.tool not in allowed_tool_set:
        return "工具不在允许列表中"

    if step.tool == "buffett" and "buffett" not in selected_tools:
        return "用户未显式启用 buffett 工具"

    missing_env_names = [
        name for name in env_requirements.get(step.tool, ()) if not (os.getenv(name) or "").strip()
    ]
    if missing_env_names:
        return f"缺少配置 {', '.join(missing_env_names)}"

    return ""
