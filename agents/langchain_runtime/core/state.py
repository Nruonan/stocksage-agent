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
    blocked_steps: list[dict[str, str]] = Field(default_factory=list)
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
    duration_ms: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionState(BaseModel):
    tool_batches: list[list[ToolStep]] = Field(default_factory=list)
    tool_results: list[ToolExecutionResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    duration_ms: int = Field(default=0, ge=0)
    retry_count: int = Field(default=0, ge=0)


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
    # 证据归因：哪个槽位要的、什么时候采集的（前端折叠块展示来源与时点）
    slot: str = ""
    as_of: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceState(BaseModel):
    items: list[EvidenceItem] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    context_text: str = ""


class ReflectionState(BaseModel):
    failed_steps: list[str] = Field(default_factory=list)
    gap_recovery_actions: list[ToolStep] = Field(default_factory=list)
    retry_decisions: list[str] = Field(default_factory=list)
    recovery_attempts: int = Field(default=0, ge=0)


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
