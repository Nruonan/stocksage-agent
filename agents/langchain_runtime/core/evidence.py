"""Evidence normalization for the Agent Core Runtime."""

from __future__ import annotations
from datetime import datetime, timezone

from agents.langchain_runtime.core.evidence_grading import grade_for_source
from agents.langchain_runtime.core.slots import slot_for_tool
from agents.langchain_runtime.core.state import AgentState, EvidenceItem, ToolExecutionResult
from agents.langchain_runtime.core.tool_result import ToolResult
from agents.text_truncation import truncate_at_natural_boundary


_GAP_KEYWORDS = ("错误", "异常", "未配置", "未返回", "查询失败", "未找到", "失败", "缺少配置")


def build_evidence(state: AgentState) -> list[EvidenceItem]:
    """Normalize execution results and policy gaps into evidence state."""
    items = [_item_from_tool_result(result) for result in state.execution.tool_results]
    items.extend(_item_from_policy_gap(gap) for gap in state.policy.gaps)

    state.evidence.items = items
    state.evidence.data_gaps = _collect_unique_gaps(items)
    state.evidence.context_text = format_evidence_context(items, state.evidence.data_gaps)
    return items


def format_evidence_context(items: list[EvidenceItem], gaps: list[str] | None = None) -> str:
    """Format evidence into bounded markdown context for synthesis."""
    lines = ["## Evidence Context"]
    displayed_gaps: set[str] = set()
    if not items:
        lines.append("暂无证据。")

    for index, item in enumerate(items, start=1):
        lines.append(f"\n### {index}. {item.source}")
        lines.append(f"source: {item.source}")
        lines.append(f"category: {item.category}")
        lines.append(f"confidence: {item.confidence:.2f}")
        lines.append(
            "quality: "
            f"source_kind={item.source_kind}; freshness={item.freshness}; "
            f"reliability={item.reliability}; relevance={item.relevance}"
        )
        lines.append(
            f"evidence_id: E{index}; grade: {grade_for_source(item.source, item.reliability)}"
        )
        lines.append(f"summary: {item.summary}")
        if item.raw_excerpt:
            lines.append("excerpt:")
            lines.append(item.raw_excerpt)
        if item.gaps:
            lines.append("gaps:")
            item_gaps = _dedupe(item.gaps)
            displayed_gaps.update(item_gaps)
            lines.extend(f"- {gap}" for gap in item_gaps)

    unique_gaps = [gap for gap in _dedupe(gaps or []) if gap not in displayed_gaps]
    if unique_gaps:
        lines.append("\n## 信息缺口")
        lines.extend(f"- {gap}" for gap in unique_gaps)

    return truncate_at_natural_boundary("\n".join(lines), 28000, "\n\n...（Evidence Context 已截断）")


def _item_from_tool_result(result: ToolExecutionResult) -> EvidenceItem:
    tool_result = _tool_result_from_metadata(result)
    if tool_result is not None:
        return _item_from_normalized_tool_result(result, tool_result)

    text = _tool_result_text(result)
    if not text:
        text = "未返回结果"

    confidence = 0.75
    gaps: list[str] = []
    if result.status != "ok":
        confidence = 0.35
        gap_text = result.error.strip() or text
        gaps.append(truncate_at_natural_boundary(gap_text, 300, "..."))
    elif _looks_like_gap(text):
        confidence = 0.35
        gaps.append(truncate_at_natural_boundary(text, 300, "..."))

    return EvidenceItem(
        source=result.tool,
        category="tool_result",
        summary=truncate_at_natural_boundary(_first_meaningful_line(text), 220, "..."),
        raw_excerpt=truncate_at_natural_boundary(text, _excerpt_limit(result.tool), "\n..."),
        confidence=confidence,
        gaps=gaps,
        metadata={**result.metadata, "step_id": result.step_id, "status": result.status},
        slot=slot_for_tool(result.tool),
        as_of=_now_iso(),
        **_quality_for_tool(result.tool),
    )


def _item_from_normalized_tool_result(result: ToolExecutionResult, tool_result: ToolResult) -> EvidenceItem:
    confidence = 0.75 if tool_result.success else 0.35
    metadata = {
        **tool_result.metadata,
        **result.metadata,
        "step_id": result.step_id,
        "status": result.status,
    }
    return EvidenceItem(
        source=result.tool,
        category="tool_result",
        summary=truncate_at_natural_boundary(tool_result.summary, 220, "..."),
        raw_excerpt=truncate_at_natural_boundary(tool_result.raw_text, _excerpt_limit(result.tool), "\n..."),
        confidence=confidence,
        gaps=_dedupe(tool_result.gaps),
        slot=slot_for_tool(result.tool),
        as_of=_now_iso(),
        metadata=metadata,
        **_quality_for_tool(result.tool),
    )


def _tool_result_from_metadata(result: ToolExecutionResult) -> ToolResult | None:
    raw = result.metadata.get("tool_result")
    if not isinstance(raw, dict):
        return None
    return ToolResult.model_validate(raw)


def _tool_result_text(result: ToolExecutionResult) -> str:
    if result.status == "ok":
        return (result.output or result.error or "").strip()

    parts = _dedupe([result.error, result.output])
    return "\n".join(parts)


def _item_from_policy_gap(gap: str) -> EvidenceItem:
    return EvidenceItem(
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


def _quality_for_tool(tool: str) -> dict[str, str]:
    if tool == "structured_market_data":
        return {
            "source_kind": "a_share_structured_market_data",
            "freshness": "near_real_time",
            "reliability": "high",
            "relevance": "high",
        }
    if tool == "mx_search":
        return {
            "source_kind": "a_share_news",
            "freshness": "recent",
            "reliability": "high",
            "relevance": "high",
        }
    if tool == "tavily_search":
        return {
            "source_kind": "web_news",
            "freshness": "recent",
            "reliability": "medium",
            "relevance": "medium",
        }
    if tool == "current_time":
        return {
            "source_kind": "time_context",
            "freshness": "real_time",
            "reliability": "high",
            "relevance": "medium",
        }
    if tool in {"advisor", "buffett"}:
        return {
            "source_kind": "model_reasoning",
            "freshness": "derived",
            "reliability": "medium",
            "relevance": "medium",
        }
    return {
        "source_kind": "general",
        "freshness": "unknown",
        "reliability": "medium",
        "relevance": "medium",
    }


def _excerpt_limit(tool: str) -> int:
    if tool == "structured_market_data":
        return 25000
    return 1200


def _looks_like_gap(text: str) -> bool:
    return any(keyword in text for keyword in _GAP_KEYWORDS)


def _first_meaningful_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip().strip("#*-:： ")
        if stripped:
            return stripped
    return text


def _collect_unique_gaps(items: list[EvidenceItem]) -> list[str]:
    gaps: list[str] = []
    for item in items:
        gaps.extend(item.gaps)
    return _dedupe(gaps)


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
