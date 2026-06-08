# Agent Core Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a reusable Agent Core Runtime and route `general_chat` through it behind `GENERAL_CHAT_PIPELINE=core`.

**Architecture:** Add `agents/langchain_runtime/core/` as a small runtime layer with typed state, event mapping, policy, execution, evidence, reflection, synthesis, and orchestration. Keep the existing `general_chat` v2 pipeline intact, add `general_chat/adapter.py` as the first domain adapter, and switch through `coordinator_general_chat_stream()`.

**Tech Stack:** Python 3, Pydantic, LangChain chat model wrappers already in `agents/langchain_runtime`, pytest, existing NDJSON event dictionaries.

---

## File Structure

- Create: `agents/langchain_runtime/core/__init__.py`
  - Exports runtime-facing schemas and `AgentRuntime`.
- Create: `agents/langchain_runtime/core/state.py`
  - Defines `UserRequest`, `MemoryContext`, `Entity`, `PerceptionResult`, `ToolStep`, `ExecutionPlan`, `PolicyDecision`, `ToolExecutionResult`, `EvidenceItem`, `ReflectionState`, `SynthesisResult`, `AgentState`.
- Create: `agents/langchain_runtime/core/events.py`
  - Defines `RuntimeEvent` helpers and maps runtime events to existing NDJSON-compatible dictionaries.
- Create: `agents/langchain_runtime/core/policy.py`
  - Applies deterministic gates: allowed tools, env requirements, clarification, `buffett` selected tool rule, missing stock code gaps.
- Create: `agents/langchain_runtime/core/execution.py`
  - Builds dependency batches and executes tool steps with structured result wrapping.
- Create: `agents/langchain_runtime/core/evidence.py`
  - Normalizes tool results into evidence and formats evidence context.
- Create: `agents/langchain_runtime/core/reflection.py`
  - Detects evidence gaps and builds at most one supplemental search plan.
- Create: `agents/langchain_runtime/core/synthesis.py`
  - Streams final answer from an adapter-provided synthesis function and provides fallback text.
- Create: `agents/langchain_runtime/core/runtime.py`
  - Orchestrates the runtime stages and yields mapped NDJSON events.
- Create: `agents/langchain_runtime/general_chat/adapter.py`
  - Adapts existing `general_chat` planner, entity resolution, tool planning, tool functions, evidence prompt, and final answer generation to the core runtime.
- Modify: `agents/langchain_runtime/coordinator.py`
  - Add `GENERAL_CHAT_PIPELINE=core` branch while keeping `v1` and `v2`.
- Create: `backend/tests/test_agent_core_runtime.py`
  - Focused tests for core schema, policy, execution, evidence, reflection, runtime orchestration, and coordinator switch.

## Task 1: Core State Models

**Files:**
- Create: `agents/langchain_runtime/core/__init__.py`
- Create: `agents/langchain_runtime/core/state.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing state model tests**

Add these tests to `backend/tests/test_agent_core_runtime.py`:

```python
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_agent_state_defaults_and_request_validation():
    from agents.langchain_runtime.core.state import AgentState, UserRequest

    request = UserRequest(message="半导体板块最近怎么看", agent_type="general_chat")
    state = AgentState(request=request)

    assert state.request.message == "半导体板块最近怎么看"
    assert state.request.agent_type == "general_chat"
    assert state.context.history == []
    assert state.perception.intent == ""
    assert state.plan.steps == []
    assert state.policy.allowed_tools == []
    assert state.execution.tool_results == []
    assert state.evidence.items == []
    assert state.reflection.recovery_attempts == 0
    assert state.synthesis.final_answer == ""


def test_tool_step_and_execution_result_schema():
    from agents.langchain_runtime.core.state import ToolExecutionResult, ToolStep

    step = ToolStep(
        id="market_data",
        tool="structured_market_data",
        input="target_type=single_stock; target=300750",
        reason="需要结构化行情和财务数据。",
        depends_on=["resolve_stock"],
        required=True,
    )
    result = ToolExecutionResult(
        step_id=step.id,
        tool=step.tool,
        input=step.input,
        output="结构化个股数据",
        status="ok",
        duration_ms=12,
    )

    assert step.timeout_seconds == 30
    assert result.status == "ok"
    assert result.error == ""
```

- [ ] **Step 2: Run state tests to verify they fail**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_agent_state_defaults_and_request_validation backend/tests/test_agent_core_runtime.py::test_tool_step_and_execution_result_schema -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'agents.langchain_runtime.core'`.

- [ ] **Step 3: Implement state models**

Create `agents/langchain_runtime/core/state.py`:

```python
"""Typed state for the Agent Core Runtime."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


ToolStatus = Literal["ok", "error", "skipped"]


class UserRequest(BaseModel):
    message: str
    agent_type: str = "general_chat"
    user_id: str = "default"
    session_id: int | None = None
    selected_tools: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryContext(BaseModel):
    history: list[dict[str, Any]] = Field(default_factory=list)
    user_preferences: str = ""
    session_insights: str = ""
    stock_context: dict[str, Any] = Field(default_factory=dict)


class Entity(BaseModel):
    type: str = ""
    value: str = ""
    code: str = ""
    name: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class PerceptionResult(BaseModel):
    intent: str = ""
    target_type: str = "general_chat"
    entities: list[Entity] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_fields: list[str] = Field(default_factory=list)
    reason: str = ""


class ToolStep(BaseModel):
    id: str
    tool: str
    input: str = ""
    reason: str = ""
    depends_on: list[str] = Field(default_factory=list)
    required: bool = False
    timeout_seconds: int = Field(default=30, ge=1)


class ExecutionPlan(BaseModel):
    goal: str = ""
    steps: list[ToolStep] = Field(default_factory=list)
    estimated_cost: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class PolicyDecision(BaseModel):
    allowed_tools: list[str] = Field(default_factory=list)
    blocked_tools: dict[str, str] = Field(default_factory=dict)
    clarification: str = ""
    needs_clarification: bool = False
    gaps: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)


class ToolExecutionResult(BaseModel):
    step_id: str = ""
    tool: str
    input: str = ""
    output: str = ""
    status: ToolStatus = "ok"
    error: str = ""
    started_at: str = ""
    duration_ms: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionState(BaseModel):
    tool_batches: list[list[ToolStep]] = Field(default_factory=list)
    tool_results: list[ToolExecutionResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    retry_count: int = 0


class EvidenceItem(BaseModel):
    source: str
    category: str = "general"
    summary: str = ""
    raw_excerpt: str = ""
    source_kind: str = "general"
    freshness: str = "unknown"
    reliability: str = "medium"
    relevance: str = "medium"
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    gaps: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceState(BaseModel):
    items: list[EvidenceItem] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    context_text: str = ""


class ReflectionState(BaseModel):
    failed_steps: list[str] = Field(default_factory=list)
    gap_recovery_actions: list[ToolStep] = Field(default_factory=list)
    retry_decisions: list[str] = Field(default_factory=list)
    recovery_attempts: int = 0


class SynthesisResult(BaseModel):
    answer_mode: str = "chat"
    final_prompt_context: str = ""
    final_answer: str = ""


class AgentState(BaseModel):
    request: UserRequest
    context: MemoryContext = Field(default_factory=MemoryContext)
    perception: PerceptionResult = Field(default_factory=PerceptionResult)
    plan: ExecutionPlan = Field(default_factory=ExecutionPlan)
    policy: PolicyDecision = Field(default_factory=PolicyDecision)
    execution: ExecutionState = Field(default_factory=ExecutionState)
    evidence: EvidenceState = Field(default_factory=EvidenceState)
    reflection: ReflectionState = Field(default_factory=ReflectionState)
    synthesis: SynthesisResult = Field(default_factory=SynthesisResult)
    events: list[dict[str, Any]] = Field(default_factory=list)
```

Create `agents/langchain_runtime/core/__init__.py`:

```python
"""Agent Core Runtime package."""

from .state import (
    AgentState,
    Entity,
    EvidenceItem,
    ExecutionPlan,
    PerceptionResult,
    PolicyDecision,
    ToolExecutionResult,
    ToolStep,
    UserRequest,
)

__all__ = [
    "AgentState",
    "Entity",
    "EvidenceItem",
    "ExecutionPlan",
    "PerceptionResult",
    "PolicyDecision",
    "ToolExecutionResult",
    "ToolStep",
    "UserRequest",
]
```

- [ ] **Step 4: Run state tests to verify they pass**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_agent_state_defaults_and_request_validation backend/tests/test_agent_core_runtime.py::test_tool_step_and_execution_result_schema -q
```

Expected: PASS.

- [ ] **Step 5: Commit state models after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/__init__.py agents/langchain_runtime/core/state.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core state models"
```

Expected: commit succeeds.

## Task 2: Runtime Event Mapping

**Files:**
- Create: `agents/langchain_runtime/core/events.py`
- Modify: `agents/langchain_runtime/core/__init__.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing event mapping tests**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_runtime_event_maps_stage_and_trace_to_ndjson():
    from agents.langchain_runtime.core.events import runtime_event, to_ndjson_event

    started = runtime_event("runtime.stage.started", stage="planning", content="正在规划")
    trace = runtime_event(
        "planner.decision",
        stage="intent",
        content="识别意图",
        payload={"target_type": "sector"},
    )

    assert to_ndjson_event(started) == {
        "type": "status",
        "stage": "planning",
        "content": "正在规划",
    }
    mapped_trace = to_ndjson_event(trace)
    assert mapped_trace["type"] == "trace"
    assert mapped_trace["stage"] == "intent"
    assert mapped_trace["payload"] == {"target_type": "sector"}


def test_runtime_event_maps_delta_and_telemetry_passthrough():
    from agents.langchain_runtime.core.events import runtime_event, to_ndjson_event

    delta = runtime_event("synthesis.delta", content="回答片段")
    telemetry = runtime_event("synthesis.completed", stage="llm_done", payload={"duration_ms": 10})

    assert to_ndjson_event(delta) == {"type": "delta", "content": "回答片段"}
    assert to_ndjson_event(telemetry)["type"] == "telemetry"
    assert to_ndjson_event(telemetry)["duration_ms"] == 10
```

- [ ] **Step 2: Run event tests to verify they fail**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_runtime_event_maps_stage_and_trace_to_ndjson backend/tests/test_agent_core_runtime.py::test_runtime_event_maps_delta_and_telemetry_passthrough -q
```

Expected: FAIL with `ModuleNotFoundError` for `agents.langchain_runtime.core.events`.

- [ ] **Step 3: Implement event mapping**

Create `agents/langchain_runtime/core/events.py`:

```python
"""Runtime event helpers and NDJSON compatibility mapping."""

from __future__ import annotations

from typing import Any


def runtime_event(
    name: str,
    *,
    stage: str = "",
    content: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "stage": stage,
        "content": content,
        "payload": payload or {},
    }


def to_ndjson_event(event: dict[str, Any]) -> dict[str, Any]:
    name = event.get("name") or ""
    stage = event.get("stage") or ""
    content = event.get("content") or ""
    payload = event.get("payload") or {}

    if name == "synthesis.delta":
        return {"type": "delta", "content": content}

    if name == "synthesis.completed":
        mapped = {"type": "telemetry", "stage": stage or "synthesis_completed"}
        mapped.update(payload)
        return mapped

    if name in {"planner.decision", "policy.gate", "tool.result", "reflection.gap_recovery", "evidence.normalized"}:
        return {
            "type": "trace",
            "stage": stage,
            "title": _trace_title(name),
            "content": content,
            "payload": payload,
        }

    if name == "runtime.stage.failed":
        mapped = {"type": "error", "stage": stage, "content": content}
        mapped.update(payload)
        return mapped

    return {"type": "status", "stage": stage, "content": content}


def _trace_title(name: str) -> str:
    titles = {
        "planner.decision": "识别意图",
        "policy.gate": "策略检查",
        "tool.result": "工具结果",
        "reflection.gap_recovery": "缺口补查",
        "evidence.normalized": "证据汇总",
    }
    return titles.get(name, name)
```

Update `agents/langchain_runtime/core/__init__.py`:

```python
"""Agent Core Runtime package."""

from .events import runtime_event, to_ndjson_event
from .state import (
    AgentState,
    Entity,
    EvidenceItem,
    ExecutionPlan,
    PerceptionResult,
    PolicyDecision,
    ToolExecutionResult,
    ToolStep,
    UserRequest,
)

__all__ = [
    "AgentState",
    "Entity",
    "EvidenceItem",
    "ExecutionPlan",
    "PerceptionResult",
    "PolicyDecision",
    "ToolExecutionResult",
    "ToolStep",
    "UserRequest",
    "runtime_event",
    "to_ndjson_event",
]
```

- [ ] **Step 4: Run event tests to verify they pass**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_runtime_event_maps_stage_and_trace_to_ndjson backend/tests/test_agent_core_runtime.py::test_runtime_event_maps_delta_and_telemetry_passthrough -q
```

Expected: PASS.

- [ ] **Step 5: Commit event mapping after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/__init__.py agents/langchain_runtime/core/events.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core event mapping"
```

Expected: commit succeeds.

## Task 3: Policy Gate

**Files:**
- Create: `agents/langchain_runtime/core/policy.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing policy tests**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_policy_blocks_unselected_buffett_and_missing_env(monkeypatch):
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    monkeypatch.delenv("MX_APIKEY", raising=False)
    state = AgentState(
        request=UserRequest(message="用巴菲特工具分析 600519", selected_tools=[]),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="data", tool="structured_market_data", input="target_type=single_stock; target=600519"),
                ToolStep(id="buffett", tool="buffett", input="600519 巴菲特价值投资评估"),
            ]
        ),
    )

    result = apply_policy(
        state,
        allowed_tools=["structured_market_data", "buffett"],
        env_requirements={"structured_market_data": ("MX_APIKEY",)},
    )

    assert result.blocked_tools["structured_market_data"] == "缺少配置 MX_APIKEY"
    assert result.blocked_tools["buffett"] == "用户未显式启用 buffett 工具"
    assert "structured_market_data" not in [step.tool for step in state.plan.steps]
    assert "buffett" not in [step.tool for step in state.plan.steps]
    assert any("MX_APIKEY" in gap for gap in result.gaps)


def test_policy_returns_clarification_when_required_stock_code_missing():
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, Entity, ExecutionPlan, PerceptionResult, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="中微公司今年走势怎么样"),
        perception=PerceptionResult(
            target_type="single_stock",
            entities=[Entity(type="stock", name="中微公司", confidence=0.4)],
            missing_fields=["stock_code"],
        ),
        plan=ExecutionPlan(steps=[ToolStep(id="data", tool="structured_market_data", required=True)]),
    )

    result = apply_policy(state, allowed_tools=["structured_market_data"], env_requirements={})

    assert result.needs_clarification is True
    assert "请补充 6 位 A 股股票代码" in result.clarification
    assert state.plan.steps == []
```

- [ ] **Step 2: Run policy tests to verify they fail**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_policy_blocks_unselected_buffett_and_missing_env backend/tests/test_agent_core_runtime.py::test_policy_returns_clarification_when_required_stock_code_missing -q
```

Expected: FAIL with `ModuleNotFoundError` for `agents.langchain_runtime.core.policy`.

- [ ] **Step 3: Implement policy gate**

Create `agents/langchain_runtime/core/policy.py`:

```python
"""Deterministic policy gate for Agent Core Runtime."""

from __future__ import annotations

import os

from .state import AgentState, PolicyDecision, ToolStep


def apply_policy(
    state: AgentState,
    *,
    allowed_tools: list[str],
    env_requirements: dict[str, tuple[str, ...]],
) -> PolicyDecision:
    decision = PolicyDecision(allowed_tools=list(allowed_tools))

    if _needs_stock_code_clarification(state):
        decision.needs_clarification = True
        decision.clarification = "请补充 6 位 A 股股票代码，例如 600519。"
        state.plan.steps = []
        state.policy = decision
        return decision

    kept_steps: list[ToolStep] = []
    for step in state.plan.steps:
        block_reason = _block_reason(step, state, allowed_tools, env_requirements)
        if block_reason:
            decision.blocked_tools[step.tool] = block_reason
            decision.gaps.append(f"{step.tool}: {block_reason}")
            continue
        kept_steps.append(step)

    state.plan.steps = kept_steps
    state.policy = decision
    return decision


def _needs_stock_code_clarification(state: AgentState) -> bool:
    if state.perception.target_type != "single_stock":
        return False
    if "stock_code" not in state.perception.missing_fields:
        return False
    return any(step.required for step in state.plan.steps)


def _block_reason(
    step: ToolStep,
    state: AgentState,
    allowed_tools: list[str],
    env_requirements: dict[str, tuple[str, ...]],
) -> str:
    if step.tool not in set(allowed_tools):
        return "工具不在允许列表中"
    if step.tool == "buffett" and "buffett" not in set(state.request.selected_tools):
        return "用户未显式启用 buffett 工具"
    missing = [name for name in env_requirements.get(step.tool, ()) if not (os.getenv(name) or "").strip()]
    if missing:
        return f"缺少配置 {', '.join(missing)}"
    return ""
```

- [ ] **Step 4: Run policy tests to verify they pass**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_policy_blocks_unselected_buffett_and_missing_env backend/tests/test_agent_core_runtime.py::test_policy_returns_clarification_when_required_stock_code_missing -q
```

Expected: PASS.

- [ ] **Step 5: Commit policy gate after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/policy.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core policy gate"
```

Expected: commit succeeds.

## Task 4: Dependency-Aware Tool Execution

**Files:**
- Create: `agents/langchain_runtime/core/execution.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing execution tests**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_execution_builds_dependency_batches():
    from agents.langchain_runtime.core.execution import build_tool_batches
    from agents.langchain_runtime.core.state import ToolStep

    steps = [
        ToolStep(id="time", tool="current_time"),
        ToolStep(id="resolve", tool="stock_resolver"),
        ToolStep(id="data", tool="structured_market_data", depends_on=["resolve"]),
        ToolStep(id="news", tool="mx_search", depends_on=["resolve"]),
        ToolStep(id="advisor", tool="advisor", depends_on=["data", "news"]),
    ]

    batches = build_tool_batches(steps)

    assert [[step.id for step in batch] for batch in batches] == [
        ["time", "resolve"],
        ["data", "news"],
        ["advisor"],
    ]


def test_execute_plan_wraps_success_and_error_results():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="time", tool="current_time"),
                ToolStep(id="data", tool="structured_market_data", depends_on=["time"]),
                ToolStep(id="web", tool="tavily_search", depends_on=["time"]),
            ]
        ),
    )

    results = execute_plan(
        state,
        {
            "current_time": lambda query: "当前日期: 2026-06-07",
            "structured_market_data": lambda query: "结构化行情数据",
            "tavily_search": lambda query: (_ for _ in ()).throw(RuntimeError("network failed")),
        },
    )

    assert [result.tool for result in results] == ["current_time", "structured_market_data", "tavily_search"]
    assert results[0].status == "ok"
    assert results[1].output == "结构化行情数据"
    assert results[2].status == "error"
    assert "network failed" in results[2].error
```

- [ ] **Step 2: Run execution tests to verify they fail**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_execution_builds_dependency_batches backend/tests/test_agent_core_runtime.py::test_execute_plan_wraps_success_and_error_results -q
```

Expected: FAIL with `ModuleNotFoundError` for `agents.langchain_runtime.core.execution`.

- [ ] **Step 3: Implement dependency-aware execution**

Create `agents/langchain_runtime/core/execution.py`:

```python
"""Dependency-aware tool execution for Agent Core Runtime."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from .state import AgentState, ToolExecutionResult, ToolStep


ToolFunc = Callable[[str], str]


def build_tool_batches(steps: list[ToolStep]) -> list[list[ToolStep]]:
    remaining = {step.id: step for step in steps}
    completed: set[str] = set()
    batches: list[list[ToolStep]] = []

    while remaining:
        ready = [step for step in remaining.values() if all(dep in completed for dep in step.depends_on)]
        if not ready:
            raise ValueError("工具计划存在无法满足的依赖")
        ready.sort(key=lambda item: steps.index(item))
        batches.append(ready)
        for step in ready:
            completed.add(step.id)
            remaining.pop(step.id, None)

    return batches


def execute_plan(state: AgentState, tool_funcs: dict[str, ToolFunc]) -> list[ToolExecutionResult]:
    batches = build_tool_batches(state.plan.steps)
    state.execution.tool_batches = batches
    results: list[ToolExecutionResult] = []

    for batch in batches:
        if len(batch) == 1:
            results.append(_execute_step(batch[0], tool_funcs))
            continue
        with ThreadPoolExecutor(max_workers=min(len(batch), 4)) as pool:
            futures = {pool.submit(_execute_step, step, tool_funcs): step for step in batch}
            batch_results: list[ToolExecutionResult] = []
            for future in as_completed(futures):
                batch_results.append(future.result())
            order = {step.id: idx for idx, step in enumerate(batch)}
            results.extend(sorted(batch_results, key=lambda item: order.get(item.step_id, 999)))

    state.execution.tool_results = results
    return results


def _execute_step(step: ToolStep, tool_funcs: dict[str, ToolFunc]) -> ToolExecutionResult:
    started = time.perf_counter()
    func = tool_funcs.get(step.tool)
    if func is None:
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            output="",
            status="skipped",
            error=f"工具 {step.tool} 不可用",
        )
    try:
        output = func(step.input)
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            output=output,
            status="ok",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:
        return ToolExecutionResult(
            step_id=step.id,
            tool=step.tool,
            input=step.input,
            output=f"{step.tool} 查询失败: {exc}",
            status="error",
            error=str(exc),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
```

- [ ] **Step 4: Run execution tests to verify they pass**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_execution_builds_dependency_batches backend/tests/test_agent_core_runtime.py::test_execute_plan_wraps_success_and_error_results -q
```

Expected: PASS.

- [ ] **Step 5: Commit execution layer after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/execution.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core tool execution"
```

Expected: commit succeeds.

## Task 5: Evidence Normalization and Reflection

**Files:**
- Create: `agents/langchain_runtime/core/evidence.py`
- Create: `agents/langchain_runtime/core/reflection.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing evidence and reflection tests**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_evidence_normalizes_success_error_and_policy_gaps():
    from agents.langchain_runtime.core.evidence import build_evidence, format_evidence_context
    from agents.langchain_runtime.core.state import AgentState, ToolExecutionResult, UserRequest

    state = AgentState(request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"))
    state.execution.tool_results = [
        ToolExecutionResult(step_id="time", tool="current_time", output="当前日期: 2026-06-07"),
        ToolExecutionResult(step_id="data", tool="structured_market_data", output="## 结构化个股数据\n股票代码: 300750"),
        ToolExecutionResult(step_id="web", tool="tavily_search", status="error", error="缺少配置 TAVILY_API_KEY"),
    ]
    state.policy.gaps = ["mx_search: 缺少配置 MX_APIKEY"]

    items = build_evidence(state)
    context = format_evidence_context(items, state.policy.gaps)

    assert [item.source for item in items] == ["current_time", "structured_market_data", "tavily_search", "policy_gate"]
    assert items[1].source_kind == "a_share_structured_market_data"
    assert items[2].confidence == 0.35
    assert "缺少配置 MX_APIKEY" in context


def test_reflection_creates_one_gap_recovery_search_step():
    from agents.langchain_runtime.core.reflection import build_gap_recovery_plan
    from agents.langchain_runtime.core.state import AgentState, EvidenceItem, UserRequest

    state = AgentState(request=UserRequest(message="半导体板块最近怎么看"))
    state.evidence.items = [
        EvidenceItem(
            source="policy_gate",
            category="gap",
            summary="tavily_search: 缺少配置 TAVILY_API_KEY",
            gaps=["缺少近期网页信息"],
        )
    ]

    steps = build_gap_recovery_plan(state, recovery_tool="mx_search")
    second_attempt = build_gap_recovery_plan(state, recovery_tool="mx_search")

    assert len(steps) == 1
    assert steps[0].id == "gap_recovery_1"
    assert steps[0].tool == "mx_search"
    assert state.reflection.recovery_attempts == 1
    assert second_attempt == []
```

- [ ] **Step 2: Run evidence and reflection tests to verify they fail**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_evidence_normalizes_success_error_and_policy_gaps backend/tests/test_agent_core_runtime.py::test_reflection_creates_one_gap_recovery_search_step -q
```

Expected: FAIL with missing `core.evidence` and `core.reflection`.

- [ ] **Step 3: Implement evidence normalization**

Create `agents/langchain_runtime/core/evidence.py`:

```python
"""Evidence normalization for Agent Core Runtime."""

from __future__ import annotations

from agents.text_truncation import truncate_at_natural_boundary

from .state import AgentState, EvidenceItem, ToolExecutionResult


def build_evidence(state: AgentState) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for result in state.execution.tool_results:
        items.append(_evidence_from_result(result))
    for gap in state.policy.gaps:
        items.append(
            EvidenceItem(
                source="policy_gate",
                category="gap",
                summary=gap,
                raw_excerpt=gap,
                source_kind="information_gap",
                freshness="unknown",
                reliability="low",
                relevance="high",
                confidence=0.5,
                gaps=[gap],
            )
        )
    state.evidence.items = items
    state.evidence.data_gaps = _collect_gaps(items)
    state.evidence.context_text = format_evidence_context(items, state.policy.gaps)
    return items


def format_evidence_context(items: list[EvidenceItem], gaps: list[str] | None = None) -> str:
    lines = ["## Evidence Context", "最终回答只能基于以下证据、信息缺口和会话上下文。"]
    for index, item in enumerate(items, start=1):
        lines.append(f"\n### {index}. {item.source} / {item.category}")
        lines.append(f"confidence: {item.confidence:.2f}")
        lines.append(
            "quality: "
            f"source_kind={item.source_kind}; freshness={item.freshness}; "
            f"reliability={item.reliability}; relevance={item.relevance}"
        )
        lines.append(f"summary: {item.summary}")
        if item.raw_excerpt:
            lines.append("excerpt:")
            lines.append(item.raw_excerpt)
        if item.gaps:
            lines.append("gaps:")
            lines.extend(f"- {gap}" for gap in item.gaps)
    if gaps:
        lines.append("\n## Policy Gaps")
        lines.extend(f"- {gap}" for gap in gaps)
    return truncate_at_natural_boundary("\n".join(lines), 28000, "\n\n[Evidence Context truncated]")


def _evidence_from_result(result: ToolExecutionResult) -> EvidenceItem:
    text = (result.output or result.error or "").strip()
    confidence = 0.75 if result.status == "ok" and not _looks_like_gap(text) else 0.35
    return EvidenceItem(
        source=result.tool,
        category=_category_for_tool(result.tool),
        summary=truncate_at_natural_boundary(_first_line(text) or text, 220, "..."),
        raw_excerpt=truncate_at_natural_boundary(text, _excerpt_limit(result.tool), "\n..."),
        confidence=confidence,
        gaps=[truncate_at_natural_boundary(text, 180, "...")] if confidence < 0.5 else [],
        **_quality_for_tool(result.tool),
    )


def _category_for_tool(tool: str) -> str:
    categories = {
        "current_time": "time",
        "structured_market_data": "structured_market_data",
        "mx_search": "sentiment",
        "tavily_search": "web_search",
        "advisor": "advisor",
        "buffett": "value_investing",
    }
    return categories.get(tool, "general")


def _quality_for_tool(tool: str) -> dict[str, str]:
    if tool == "structured_market_data":
        return {
            "source_kind": "a_share_structured_market_data",
            "freshness": "near_real_time",
            "reliability": "high",
            "relevance": "high",
        }
    if tool == "mx_search":
        return {"source_kind": "a_share_news", "freshness": "recent", "reliability": "high", "relevance": "high"}
    if tool == "tavily_search":
        return {"source_kind": "web_news", "freshness": "recent", "reliability": "medium", "relevance": "medium"}
    if tool == "current_time":
        return {"source_kind": "time_context", "freshness": "real_time", "reliability": "high", "relevance": "medium"}
    if tool in {"advisor", "buffett"}:
        return {"source_kind": "model_reasoning", "freshness": "derived", "reliability": "medium", "relevance": "medium"}
    return {"source_kind": "general", "freshness": "unknown", "reliability": "medium", "relevance": "medium"}


def _excerpt_limit(tool: str) -> int:
    return 25000 if tool == "structured_market_data" else 1200


def _first_line(text: str) -> str:
    for raw in (text or "").splitlines():
        line = raw.strip().strip("#*-:： ")
        if line:
            return line
    return ""


def _looks_like_gap(text: str) -> bool:
    return any(keyword in (text or "") for keyword in ["错误", "异常", "未配置", "未返回", "查询失败", "未找到", "失败", "缺少配置"])


def _collect_gaps(items: list[EvidenceItem]) -> list[str]:
    gaps: list[str] = []
    for item in items:
        for gap in item.gaps:
            if gap not in gaps:
                gaps.append(gap)
    return gaps
```

- [ ] **Step 4: Implement bounded reflection**

Create `agents/langchain_runtime/core/reflection.py`:

```python
"""Bounded gap recovery for Agent Core Runtime."""

from __future__ import annotations

from .state import AgentState, ToolStep


def build_gap_recovery_plan(
    state: AgentState,
    *,
    recovery_tool: str = "tavily_search",
    max_attempts: int = 1,
) -> list[ToolStep]:
    if state.reflection.recovery_attempts >= max_attempts:
        return []

    gaps = _collect_gaps(state)
    if not gaps:
        return []

    state.reflection.recovery_attempts += 1
    query = (
        f"用户问题: {state.request.message}\n"
        "信息缺口:\n"
        + "\n".join(f"- {gap}" for gap in gaps[:5])
        + "\n请补充这些缺口对应的公开金融信息。"
    )
    step = ToolStep(
        id=f"gap_recovery_{state.reflection.recovery_attempts}",
        tool=recovery_tool,
        input=query,
        reason="对 evidence 缺口做一次有限补查。",
        required=False,
    )
    state.reflection.gap_recovery_actions.append(step)
    return [step]


def _collect_gaps(state: AgentState) -> list[str]:
    gaps: list[str] = []
    for item in state.evidence.items:
        for gap in item.gaps:
            if gap not in gaps:
                gaps.append(gap)
    for gap in state.evidence.data_gaps:
        if gap not in gaps:
            gaps.append(gap)
    return gaps
```

- [ ] **Step 5: Run evidence and reflection tests to verify they pass**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_evidence_normalizes_success_error_and_policy_gaps backend/tests/test_agent_core_runtime.py::test_reflection_creates_one_gap_recovery_search_step -q
```

Expected: PASS.

- [ ] **Step 6: Commit evidence and reflection after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/evidence.py agents/langchain_runtime/core/reflection.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core evidence and reflection"
```

Expected: commit succeeds.

## Task 6: Synthesis and Runtime Orchestration

**Files:**
- Create: `agents/langchain_runtime/core/synthesis.py`
- Create: `agents/langchain_runtime/core/runtime.py`
- Modify: `agents/langchain_runtime/core/__init__.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing runtime orchestration test**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_agent_runtime_orchestrates_adapter_stages():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import (
        Entity,
        ExecutionPlan,
        PerceptionResult,
        ToolStep,
        UserRequest,
    )

    class FakeAdapter:
        allowed_tools = ["current_time"]
        env_requirements = {}

        def build_context(self, request):
            return {"history": [{"role": "user", "content": request.message}]}

        def perceive(self, state):
            return PerceptionResult(
                intent="market_research",
                target_type="market",
                entities=[Entity(type="market", value="A股市场", confidence=0.9)],
                confidence=0.9,
            )

        def plan(self, state):
            return ExecutionPlan(
                goal="回答市场问题",
                steps=[ToolStep(id="time", tool="current_time", reason="确认日期")],
                confidence=0.9,
            )

        def tool_funcs(self, state):
            return {"current_time": lambda query: "当前日期: 2026-06-07"}

        def synthesize(self, state):
            yield "最终回答"

    runtime = AgentRuntime(FakeAdapter())
    events = list(runtime.stream(UserRequest(message="最近市场怎么看")))

    assert any(event.get("type") == "trace" and event.get("stage") == "intent" for event in events)
    assert any(event.get("type") == "trace" and event.get("stage") == "tool_results" for event in events)
    assert {"type": "delta", "content": "最终回答"} in events
```

- [ ] **Step 2: Run runtime test to verify it fails**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_agent_runtime_orchestrates_adapter_stages -q
```

Expected: FAIL with missing `core.runtime`.

- [ ] **Step 3: Implement synthesis helpers**

Create `agents/langchain_runtime/core/synthesis.py`:

```python
"""Synthesis helpers for Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Iterator

from .state import AgentState


def synthesize_with_adapter(state: AgentState, adapter) -> Iterator[str]:
    emitted = False
    for chunk in adapter.synthesize(state):
        if chunk:
            emitted = True
            yield chunk
    if not emitted:
        yield fallback_answer(state)


def fallback_answer(state: AgentState) -> str:
    if state.evidence.items:
        summaries = "\n".join(f"- {item.summary}" for item in state.evidence.items[:5] if item.summary)
        if summaries:
            return "当前模型未返回有效内容。以下是已获取证据摘要：\n" + summaries
    return "模型本次没有返回有效内容，请稍后重试，或换一种更具体的问法。"
```

- [ ] **Step 4: Implement runtime orchestration**

Create `agents/langchain_runtime/core/runtime.py`:

```python
"""Agent Core Runtime orchestration."""

from __future__ import annotations

from collections.abc import Iterator

from .events import runtime_event, to_ndjson_event
from .evidence import build_evidence
from .execution import execute_plan
from .policy import apply_policy
from .state import AgentState, MemoryContext, UserRequest
from .synthesis import synthesize_with_adapter


class AgentRuntime:
    """Orchestrates a domain adapter through the standard Agent Core stages."""

    def __init__(self, adapter):
        self.adapter = adapter

    def stream(self, request: UserRequest) -> Iterator[dict]:
        state = AgentState(request=request)

        yield self._event("runtime.stage.started", "memory", "正在加载上下文...")
        context_data = self.adapter.build_context(request)
        state.context = MemoryContext.model_validate(context_data)
        yield self._event("runtime.stage.completed", "memory", "上下文已加载。")

        yield self._event("runtime.stage.started", "perception", "正在解析输入...")
        state.perception = self.adapter.perceive(state)
        yield self._trace(
            "planner.decision",
            "intent",
            "识别意图",
            {
                "intent": state.perception.intent,
                "target_type": state.perception.target_type,
                "confidence": state.perception.confidence,
            },
        )

        yield self._event("runtime.stage.started", "planning", "正在生成工具计划...")
        state.plan = self.adapter.plan(state)

        apply_policy(
            state,
            allowed_tools=list(getattr(self.adapter, "allowed_tools", [])),
            env_requirements=dict(getattr(self.adapter, "env_requirements", {})),
        )
        yield self._trace(
            "policy.gate",
            "policy",
            "策略检查",
            {
                "allowed_tools": state.policy.allowed_tools,
                "blocked_tools": state.policy.blocked_tools,
                "gaps": state.policy.gaps,
                "needs_clarification": state.policy.needs_clarification,
            },
        )

        if state.policy.needs_clarification:
            yield {"type": "delta", "content": state.policy.clarification}
            return

        yield self._event("runtime.stage.started", "tool_execution", "正在执行工具计划...")
        execute_plan(state, self.adapter.tool_funcs(state))
        yield self._trace(
            "tool.result",
            "tool_results",
            "工具结果",
            {
                "ok_tools": [item.tool for item in state.execution.tool_results if item.status == "ok"],
                "gap_tools": [item.tool for item in state.execution.tool_results if item.status != "ok"],
            },
        )

        build_evidence(state)
        yield self._trace(
            "evidence.normalized",
            "evidence_merge",
            "证据汇总",
            {
                "sources": [item.source for item in state.evidence.items],
                "gaps": state.evidence.data_gaps,
            },
        )

        yield self._event("runtime.stage.started", "synthesis", "正在生成综合回答...")
        for chunk in synthesize_with_adapter(state, self.adapter):
            state.synthesis.final_answer += chunk
            yield to_ndjson_event(runtime_event("synthesis.delta", content=chunk))
        yield to_ndjson_event(runtime_event("synthesis.completed", stage="llm_done", payload={"operation": "agent.core"}))

    def _event(self, name: str, stage: str, content: str) -> dict:
        return to_ndjson_event(runtime_event(name, stage=stage, content=content))

    def _trace(self, name: str, stage: str, content: str, payload: dict) -> dict:
        return to_ndjson_event(runtime_event(name, stage=stage, content=content, payload=payload))
```

Update `agents/langchain_runtime/core/__init__.py`:

```python
"""Agent Core Runtime package."""

from .events import runtime_event, to_ndjson_event
from .runtime import AgentRuntime
from .state import (
    AgentState,
    Entity,
    EvidenceItem,
    ExecutionPlan,
    PerceptionResult,
    PolicyDecision,
    ToolExecutionResult,
    ToolStep,
    UserRequest,
)

__all__ = [
    "AgentRuntime",
    "AgentState",
    "Entity",
    "EvidenceItem",
    "ExecutionPlan",
    "PerceptionResult",
    "PolicyDecision",
    "ToolExecutionResult",
    "ToolStep",
    "UserRequest",
    "runtime_event",
    "to_ndjson_event",
]
```

- [ ] **Step 5: Run runtime orchestration test to verify it passes**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_agent_runtime_orchestrates_adapter_stages -q
```

Expected: PASS.

- [ ] **Step 6: Commit runtime orchestration after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/core/__init__.py agents/langchain_runtime/core/runtime.py agents/langchain_runtime/core/synthesis.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core runtime orchestration"
```

Expected: commit succeeds.

## Task 7: General Chat Adapter

**Files:**
- Create: `agents/langchain_runtime/general_chat/adapter.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing general chat adapter test**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_general_chat_adapter_builds_core_plan_for_stock_question(monkeypatch):
    from agents.langchain_runtime.core.state import AgentState, UserRequest
    from agents.langchain_runtime.general_chat import adapter as general_adapter
    from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
    from agents.langchain_runtime.general_chat.entities import StockEntity
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        target_type="single_stock",
        targets=["300750"],
        answer_mode="stock_analysis",
        needs_current_time=True,
        needs_web_search=False,
        needs_stock_resolution=False,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=False,
        needs_advisor=False,
        stock_codes=["300750"],
        confidence=0.9,
        reason="测试规划",
    )

    monkeypatch.setattr(general_adapter, "plan_general_chat", lambda message, history, selected_tools=None: decision)
    monkeypatch.setattr(
        general_adapter,
        "resolve_stock_candidates",
        lambda message, decision, candidate_lookup=None: _FakeResolution([StockEntity(code="300750", name="宁德时代", confidence=1.0)]),
    )

    adapter = GeneralChatAdapter(history=[{"role": "user", "content": "hi"}], selected_tools=[])
    state = AgentState(request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"))

    perception = adapter.perceive(state)
    state.perception = perception
    plan = adapter.plan(state)

    assert perception.target_type == "single_stock"
    assert any(entity.code == "300750" for entity in perception.entities)
    assert [step.tool for step in plan.steps] == ["current_time", "structured_market_data"]
    assert any("target_type=single_stock" in step.input for step in plan.steps)


class _FakeResolution:
    def __init__(self, entities):
        self.entities = entities
        self.candidates = []
        self.needs_clarification = False
        self.clarification = ""
        self.gaps = []
```

- [ ] **Step 2: Run adapter test to verify it fails**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_general_chat_adapter_builds_core_plan_for_stock_question -q
```

Expected: FAIL with missing `general_chat.adapter`.

- [ ] **Step 3: Implement GeneralChatAdapter**

Create `agents/langchain_runtime/general_chat/adapter.py`:

```python
"""General chat adapter for Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Iterator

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

from .entity_resolution import lookup_stock_candidates, resolve_stock_candidates
from .planner import plan_general_chat
from .prompts import FINAL_ANSWER_PROMPT
from .tool_plan import build_tool_plan


class GeneralChatAdapter:
    allowed_tools = [
        "current_time",
        "structured_market_data",
        "mx_search",
        "tavily_search",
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
        self._resolution = None

    def build_context(self, request: UserRequest) -> dict:
        return {
            "history": list(self.history),
            "user_preferences": "",
            "session_insights": "",
            "stock_context": {},
        }

    def perceive(self, state: AgentState) -> PerceptionResult:
        decision = plan_general_chat(
            state.request.message,
            self.history,
            selected_tools=state.request.selected_tools or self.selected_tools,
        )
        self._decision = decision
        resolution = resolve_stock_candidates(
            state.request.message,
            decision,
            candidate_lookup=lookup_stock_candidates,
        ) if decision.target_type == "single_stock" else None
        self._resolution = resolution
        entities = []
        if resolution is not None:
            for item in resolution.entities:
                entities.append(
                    Entity(
                        type="stock",
                        value=item.code or item.name,
                        code=item.code,
                        name=item.name,
                        confidence=item.confidence,
                        source=item.source,
                    )
                )
        return PerceptionResult(
            intent=decision.topic_type,
            target_type=decision.target_type,
            entities=entities,
            confidence=decision.confidence,
            missing_fields=decision.missing_fields,
            reason=decision.reason,
        )

    def plan(self, state: AgentState) -> ExecutionPlan:
        decision = self._decision
        if decision is None:
            decision = plan_general_chat(state.request.message, self.history, selected_tools=state.request.selected_tools)
            self._decision = decision
        resolved_entities = []
        if self._resolution is not None:
            resolved_entities = self._resolution.entities
        tool_plan = build_tool_plan(
            decision,
            selected_tools=state.request.selected_tools or self.selected_tools,
            resolved_entities=resolved_entities,
        )
        state.policy.gaps.extend(gap for gap in tool_plan.gaps if gap not in state.policy.gaps)
        if tool_plan.needs_clarification:
            state.policy.needs_clarification = True
            state.policy.clarification = tool_plan.clarification
        return ExecutionPlan(
            goal=state.request.message,
            steps=[_core_step(step) for step in tool_plan.steps],
            confidence=decision.confidence,
        )

    def tool_funcs(self, state: AgentState):
        return {
            "current_time": lambda query: current_time_query(),
            "structured_market_data": structured_market_data_query,
            "mx_search": mx_search_query,
            "tavily_search": _latest_tavily_search_query,
            "buffett": buffett_query,
        }

    def synthesize(self, state: AgentState) -> Iterator[str]:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=60000)
        messages = [{"role": "system", "content": FINAL_ANSWER_PROMPT}]
        messages.extend(self.history[-6:])
        messages.append({"role": "system", "content": state.evidence.context_text})
        messages.append({"role": "user", "content": state.request.message})
        model = create_chat_model(streaming=True, settings=settings, extra_body={"enable_thinking": False})
        for chunk in model.stream(messages):
            content = final_text_from_result(chunk)
            if content:
                yield content


def _core_step(step) -> ToolStep:
    return ToolStep(
        id=step.tool,
        tool=step.tool,
        input=step.input,
        reason=step.reason,
        depends_on=list(step.depends_on),
        required=step.required,
    )


def _latest_tavily_search_query(query: str) -> str:
    try:
        return tavily_search_query(query, max_results=5, time_range="month")
    except TypeError:
        return tavily_search_query(query)
```

- [ ] **Step 4: Run adapter test to verify it passes**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_general_chat_adapter_builds_core_plan_for_stock_question -q
```

Expected: PASS.

- [ ] **Step 5: Commit general chat adapter after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/general_chat/adapter.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add general chat core adapter"
```

Expected: commit succeeds.

## Task 8: Coordinator Switch for `GENERAL_CHAT_PIPELINE=core`

**Files:**
- Modify: `agents/langchain_runtime/coordinator.py`
- Test: `backend/tests/test_agent_core_runtime.py`

- [ ] **Step 1: Write failing coordinator switch test**

Append to `backend/tests/test_agent_core_runtime.py`:

```python
def test_coordinator_uses_core_pipeline_when_configured(monkeypatch):
    from agents.langchain_runtime import coordinator

    captured = {}

    class FakeRuntime:
        def __init__(self, adapter):
            captured["adapter"] = adapter

        def stream(self, request):
            captured["request"] = request
            yield {"type": "delta", "content": "core answer"}

    monkeypatch.setenv("GENERAL_CHAT_PIPELINE", "core")
    monkeypatch.setattr(coordinator, "AgentRuntime", FakeRuntime, raising=False)

    events = list(coordinator.coordinator_general_chat_stream("什么是分散投资", history=[], selected_tools=[]))

    assert {"type": "delta", "content": "core answer"} in events
    assert captured["request"].message == "什么是分散投资"
    assert captured["request"].agent_type == "general_chat"
```

- [ ] **Step 2: Run coordinator switch test to verify it fails**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_coordinator_uses_core_pipeline_when_configured -q
```

Expected: FAIL because `GENERAL_CHAT_PIPELINE=core` is not routed through `AgentRuntime`.

- [ ] **Step 3: Modify coordinator switch**

Modify `agents/langchain_runtime/coordinator.py`.

Add imports near the other imports:

```python
from agents.langchain_runtime.core.runtime import AgentRuntime
from agents.langchain_runtime.core.state import UserRequest
from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
```

Change `coordinator_general_chat_stream()` pipeline selection to:

```python
def coordinator_general_chat_stream(
    user_message: str,
    history: list | None = None,
    selected_tools: list[str] | None = None,
) -> Iterator[dict]:
    """通用金融聊天：不进入股票 Agent 路由。"""
    yield {"type": "thinking", "content": "正在准备通用金融回答...\n"}
    pipeline_mode = (os.getenv("GENERAL_CHAT_PIPELINE") or "v2").strip().lower()
    if pipeline_mode == "core":
        adapter = GeneralChatAdapter(history=history or [], selected_tools=selected_tools or [])
        runtime = AgentRuntime(adapter)
        yield from runtime.stream(
            UserRequest(
                message=user_message,
                agent_type="general_chat",
                selected_tools=selected_tools or [],
            )
        )
        yield {"type": "done"}
        return

    if pipeline_mode != "v1":
        from agents.langchain_runtime.general_chat.pipeline import general_chat_stream

        yield from general_chat_stream(
            user_message=user_message,
            history=history or [],
            selected_tools=selected_tools or [],
        )
        yield {"type": "done"}
        return

    if selected_tools:
        yield from _handle_general(user_message, history or [], {}, selected_tools=selected_tools or [])
    else:
        yield from _handle_general(user_message, history or [], {})
    yield {"type": "done"}
```

- [ ] **Step 4: Run coordinator switch test to verify it passes**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py::test_coordinator_uses_core_pipeline_when_configured -q
```

Expected: PASS.

- [ ] **Step 5: Commit coordinator switch after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git add agents/langchain_runtime/coordinator.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: route general chat through agent core"
```

Expected: commit succeeds.

## Task 9: Full Verification

**Files:**
- Verify existing files only.

- [ ] **Step 1: Run focused core runtime tests**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py -q
```

Expected: all tests in `test_agent_core_runtime.py` pass.

- [ ] **Step 2: Run existing LangChain runtime tests**

Run:

```powershell
python -m pytest backend/tests/test_langchain_runtime.py -q
```

Expected: existing LangChain runtime tests pass. If failures appear in general chat tests, compare expected behavior under `GENERAL_CHAT_PIPELINE=v2` and `core` before changing assertions.

- [ ] **Step 3: Run combined backend test subset**

Run:

```powershell
python -m pytest backend/tests/test_agent_core_runtime.py backend/tests/test_langchain_runtime.py -q
```

Expected: all selected tests pass.

- [ ] **Step 4: Manual rollback verification**

Run this Python snippet in PowerShell:

```powershell
$env:GENERAL_CHAT_PIPELINE='v2'; python - <<'PY'
from agents.langchain_runtime.coordinator import coordinator_general_chat_stream
events = list(coordinator_general_chat_stream("什么是分散投资", history=[], selected_tools=[]))
print(events[-1])
PY
```

Expected: final printed event is `{'type': 'done'}`.

Run:

```powershell
$env:GENERAL_CHAT_PIPELINE='core'; python - <<'PY'
from agents.langchain_runtime.coordinator import coordinator_general_chat_stream
events = list(coordinator_general_chat_stream("什么是分散投资", history=[], selected_tools=[]))
print(events[-1])
PY
```

Expected: final printed event is `{'type': 'done'}`. If LLM credentials are unavailable, an error event may appear before `done`; rollback switch behavior is still verified if the function completes.

- [ ] **Step 5: Final commit after user confirms git operation**

Ask the user for git confirmation. If confirmed, run:

```powershell
git status --short
git add agents/langchain_runtime/core agents/langchain_runtime/general_chat/adapter.py agents/langchain_runtime/coordinator.py backend/tests/test_agent_core_runtime.py
git commit -m "feat: add agent core runtime for general chat"
```

Expected: commit succeeds if previous task-level commits were skipped. If task-level commits were already made, this final commit should be skipped unless `git status --short` shows remaining intentional changes.

## Self-Review Checklist

- Spec coverage:
  - Core runtime directory is covered by Tasks 1-6.
  - General chat first-stage adapter is covered by Task 7.
  - Coordinator `v1/v2/core` switch is covered by Task 8.
  - Policy gates for env and `buffett` are covered by Task 3.
  - Evidence and bounded reflection are covered by Task 5.
  - Verification and rollback are covered by Task 9.
- Placeholder scan:
  - No placeholder markers or unspecified implementation steps are intentionally left in this plan.
- Type consistency:
  - `UserRequest`, `AgentState`, `ToolStep`, `ExecutionPlan`, `ToolExecutionResult`, and `EvidenceItem` names are consistent across tests and implementation snippets.
- Scope check:
  - This plan only routes `general_chat` through the new core runtime.
  - Existing `data_analysis`, `sentiment`, `advisor`, and `buffett` entrypoints are not migrated in this plan.
