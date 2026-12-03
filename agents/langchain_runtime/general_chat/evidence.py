"""Evidence normalization for the general chat pipeline."""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field

from agents.langchain_runtime.core.evidence_grading import detect_conflicts, grade_for_source, grade_label, is_fresh
from agents.langchain_runtime.core.slots import SlotGap, slot_for_tool, slot_label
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
    # #26：失败时的替代路径建议，进入 gaps 供模型与前端共同使用
    hint: str = ""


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
    # 证据归因：哪个槽位要的、什么时候采集的（前端折叠块展示来源与时点）
    slot: str = ""
    as_of: str = ""
    # A/B/C 信源分级与时效判定（#11：结构化一手=A，公告研报=B，网页/推理=C）
    grade: str = "C"
    fresh: bool = True


def build_evidence(
    tool_results: list[ToolExecutionResult],
    gaps: list[str] | None = None,
    slot_gaps: list[SlotGap] | None = None,
) -> list[EvidenceItem]:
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
        if result.hint and result.hint not in item_gaps:
            item_gaps.append(result.hint)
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
                slot=slot_for_tool(result.tool),
                as_of=_now_iso(),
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
    for slot_gap in slot_gaps or []:
        if slot_gap.reason in (gaps or []):
            continue
        summary = _slot_gap_summary(slot_gap)
        evidence.append(
            EvidenceItem(
                source="policy_gate",
                category="gap",
                summary=summary,
                raw_excerpt=summary,
                source_kind="information_gap",
                freshness="unknown",
                reliability="low",
                relevance="high",
                confidence=0.5,
                gaps=[summary],
                slot=slot_gap.slot,
            )
        )
    # #11/#12：A/B/C 分级、时效判定、同槽位数值冲突标注（统一后处理，含 gap 条目之外的来源证据）
    _apply_grading(evidence)
    return evidence


def _apply_grading(evidence: list[EvidenceItem]) -> None:
    """就地补 grade / fresh，并把同槽位数值冲突写入相关证据的 gaps。"""
    for item in evidence:
        if item.source == "policy_gate":
            continue
        item.grade = grade_for_source(item.source, item.reliability)
        item.fresh = is_fresh(item.as_of, item.category)

    conflicts = detect_conflicts(
        [
            {
                "slot": item.slot,
                "source": item.source,
                "grade": item.grade,
                "summary": item.summary,
            }
            for item in evidence
            if item.source != "policy_gate"
        ]
    )
    for conflict in conflicts:
        note = conflict.get("note") or "证据数值冲突"
        sources = {conflict.get("left", {}).get("source"), conflict.get("right", {}).get("source")}
        for item in evidence:
            if item.source in sources:
                item.gaps.append(note)
                break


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
        # #11/#13：分级 + 时效 + 证据编号（正文数字需可回溯到 evidence_id）
        lines.append(
            f"evidence_id: E{idx}; grade: {item.grade}（{grade_label(item.grade)}）; "
            f"fresh: {'是' if item.fresh else '否（已超该类别时效阈值，引用时必须注明数据时点）'}"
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
    """按槽位归因输出缺口，前端/模型都能看清"哪一类数据没拿到"。"""
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for gap in gaps or []:
        if gap and gap not in seen:
            seen.add(gap)
            entries.append(("", gap))
    for item in evidence:
        for gap in item.gaps:
            if gap and gap not in seen:
                seen.add(gap)
                entries.append((item.slot, gap))
    if not entries:
        return ""
    lines = ["## 未获取数据"]
    for slot, gap in entries[:8]:
        label = f"[{slot_label(slot)}] " if slot else ""
        lines.append(f"- {label}{truncate_at_natural_boundary(gap, 180, '...')}")
    return "\n".join(lines)


def _slot_gap_summary(slot_gap: SlotGap) -> str:
    label = slot_gap.label or slot_label(slot_gap.slot)
    return f"{label}：{slot_gap.reason}" if slot_gap.reason else label


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip().strip("#*-:： ")
        if stripped:
            return stripped
    return ""


# 工具失败在输出里有固定前缀（各工具 return 语句的起始文案）。只认行首前缀、
# 不扫全文：资讯正文里的"重整失败""未找到相关公告"不是数据缺口。
# 新增工具时按其失败文案首行补一条，不要在正文里做关键词匹配。
_FAILURE_PREFIXES = (
    "错误：",
    "错误:",
    "未获取",
    "未配置",
    "未返回",
    # 只认工具自身的空结果文案；"未找到相关公告摘要"这类资讯正文不能被当成缺口
    "未找到与",
    "查询失败",
    "查询出错",
    "巴菲特评估异常",
    "金融数据查询异常",
    "资讯搜索异常",
    "Tavily 联网搜索异常",
    "结构化行情数据查询异常",
    "(表格格式异常)",
)


def looks_like_tool_failure(text: str) -> bool:
    """按行首失败前缀判定工具输出是否代表缺口。"""
    for line in (text or "").splitlines():
        head = line.strip()
        if head and head.startswith(_FAILURE_PREFIXES):
            return True
    return False


def _looks_like_gap(text: str) -> bool:
    return looks_like_tool_failure(text)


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
