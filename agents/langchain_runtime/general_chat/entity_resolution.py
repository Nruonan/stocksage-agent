"""Stock candidate resolution for the general chat pipeline."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from .entities import StockEntity, detect_known_stock_mentions, extract_stock_codes
from .stock_resolver import CandidateStock, candidate_for_code, lookup_stock_candidates


class StockResolutionResult(BaseModel):
    entities: list[StockEntity] = Field(default_factory=list)
    candidates: list[CandidateStock] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification: str = ""
    gaps: list[str] = Field(default_factory=list)


CandidateLookup = Callable[[str], list[CandidateStock]]


def resolve_stock_candidates(
    message: str,
    decision: Any,
    *,
    candidate_lookup: CandidateLookup | None = None,
) -> StockResolutionResult:
    """Resolve stock mentions into one unambiguous stock entity or ask for clarification."""
    candidate_lookup = candidate_lookup or lookup_stock_candidates
    codes = _dedupe([*getattr(decision, "stock_codes", []), *extract_stock_codes(message)])
    mentions = _dedupe(
        [
            *getattr(decision, "stock_mentions", []),
            *extract_probable_stock_mentions(message),
            # 已知股票名是确定性信号，不能只依赖规划器的语义抽取（"比亚迪呢"这类短追问）
            *detect_known_stock_mentions(message),
        ]
    )

    if codes:
        entities = _entities_for_codes(codes, message)
        # 代码与名称并存时不能直接丢弃名称：`[股票: 贵州茅台(600519)] 比亚迪呢`
        # 会变成"用茅台的财务数据回答比亚迪"
        extra_entities, extra_gaps, ambiguous = _resolve_mentions(
            mentions, candidate_lookup, {entity.code for entity in entities}
        )
        entities.extend(extra_entities)
        if ambiguous:
            return StockResolutionResult(
                entities=entities,
                candidates=ambiguous,
                needs_clarification=True,
                clarification=_build_clarification(mentions, ambiguous),
                gaps=extra_gaps,
            )
        return StockResolutionResult(entities=entities, candidates=[], gaps=extra_gaps)

    if not mentions:
        return StockResolutionResult()

    all_candidates: list[CandidateStock] = []
    gaps: list[str] = []
    for mention in mentions:
        candidates = _lookup_candidates_with_variants(mention, candidate_lookup)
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


def _resolve_mentions(
    mentions: list[str],
    candidate_lookup: CandidateLookup,
    known_codes: set[str],
) -> tuple[list[StockEntity], list[str], list[CandidateStock]]:
    """解析名称，返回 (新增实体, 缺口, 需澄清候选)；已被代码覆盖的标的跳过。"""
    entities: list[StockEntity] = []
    gaps: list[str] = []
    ambiguous: list[CandidateStock] = []
    for mention in mentions:
        candidates = _lookup_candidates_with_variants(mention, candidate_lookup)
        if not candidates:
            gaps.append(f"未能解析股票简称或名称: {mention}")
            continue
        candidates = [item for item in candidates if item.code not in known_codes]
        if not candidates:
            continue
        if len(candidates) == 1 and candidates[0].confidence >= 0.8:
            candidate = candidates[0]
            known_codes.add(candidate.code)
            entities.append(
                StockEntity(
                    code=candidate.code,
                    name=candidate.name,
                    confidence=candidate.confidence,
                    source=candidate.source,
                )
            )
            continue
        ambiguous.extend(candidates)
    return entities, gaps, ambiguous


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
    leading_markers = [
        "今天",
        "现在",
        "当前",
        "最近",
        "最新",
        "近期",
        "今年",
        "年内",
        "今日",
        "明天",
        "昨天",
    ]
    changed = True
    while changed:
        changed = False
        for marker in leading_markers:
            if value.startswith(marker) and len(value) > len(marker) + 1:
                value = value[len(marker) :]
                changed = True
    for marker in ["今年", "走势", "趋势", "我想", "下周", "买进", "买入", "怎么样", "怎么看", "表现", "行情"]:
        if marker in value:
            value = value.split(marker, 1)[0]
    if len(value) < 2:
        return ""
    return value[:12]


def _lookup_candidates_with_variants(mention: str, candidate_lookup: CandidateLookup) -> list[CandidateStock]:
    variants = _dedupe([_clean_mention(mention), mention])
    all_candidates: list[CandidateStock] = []
    for variant in variants:
        all_candidates.extend(candidate_lookup(variant))
        if all_candidates:
            break
    return _dedupe_candidates(all_candidates)


def _entities_for_codes(codes: list[str], text: str = "") -> list[StockEntity]:
    entities: list[StockEntity] = []
    seen = set()
    for code in codes:
        normalized = (code or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        candidate = candidate_for_code(normalized)
        if candidate:
            entities.append(
                StockEntity(
                    code=candidate.code,
                    name=candidate.name,
                    confidence=candidate.confidence,
                    source=candidate.source,
                )
            )
        else:
            entities.append(StockEntity(code=normalized, name=_name_near_code(text, normalized), confidence=1.0, source="code"))
    return entities


def _name_near_code(text: str, code: str) -> str:
    pattern = rf"([\u4e00-\u9fa5A-Za-z0-9·]{{2,20}})[（(]{re.escape(code)}[）)]"
    match = re.search(pattern, text or "")
    if not match:
        return ""
    return _clean_mention(match.group(1))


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
