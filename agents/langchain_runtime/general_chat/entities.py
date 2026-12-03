"""Stock entity extraction and lightweight name resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass


# 沪市主板 60 / 科创板 68 / 深市主板 00 / 创业板 30 / 北交所 83·87·88·43
# 用前后向断言而不是消费边界字符，避免「600519比亚迪」这类连写漏掉后一个
STOCK_CODE_RE = re.compile(r"(?<!\d)((?:00|30|60|68|83|87|88|43)\d{4})(?!\d)")

# 个股页发起对话时 chat_service 注入的上下文前缀，属上下文而非用户输入
STOCK_PREFIX_RE = re.compile(r"^\[股票:\s*([^\]]*?)\s*\((\d{6})\)\]\s*")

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


def find_stock_code(text: str) -> str:
    """取文本中第一个有效 A 股代码；无则返回空串。"""
    match = STOCK_CODE_RE.search(text or "")
    return match.group(1) if match else ""


def find_stock_code_in_history(history: list | None) -> str:
    """从最近一条含 6 位代码的用户消息回填标的。

    快通道（general_chat）与 analysis 通道共用，避免两条链路对"它财务怎么样"
    这类追问给出不同行为。
    """
    for item in reversed(history or []):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        code = find_stock_code(str(item.get("content") or ""))
        if code:
            return code
    return ""


def split_stock_prefix(message: str) -> tuple[str, "StockEntity | None"]:
    """剥离 `[股票: 名称(代码)]` 前缀，返回（用户正文, 页面标的）。

    前缀是会话上下文而非用户输入，留在正文里会让实体解析把页面标的
    当成提问标的（个股页问"比亚迪呢"会拿茅台的数据回答）。
    """
    text = message or ""
    match = STOCK_PREFIX_RE.match(text)
    if not match:
        return text, None
    body = text[match.end() :].strip()
    entity = StockEntity(
        code=match.group(2),
        name=match.group(1).strip(),
        confidence=0.9,
        source="page_context",
    )
    # 用户只发了前缀（极端情况）时保留原文，避免送空消息给规划器
    return (body or text), entity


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
