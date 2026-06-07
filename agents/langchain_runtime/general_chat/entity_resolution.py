"""Stock candidate resolution for the general chat pipeline."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from .entities import KNOWN_A_SHARE_NAMES, StockEntity, extract_stock_codes, resolve_stock_entities


class CandidateStock(BaseModel):
    code: str
    name: str
    market: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: str = "unknown"


class StockResolutionResult(BaseModel):
    entities: list[StockEntity] = Field(default_factory=list)
    candidates: list[CandidateStock] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification: str = ""
    gaps: list[str] = Field(default_factory=list)


CandidateLookup = Callable[[str], list[CandidateStock]]

LOCAL_CANDIDATES: dict[str, list[CandidateStock]] = {
    "长电": [
        CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.92, source="local_seed")
    ],
    "长电科技": [
        CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.98, source="local_seed")
    ],
}


def resolve_stock_candidates(
    message: str,
    decision: Any,
    *,
    candidate_lookup: CandidateLookup | None = None,
) -> StockResolutionResult:
    """Resolve stock mentions into one unambiguous stock entity or ask for clarification."""
    candidate_lookup = candidate_lookup or lookup_stock_candidates
    codes = _dedupe([*getattr(decision, "stock_codes", []), *extract_stock_codes(message)])
    mentions = _dedupe([*getattr(decision, "stock_mentions", []), *extract_probable_stock_mentions(message)])

    if codes:
        return StockResolutionResult(entities=resolve_stock_entities(codes, []), candidates=[])

    if not mentions:
        return StockResolutionResult()

    all_candidates: list[CandidateStock] = []
    gaps: list[str] = []
    for mention in mentions:
        candidates = _dedupe_candidates(candidate_lookup(mention))
        if not candidates:
            gaps.append(f"未能解析股票简称或名称: {mention}")
            continue
        all_candidates.extend(candidates)

    candidates = _dedupe_candidates(all_candidates)
    if not candidates:
        return StockResolutionResult(
            candidates=[],
            needs_clarification=True,
            clarification=f"我识别到 {', '.join(mentions)}，但无法确认对应的 A 股代码，请补充 6 位股票代码。",
            gaps=gaps,
        )

    if len(candidates) == 1 and candidates[0].confidence >= 0.8:
        candidate = candidates[0]
        return StockResolutionResult(
            entities=[
                StockEntity(
                    code=candidate.code,
                    name=candidate.name,
                    confidence=candidate.confidence,
                    source=candidate.source,
                )
            ],
            candidates=candidates,
            gaps=gaps,
        )

    return StockResolutionResult(
        candidates=candidates,
        needs_clarification=True,
        clarification=_build_clarification(mentions, candidates),
        gaps=gaps,
    )


def lookup_stock_candidates(mention: str) -> list[CandidateStock]:
    """Return possible A-share candidates from local seeds first, then MX data text."""
    normalized = (mention or "").strip()
    if not normalized:
        return []

    local = LOCAL_CANDIDATES.get(normalized)
    if local:
        return local

    known_code = KNOWN_A_SHARE_NAMES.get(normalized)
    if known_code:
        return [CandidateStock(code=known_code, name=normalized, confidence=0.96, source="known_name")]

    try:
        from agents.langchain_runtime.tools.mx_data import mx_data_query

        raw = mx_data_query(f"{normalized} A股 股票代码 公司简称")
    except Exception:
        return []
    return _parse_candidates_from_text(raw)


def extract_probable_stock_mentions(text: str) -> list[str]:
    """Extract likely stock names from short Chinese stock questions."""
    text = (text or "").strip()
    if not text:
        return []

    mentions: list[str] = []
    patterns = [
        r"([\u4e00-\u9fa5A-Za-z0-9]{2,12})(?:这个)?股票(?:怎么样|怎样|怎么看|如何|好吗|能买吗|值得|风险)?",
        r"(?:分析|看看|评价|聊聊)(?:一下)?([\u4e00-\u9fa5A-Za-z0-9]{2,12})",
        r"([\u4e00-\u9fa5A-Za-z0-9]{2,12})(?:怎么样|怎样|怎么看|适合|能买吗|值得买吗)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            name = _clean_mention(match.group(1))
            if name:
                mentions.append(name)
    return _dedupe(mentions)


def _parse_candidates_from_text(text: str) -> list[CandidateStock]:
    candidates: list[CandidateStock] = []
    if not text or any(keyword in text for keyword in ["错误", "异常", "未配置", "未返回", "查询失败"]):
        return candidates

    pair_patterns = [
        r"([\u4e00-\u9fa5A-Za-z]{2,20})[（(]((?:00|30|60|68)\d{4})(?:\.(?:SH|SZ))?[）)]",
        r"((?:00|30|60|68)\d{4})(?:\.(SH|SZ))?.{0,16}?([\u4e00-\u9fa5A-Za-z]{2,20})",
    ]
    for pattern in pair_patterns:
        for match in re.finditer(pattern, text):
            if len(match.groups()) == 2:
                name, code = match.group(1), match.group(2)
                market = ""
            else:
                code, market, name = match.group(1), match.group(2) or "", match.group(3)
            candidates.append(CandidateStock(code=code, name=name, market=market, confidence=0.72, source="mx_data"))
    return _dedupe_candidates(candidates)


def _build_clarification(mentions: list[str], candidates: list[CandidateStock]) -> str:
    lines = [f"我识别到 {', '.join(mentions)}，但存在多个可能的股票，请选择要分析的股票："]
    for idx, candidate in enumerate(candidates[:5], start=1):
        label = f"{candidate.name}({candidate.code})"
        market = f" / {candidate.market}" if candidate.market else ""
        lines.append(f"{idx}. {label}{market}")
    return "\n".join(lines)


def _clean_mention(value: str) -> str:
    value = (value or "").strip(" ，。？！：:；;、")
    stop_words = {"这个", "股票", "帮我", "一下", "分析", "看看"}
    for word in stop_words:
        value = value.replace(word, "")
    if len(value) < 2:
        return ""
    return value[:12]


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen = set()
    for value in values:
        normalized = (value or "").strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _dedupe_candidates(candidates: list[CandidateStock]) -> list[CandidateStock]:
    by_code: dict[str, CandidateStock] = {}
    for candidate in candidates:
        code = (candidate.code or "").strip()
        if not code:
            continue
        current = by_code.get(code)
        if current is None or candidate.confidence > current.confidence:
            by_code[code] = candidate
    return sorted(by_code.values(), key=lambda item: item.confidence, reverse=True)
