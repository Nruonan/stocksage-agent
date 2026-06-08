"""Layered A-share stock resolver for general chat."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field


class CandidateStock(BaseModel):
    code: str
    name: str
    market: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: str = "unknown"
    matched_by: str = ""


@dataclass(frozen=True)
class StockSeed:
    code: str
    name: str
    market: str
    aliases: tuple[str, ...]
    pinyin: str
    initials: str


SEED_STOCKS: tuple[StockSeed, ...] = (
    StockSeed("600519", "贵州茅台", "SH", ("茅台", "贵州茅台"), "guizhoumaotai", "gzmt"),
    StockSeed("000858", "五粮液", "SZ", ("五粮液",), "wuliangye", "wly"),
    StockSeed("002594", "比亚迪", "SZ", ("比亚迪", "BYD"), "biyadi", "byd"),
    StockSeed("300750", "宁德时代", "SZ", ("宁德", "宁王", "宁德时代"), "ningdeshidai", "ndsd"),
    StockSeed("600036", "招商银行", "SH", ("招行", "招商银行"), "zhaoshangyinhang", "zsyh"),
    StockSeed("601318", "中国平安", "SH", ("平安", "中国平安"), "zhongguopingan", "zgpa"),
    StockSeed("601138", "工业富联", "SH", ("工业富联", "富联"), "gongyefulian", "gyfl"),
    StockSeed("300308", "中际旭创", "SZ", ("中际旭创", "旭创"), "zhongjixuchuang", "zjxc"),
    StockSeed("300502", "新易盛", "SZ", ("新易盛",), "xinyisheng", "xys"),
    StockSeed("688072", "拓荆科技", "SH", ("拓荆", "拓荆科技"), "tuojingkeji", "tjkj"),
    StockSeed("688012", "中微公司", "SH", ("中微", "中微公司"), "zhongweigongsi", "zwgs"),
    StockSeed("600584", "长电科技", "SH", ("长电", "长电科技"), "changdiankeji", "cdkj"),
    StockSeed("002156", "通富微电", "SZ", ("通富", "通富微电"), "tongfuweidian", "tfwd"),
    StockSeed("300059", "东方财富", "SZ", ("东财", "东方财富"), "dongfangcaifu", "dfcf"),
    StockSeed("000426", "兴业银锡", "SZ", ("兴业银锡", "银锡矿业", "兴业矿业"), "xingyeyinxi", "xyyx"),
)


def lookup_stock_candidates(mention: str) -> list[CandidateStock]:
    """Resolve code/name/alias/pinyin through local universe, then MX formatted text."""
    normalized = _normalize_query(mention)
    if not normalized:
        return []

    local = _lookup_local_candidates(normalized)
    if local:
        return local

    return _lookup_mx_candidates(normalized)


def candidate_for_code(code: str) -> CandidateStock | None:
    normalized = (code or "").strip()
    for seed in SEED_STOCKS:
        if seed.code == normalized:
            return _candidate(seed, 1.0, "local_universe", "code")
    return None


def _lookup_local_candidates(query: str) -> list[CandidateStock]:
    scored: list[CandidateStock] = []
    lower = query.lower()
    for seed in SEED_STOCKS:
        score, matched_by = _score_seed(seed, lower)
        if score > 0:
            scored.append(_candidate(seed, score, "local_universe", matched_by))
    return _dedupe_candidates(scored)


def _score_seed(seed: StockSeed, query: str) -> tuple[float, str]:
    aliases = tuple(_normalize_query(alias).lower() for alias in seed.aliases)
    name = _normalize_query(seed.name).lower()
    if query == seed.code:
        return 1.0, "code"
    if query == name:
        return 0.99, "name"
    if query in aliases:
        return 0.96, "alias"
    if query == seed.pinyin:
        return 0.94, "pinyin"
    if query == seed.initials:
        return 0.92, "initials"
    if len(query) >= 2 and (query in name or any(query in alias for alias in aliases)):
        return 0.78, "fuzzy_name"
    if len(query) >= 3 and seed.pinyin.startswith(query):
        return 0.72, "pinyin_prefix"
    return 0.0, ""


def _lookup_mx_candidates(query: str) -> list[CandidateStock]:
    try:
        from agents.langchain_runtime.tools.mx_data import mx_data_query

        raw = mx_data_query(f"{query} A股 股票代码 公司简称")
    except Exception:
        return []
    return parse_candidates_from_text(raw)


def parse_candidates_from_text(text: str) -> list[CandidateStock]:
    candidates: list[CandidateStock] = []
    if not text or any(keyword in text for keyword in ["错误", "异常", "未配置", "未返回", "查询失败"]):
        return candidates

    pair_patterns = [
        r"([\u4e00-\u9fa5A-Za-z]{2,20})[（(]((?:00|30|60|68)\d{4})(?:\.(SH|SZ))?[）)]",
        r"((?:00|30|60|68)\d{4})(?:\.(SH|SZ))?.{0,24}?([\u4e00-\u9fa5A-Za-z]{2,20})",
        r"\|\s*((?:00|30|60|68)\d{4})\s*\|\s*([\u4e00-\u9fa5A-Za-z]{2,20})\s*\|",
    ]
    for pattern in pair_patterns:
        for match in re.finditer(pattern, text):
            groups = match.groups()
            if len(groups) == 2:
                code, name = groups
                market = ""
            elif groups[0] and re.match(r"^(?:00|30|60|68)\d{4}$", groups[0]):
                code, market, name = groups[0], groups[1] or "", groups[2]
            else:
                name, code, market = groups[0], groups[1], groups[2] or ""
            candidates.append(
                CandidateStock(
                    code=code,
                    name=name,
                    market=market,
                    confidence=0.72,
                    source="mx_data",
                    matched_by="mx_text",
                )
            )
    return _dedupe_candidates(candidates)


def _candidate(seed: StockSeed, confidence: float, source: str, matched_by: str) -> CandidateStock:
    return CandidateStock(
        code=seed.code,
        name=seed.name,
        market=seed.market,
        confidence=confidence,
        source=source,
        matched_by=matched_by,
    )


def _normalize_query(value: str) -> str:
    return re.sub(r"\s+", "", (value or "").strip(" ，。？！：:；;、()（）")).strip()


def _dedupe_candidates(candidates: list[CandidateStock]) -> list[CandidateStock]:
    by_code: dict[str, CandidateStock] = {}
    for candidate in candidates:
        code = (candidate.code or "").strip()
        if not code:
            continue
        current = by_code.get(code)
        if current is None or candidate.confidence > current.confidence:
            by_code[code] = candidate
    return sorted(by_code.values(), key=lambda item: (-item.confidence, item.code))
