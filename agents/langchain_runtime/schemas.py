"""Structured output schemas for LangChain routing and reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


AgentName = Literal["data", "sentiment", "advisor"]


class RouteDecision(BaseModel):
    agents: list[AgentName] = Field(default_factory=list, description="需要调用的分析智能体")
    reason: str = Field(default="", description="简短路由原因")


class StockInfo(BaseModel):
    code: str = ""
    name: str = ""

