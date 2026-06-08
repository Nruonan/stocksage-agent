"""Stock entity extraction and lightweight name resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass


STOCK_CODE_RE = re.compile(r"(?:^|[^\d])((?:00|30|60|68)\d{4})(?:$|[^\d])")

KNOWN_A_SHARE_NAMES: dict[str, str] = {
    "贵州茅台": "600519",
    "比亚迪": "002594",
    "宁德时代": "300750",
    "招商银行": "600036",
    "中国平安": "601318",
    "五粮液": "000858",
    "工业富联": "601138",
    "中际旭创": "300308",
    "新易盛": "300502",
    "拓荆科技": "688072",
    "中微公司": "688012",
    "兴业银锡": "000426",
    "银锡矿业": "000426",
    "兴业矿业": "000426",
}


@dataclass(frozen=True)
class StockEntity:
    code: str = ""
    name: str = ""
    confidence: float = 0.0
    source: str = "unknown"


def extract_stock_codes(text: str) -> list[str]:
    seen = set()
    codes = []
    for match in STOCK_CODE_RE.finditer(text or ""):
        code = match.group(1)
        if code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def detect_known_stock_mentions(text: str) -> list[str]:
    mentions = []
    for name in KNOWN_A_SHARE_NAMES:
        if name in (text or ""):
            mentions.append(name)
    return mentions


def resolve_stock_entities(stock_codes: list[str] | None, stock_mentions: list[str] | None) -> list[StockEntity]:
    entities: list[StockEntity] = []
    seen_codes = set()

    for code in stock_codes or []:
        normalized = (code or "").strip()
        if not normalized or normalized in seen_codes:
            continue
        seen_codes.add(normalized)
        entities.append(StockEntity(code=normalized, name=_name_for_code(normalized), confidence=1.0, source="code"))

    for mention in stock_mentions or []:
        name = (mention or "").strip()
        if not name:
            continue
        code = KNOWN_A_SHARE_NAMES.get(name, "")
        if code and code not in seen_codes:
            seen_codes.add(code)
            entities.append(StockEntity(code=code, name=name, confidence=0.95, source="name_map"))
        elif not code:
            entities.append(StockEntity(code="", name=name, confidence=0.2, source="unresolved_name"))

    return entities


def _name_for_code(code: str) -> str:
    for name, known_code in KNOWN_A_SHARE_NAMES.items():
        if known_code == code:
            return name
    return ""
