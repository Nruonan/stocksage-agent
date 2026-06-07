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


ToolCapability = Literal["time", "web_search", "a_share_search", "a_share_data", "value_investing"]


class EvidenceItem(BaseModel):
    type: str = Field(default="text", description="证据类型")
    claim: str = Field(default="", description="可追溯结论或依据")
    source: str = Field(default="", description="来源工具或智能体")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0, description="证据可信度")


class AgentReport(BaseModel):
    agent: AgentName = Field(description="报告来源智能体")
    summary: str = Field(default="", description="核心摘要")
    evidence: list[EvidenceItem] = Field(default_factory=list, description="关键证据")
    risks: list[str] = Field(default_factory=list, description="风险点")
    data_gaps: list[str] = Field(default_factory=list, description="信息缺口")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0, description="整体可信度")
