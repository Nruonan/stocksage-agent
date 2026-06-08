"""Normalize tool business results into a stable shape."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from agents.text_truncation import truncate_at_natural_boundary


ToolResultStatus = Literal["ok", "error", "skipped"]
_GAP_KEYWORDS = ("错误", "异常", "未配置", "未返回", "查询失败", "未找到", "失败", "缺少配置")


class ToolResult(BaseModel):
    tool: str
    success: bool
    status: ToolResultStatus
    input: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    raw_text: str = ""
    error: str = ""
    gaps: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def normalize_tool_result(
    *,
    tool: str,
    status: str,
    input_text: str,
    output: str,
    error: str,
    metadata: dict[str, Any],
) -> ToolResult:
    text = (output or error or "").strip()
    explicit_error = (error or "").strip()
    gap_text = explicit_error or _gap_from_text(text)
    normalized_status: ToolResultStatus = "ok" if status == "ok" and not gap_text else "error"
    if status == "skipped":
        normalized_status = "skipped"

    return ToolResult(
        tool=tool,
        success=normalized_status == "ok",
        status=normalized_status,
        input={"query": input_text},
        summary=_summary_for_text(text, gap_text),
        raw_text=text,
        error=gap_text,
        gaps=[gap_text] if gap_text else [],
        metadata=dict(metadata or {}),
    )


def _gap_from_text(text: str) -> str:
    if any(keyword in text for keyword in _GAP_KEYWORDS):
        return truncate_at_natural_boundary(text, 300, "...")
    return ""


def _summary_for_text(text: str, gap_text: str) -> str:
    if gap_text:
        return _first_meaningful_line(gap_text)
    return _first_meaningful_line(text)


def _first_meaningful_line(text: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip().strip("#*-:： ")
        if stripped:
            return truncate_at_natural_boundary(stripped, 220, "...")
    return truncate_at_natural_boundary(text or "未返回结果", 220, "...")
