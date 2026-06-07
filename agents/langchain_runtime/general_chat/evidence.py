"""Evidence normalization for the general chat pipeline."""

from __future__ import annotations

from pydantic import BaseModel, Field

from agents.text_truncation import truncate_at_natural_boundary


class WebSource(BaseModel):
    title: str = ""
    url: str = ""
    published_date: str = ""
    snippet: str = ""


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
    web_sources: list[WebSource] = Field(default_factory=list)
    source_kind: str = "general"
    freshness: str = "unknown"
    reliability: str = "medium"
    relevance: str = "medium"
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
        excerpt_limit = _raw_excerpt_limit(result)
        evidence.append(
            EvidenceItem(
                source=result.tool,
                category=result.category,
                summary=truncate_at_natural_boundary(_first_line(text) or text, 220, "..."),
                raw_excerpt=truncate_at_natural_boundary(text, excerpt_limit, "\n..."),
                web_sources=_extract_web_sources(text) if result.tool == "tavily_search" else [],
                **_quality_for_result(result, text),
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
                source_kind="information_gap",
                freshness="unknown",
                reliability="low",
                relevance="high",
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
        lines.append(
            "quality: "
            f"source_kind={item.source_kind}; freshness={item.freshness}; "
            f"reliability={item.reliability}; relevance={item.relevance}"
        )
        lines.append(f"summary: {item.summary}")
        if item.raw_excerpt:
            lines.append("excerpt:")
            lines.append(item.raw_excerpt)
        if item.web_sources:
            lines.append("web_sources:")
            for source in item.web_sources:
                title = source.title or "无标题"
                url = source.url or "URL 未提供"
                date = f"; published={source.published_date}" if source.published_date else ""
                snippet = f"; snippet={source.snippet}" if source.snippet else ""
                lines.append(f"- title={title}; url={url}{date}{snippet}")
        if item.gaps:
            lines.append("gaps:")
            lines.extend(f"- {gap}" for gap in item.gaps)
    if gaps:
        lines.append("\n## 信息缺口")
        lines.extend(f"- {gap}" for gap in gaps)
    return truncate_at_natural_boundary("\n".join(lines), 28000, "\n\n...（Evidence Context 已截断）")


def format_web_sources_for_chat(evidence: list[EvidenceItem]) -> str:
    sources: list[WebSource] = []
    seen = set()
    for item in evidence:
        for source in item.web_sources:
            key = source.url or source.title
            if not key or key in seen:
                continue
            seen.add(key)
            sources.append(source)
    if not sources:
        return ""

    lines = ["## 网页来源"]
    for idx, source in enumerate(sources[:5], start=1):
        title = source.title or "无标题"
        if source.url:
            line = f"{idx}. [{title}]({source.url})"
        else:
            line = f"{idx}. {title}"
        details = []
        if source.published_date:
            details.append(f"发布时间: {source.published_date}")
        if source.snippet:
            details.append(truncate_at_natural_boundary(source.snippet, 120, "..."))
        if details:
            line += " - " + "；".join(details)
        lines.append(line)
    return "\n".join(lines)


def format_data_gaps_for_chat(evidence: list[EvidenceItem], gaps: list[str] | None = None) -> str:
    all_gaps: list[str] = []
    for gap in gaps or []:
        if gap not in all_gaps:
            all_gaps.append(gap)
    for item in evidence:
        for gap in item.gaps:
            if gap not in all_gaps:
                all_gaps.append(gap)
    if not all_gaps:
        return ""
    lines = ["## 未获取数据"]
    lines.extend(f"- {truncate_at_natural_boundary(gap, 180, '...')}" for gap in all_gaps[:8])
    return "\n".join(lines)


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip().strip("#*-:： ")
        if stripped:
            return stripped
    return ""


def _looks_like_gap(text: str) -> bool:
    return any(keyword in (text or "") for keyword in ["错误", "异常", "未配置", "未返回", "查询失败", "未找到"])


def _raw_excerpt_limit(result: ToolExecutionResult) -> int:
    if result.tool in {"structured_market_data", "structured_stock_data"}:
        return 25000
    return 1200


def _quality_for_result(result: ToolExecutionResult, text: str) -> dict[str, str]:
    if result.tool in {"structured_market_data", "structured_stock_data"}:
        return {
            "source_kind": "a_share_structured_stock_data",
            "freshness": "near_real_time",
            "reliability": "high",
            "relevance": "high",
        }
    if result.tool == "mx_data":
        return {
            "source_kind": "a_share_market_data",
            "freshness": "near_real_time",
            "reliability": "high",
            "relevance": "high",
        }
    if result.tool == "mx_search":
        return {
            "source_kind": "a_share_disclosure_news",
            "freshness": "recent",
            "reliability": "high",
            "relevance": "high",
        }
    if result.tool == "tavily_search":
        freshness = "recent" if "发布时间:" in text or "当前日期:" in text else "unknown"
        return {
            "source_kind": "web_news",
            "freshness": freshness,
            "reliability": "medium",
            "relevance": "medium",
        }
    if result.tool in {"advisor", "sentiment_ai", "buffett"}:
        return {
            "source_kind": "model_reasoning",
            "freshness": "derived",
            "reliability": "medium",
            "relevance": "medium",
        }
    if result.tool == "current_time":
        return {
            "source_kind": "time_context",
            "freshness": "real_time",
            "reliability": "high",
            "relevance": "medium",
        }
    return {
        "source_kind": "general",
        "freshness": "unknown",
        "reliability": "medium",
        "relevance": "medium",
    }


def _extract_web_sources(text: str) -> list[WebSource]:
    sources: list[WebSource] = []
    current: dict[str, str] | None = None
    content_lines: list[str] = []

    def flush() -> None:
        nonlocal current, content_lines
        if not current:
            return
        snippet = " ".join(line.strip() for line in content_lines if line.strip())
        sources.append(
            WebSource(
                title=current.get("title", ""),
                url=current.get("url", ""),
                published_date=current.get("published_date", ""),
                snippet=truncate_at_natural_boundary(snippet, 220, "..."),
            )
        )
        current = None
        content_lines = []

    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("### "):
            flush()
            title = line.split(".", 1)[1].strip() if "." in line else line.lstrip("# ").strip()
            current = {"title": title}
            continue
        if current is None:
            continue
        if line.startswith("来源:"):
            source_text = line.replace("来源:", "", 1).strip()
            current["url"] = source_text.split("|", 1)[0].strip()
            continue
        if line.startswith("发布时间:"):
            current["published_date"] = line.replace("发布时间:", "", 1).strip()
            continue
        if line and not line.startswith("## "):
            content_lines.append(line)

    flush()
    return [source for source in sources if source.title or source.url][:5]
