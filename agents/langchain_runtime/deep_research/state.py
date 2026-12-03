"""Typed state for the deep research multi-agent channel (#19~#22)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


DIMENSION_LABELS: dict[str, str] = {
    "fundamental": "基本面",
    "technical": "技术面",
    "capital": "资金面",
    "sentiment": "舆情情绪",
    "industry": "产业链",
}


class ResearchBrief(BaseModel):
    code: str
    name: str = ""
    as_of: str = ""
    question: str = ""
    horizon: Literal["short", "mid", "long"] = "mid"
    style: str = "稳健"
    required_dims: list[str] = Field(
        default_factory=lambda: ["fundamental", "technical", "capital", "sentiment"]
    )
    optional_dims: list[str] = Field(default_factory=lambda: ["industry"])
    deadline_seconds: int = 180
    token_budget: int = 160_000


class AnalystResult(BaseModel):
    agent: str
    status: Literal["ok", "partial", "failed"] = "ok"
    verdict: str = ""
    confidence: float = 0.0
    evidence_ids: list[str] = Field(default_factory=list)
    scores: dict[str, float] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    gaps: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    token_usage: int = 0

    evidence: list[dict[str, Any]] = Field(default_factory=list)
class Conflict(BaseModel):
    field: str
    values: list[dict[str, Any]] = Field(default_factory=list)
    resolution: str = ""
    rule: str = ""


class BoardSnapshot(BaseModel):
    brief: ResearchBrief
    items: list[dict[str, Any]] = Field(default_factory=list)
    coverage: dict[str, str] = Field(default_factory=dict)
    conflicts: list[Conflict] = Field(default_factory=list)
