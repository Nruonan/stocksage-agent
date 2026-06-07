"""Evidence normalization for the general chat pipeline."""

from __future__ import annotations

from pydantic import BaseModel, Field

from agents.text_truncation import truncate_at_natural_boundary


class ToolExecutionResult(BaseModel):
    tool: str
    input: str = ""
    output: str = ""
    category: str = "general"
    status: str = "ok"
    error: str = ""


class EvidenceItem(BaseModel):
    source: str
    category: str
    summary: str
    raw_excerpt: str = ""
    confidence: float = 0.7
    gaps: list[str] = Field(default_factory=list)


def build_evidence(tool_results: list[ToolExecutionResult], gaps: list[str] | None = None) -> list[EvidenceItem]:
    evidence: list[EvidenceItem] = []
    for result in tool_results:
        text = (result.output or result.error or "").strip()
        if not text:
            continue
        item_gaps = []
        confidence = 0.75
        if result.status != "ok" or _looks_like_gap(text):
            item_gaps.append(truncate_at_natural_boundary(text, 160, "..."))
            confidence = 0.35
        evidence.append(
            EvidenceItem(
                source=result.tool,
                category=result.category,
                summary=truncate_at_natural_boundary(_first_line(text) or text, 220, "..."),
                raw_excerpt=truncate_at_natural_boundary(text, 1200, "\n..."),
                confidence=confidence,
                gaps=item_gaps,
            )
        )
    for gap in gaps or []:
        evidence.append(
            EvidenceItem(
                source="policy_gate",
                category="gap",
                summary=gap,
                raw_excerpt=gap,
                confidence=0.5,
                gaps=[gap],
            )
        )
    return evidence


def format_evidence_context(evidence: list[EvidenceItem], gaps: list[str] | None = None) -> str:
    lines = ["## Evidence Context", "以下证据已由后端工具链汇总，最终回答只能基于这些内容和会话上下文。"]
    if not evidence:
        lines.append("暂无外部证据。")
    for idx, item in enumerate(evidence, start=1):
        lines.append(f"\n### {idx}. {item.source} / {item.category}")
        lines.append(f"confidence: {item.confidence:.2f}")
        lines.append(f"summary: {item.summary}")
        if item.raw_excerpt:
            lines.append("excerpt:")
            lines.append(item.raw_excerpt)
        if item.gaps:
            lines.append("gaps:")
            lines.extend(f"- {gap}" for gap in item.gaps)
    if gaps:
        lines.append("\n## 信息缺口")
        lines.extend(f"- {gap}" for gap in gaps)
    return truncate_at_natural_boundary("\n".join(lines), 6000, "\n\n...（Evidence Context 已截断）")


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip().strip("#*-:： ")
        if stripped:
            return stripped
    return ""


def _looks_like_gap(text: str) -> bool:
    return any(keyword in (text or "") for keyword in ["错误", "异常", "未配置", "未返回", "查询失败", "未找到"])
