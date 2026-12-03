"""Semantic intent planning for general financial chat."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.core.slots import SLOT_TOOLS, EvidenceSlot
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings

from .entities import detect_known_stock_mentions, extract_stock_codes
from .entity_resolution import extract_probable_stock_mentions
from .prompts import PLANNER_PROMPT


# 槽位在计划里的固定顺序：先确定标的与时点，再取行情/财务，最后才是衍生判断
SLOT_ORDER: tuple[str, ...] = ("entity", "time", "quote", "financial", "sentiment", "web", "advisor", "buffett")

_QUOTE_TERMS = (
    "股价", "价格", "行情", "涨跌", "走势", "表现", "成交", "换手", "估值", "市盈", "市净",
    "pe", "pb", "市值", "多少钱", "收盘", "开盘", "新高", "新低", "涨停", "跌停", "点位",
    "price", "quote", "performance", "valuation", "trend", "trading", "trade",
)
_FINANCIAL_TERMS = (
    "财务", "财报", "业绩", "营收", "收入", "净利润", "利润", "毛利", "亏损", "亏了", "扣非",
    "roe", "eps", "现金流", "负债", "资产负债", "净利率", "毛利率", "基本盘", "报表", "预增", "预亏",
    "financial", "earnings", "revenue", "profit", "margin",
)
_SENTIMENT_TERMS = (
    "新闻", "公告", "研报", "舆情", "消息", "雷", "负面", "利好", "利空", "评级", "调研", "披露",
    "sentiment", "news", "announcement", "rating",
)
_WEB_TERMS = (
    "宏观", "政策", "行业", "板块", "赛道", "海外", "美联储", "降息", "加息", "汇率", "通胀",
    "cpi", "pmi", "景气", "地缘", "大宗", "出口", "关税", "监管", "证监会", "资金面",
)
# 判断类问题才需要投资参考（advisor），纯数据问题不该拉动 LLM 生成建议
_JUDGEMENT_TERMS = (
    "分析", "怎么看", "怎么样", "怎样", "值得", "能买", "买吗", "上车", "建议", "推荐",
    "风险", "机会", "性价比", "目标价", "止损", "仓位", "投资价值", "该不该", "评估",
    "判断", "看法", "强不强", "稳不稳", "贵不贵",
)

# 这些词会被"疑似股票名"抽取误判成标的，先滤掉，避免"大盘/宏观"问题被当成个股追问代码
_NON_STOCK_MENTIONS = frozenset(
    {"大盘", "A股", "股市", "市场", "指数", "宏观", "宏观政策", "政策", "行业", "板块", "赛道"}
)


class PlannerDecision(BaseModel):
    """规划器输出：语义路由 + 证据槽位 + 回答形态。

    `slots` / `answer_shape` 是唯一权威；`needs_*` 是由槽位派生的兼容视图，
    仍接受旧调用方传入（传了且没给 slots 时按 must 反推槽位），但不再被规划逻辑直接改写。
    """

    target_type: str = "general_chat"
    targets: list[str] = Field(default_factory=list)
    answer_mode: str = "chat"
    answer_shape: str = "chat"
    slots: list[EvidenceSlot] = Field(default_factory=list)
    needs_current_time: bool = False
    needs_web_search: bool = False
    needs_stock_resolution: bool = False
    needs_market_data: bool = False
    needs_financial_data: bool = False
    needs_sentiment: bool = False
    needs_advisor: bool = False
    needs_buffett: bool = False
    stock_mentions: list[str] = Field(default_factory=list)
    stock_codes: list[str] = Field(default_factory=list)
    topic_type: str = "general_finance"
    missing_fields: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reason: str = ""

    def model_post_init(self, __context: Any) -> None:
        if self.target_type == "general_chat" and (self.stock_codes or self.stock_mentions):
            self.target_type = "single_stock"
        if not self.targets and self.target_type == "single_stock":
            self.targets = _dedupe([*self.stock_mentions, *self.stock_codes])
        if self.answer_mode == "chat" and self.target_type == "single_stock":
            self.answer_mode = "stock_analysis"
        self.slots = _normalize_slots(self.slots)
        if not self.slots:
            self.slots = _slots_from_legacy_flags(self)
        self._sync_legacy_flags()
        if not self.answer_shape or self.answer_shape == "chat":
            self.answer_shape = _answer_shape_for_target(
                self.target_type, judgement="stock" in self.topic_type
            )

    def slot_priority(self, slot_id: str) -> str:
        for slot in self.slots:
            if slot.id == slot_id:
                return slot.priority
        return ""

    def has_slot(self, slot_id: str) -> bool:
        return bool(self.slot_priority(slot_id))

    def _sync_legacy_flags(self) -> None:
        self.needs_stock_resolution = self.has_slot("entity")
        self.needs_current_time = self.has_slot("time")
        self.needs_market_data = self.has_slot("quote") or self.has_slot("financial")
        self.needs_financial_data = self.has_slot("financial")
        self.needs_sentiment = self.has_slot("sentiment")
        self.needs_web_search = self.has_slot("web")
        self.needs_advisor = self.has_slot("advisor")
        self.needs_buffett = self.has_slot("buffett")


def plan_general_chat(
    message: str,
    history: list[dict] | None = None,
    selected_tools: list[str] | None = None,
) -> PlannerDecision:
    """Return a semantic tool plan decision. Falls back to strong signals if the model is unavailable."""
    strong = strong_signal_decision(message, selected_tools=selected_tools)
    try:
        settings = resolve_llm_settings(temperature=0, max_tokens=700)
        model = create_chat_model(streaming=False, settings=settings)
        messages: list[dict[str, str]] = [{"role": "system", "content": PLANNER_PROMPT}]
        messages.extend(compact_history(history or [], profile="planner"))
        messages.append(
            {
                "role": "user",
                "content": (
                    f"用户问题：{message}\n"
                    f"用户显式启用工具：{', '.join(selected_tools or []) or '无'}\n"
                    "请输出工具规划 JSON。"
                ),
            }
        )
        result = model.invoke(messages)
        decision = _parse_planner_json(final_text_from_result(result))
        if decision is None:
            return strong
        return _merge_strong_signals(
            decision, strong, selected_tools=selected_tools, message=message
        )
    except Exception:
        return strong


def strong_signal_decision(message: str, selected_tools: list[str] | None = None) -> PlannerDecision:
    text = message or ""
    lowered = text.lower()
    codes = extract_stock_codes(text)
    # 已知股票名优先；没有已知名时才用正则猜名字，避免"和毛利率"这类片段被当成标的
    known_mentions = detect_known_stock_mentions(text)
    mentions = _filter_non_stock_mentions(
        _dedupe(known_mentions or extract_probable_stock_mentions(text))
    )
    date_terms = ["今天", "现在", "当前", "最近", "最新", "今年", "近期"]
    english_date_terms = ["today", "now", "current", "recent", "latest", "this year", "ytd"]
    explicit_time = any(term in text for term in date_terms) or any(term in lowered for term in english_date_terms)
    target_type, targets = _classify_target(text, codes, mentions)
    stock_entity = target_type == "single_stock" and bool(codes or mentions or targets)
    stock_intent = stock_entity and _looks_like_stock_analysis(text)
    market_like_intent = target_type in {"sector", "industry", "index", "fund", "market", "macro"}
    current_context = explicit_time or _looks_like_current_market_question(text)
    decision = PlannerDecision(
        target_type=target_type,
        targets=targets,
        answer_mode=_answer_mode_for_target(target_type, text),
        answer_shape=_answer_shape_for_target(
            target_type, judgement=_contains_any(lowered, _JUDGEMENT_TERMS)
        ),
        slots=_slots_for_question(
            target_type=target_type,
            text=text,
            codes=codes,
            mentions=mentions,
            selected_tools=selected_tools or [],
            current_context=current_context,
            market_like_intent=market_like_intent,
        ),
        stock_mentions=mentions,
        stock_codes=codes,
        missing_fields=["stock_code"] if target_type == "single_stock" and mentions and not codes else [],
        confidence=0.62 if market_like_intent else 0.55 if stock_intent else 0.45 if mentions or codes or explicit_time else 0.35,
        reason="由强确定信号生成的 fallback 计划。",
    )
    return decision


def _parse_planner_json(raw: str) -> PlannerDecision | None:
    if not raw:
        return None
    text = raw.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        parsed: Any = json.loads(text)
        return PlannerDecision.model_validate(parsed)
    except Exception:
        return None


def _merge_strong_signals(
    decision: PlannerDecision,
    strong: PlannerDecision,
    selected_tools: list[str] | None = None,
    message: str = "",
) -> PlannerDecision:
    data = decision.model_dump()
    data["target_type"] = decision.target_type if decision.target_type != "general_chat" else strong.target_type
    data["targets"] = _dedupe([*decision.targets, *strong.targets])
    data["answer_mode"] = decision.answer_mode if decision.answer_mode != "chat" else strong.answer_mode
    # LLM 给了槽位就以它为准；没给才用确定性信号兜底（不再反过来把确定性需求种进 LLM 结论）
    if not decision.slots:
        data["slots"] = [slot.model_dump() for slot in strong.slots]
    data["stock_codes"] = _dedupe([*decision.stock_codes, *strong.stock_codes])
    data["stock_mentions"] = _dedupe([*decision.stock_mentions, *strong.stock_mentions])
    if "buffett" not in set(selected_tools or []):
        # 未启用 buffett 时连兼容视图一起清掉，否则 slots 走 legacy 反推会把 buffett 又加回 must
        data["slots"] = [slot for slot in data["slots"] if slot.get("id") != "buffett"]
        data["needs_buffett"] = False
    data = _repair_planner_consistency(data, message)
    return PlannerDecision.model_validate(data)


def _repair_planner_consistency(data: dict[str, Any], message: str = "") -> dict[str, Any]:
    """补全自相矛盾的 LLM 计划：按问题语义推导槽位，而不是把所有需求置 True。"""
    target_type = data.get("target_type")
    answer_mode = data.get("answer_mode")
    topic_type = data.get("topic_type") or ""
    has_stock_target = bool(data.get("stock_codes") or data.get("stock_mentions") or data.get("targets"))
    is_single_stock_analysis = target_type == "single_stock" and (
        answer_mode == "stock_analysis" or "stock" in topic_type or has_stock_target
    )
    if is_single_stock_analysis:
        if not data.get("slots"):
            data["slots"] = [
                slot.model_dump()
                for slot in _slots_for_question(
                    target_type="single_stock",
                    text=message,
                    codes=list(data.get("stock_codes") or []),
                    mentions=list(data.get("stock_mentions") or []),
                    selected_tools=[],
                    current_context=True,
                    market_like_intent=False,
                )
            ]
        if not data.get("answer_shape") or data.get("answer_shape") == "chat":
            data["answer_shape"] = _answer_shape_for_target(
                target_type, judgement="stock" in topic_type
            )
        if data.get("stock_mentions") and not data.get("stock_codes"):
            missing_fields = list(data.get("missing_fields") or [])
            if "stock_code" not in missing_fields:
                missing_fields.append("stock_code")
            data["missing_fields"] = missing_fields
    return data


def _normalize_slots(slots: list[EvidenceSlot]) -> list[EvidenceSlot]:
    """去重、丢弃未知槽位 id，并按固定顺序排序。"""
    seen: dict[str, EvidenceSlot] = {}
    for slot in slots or []:
        slot_id = (slot.id or "").strip()
        if slot_id not in SLOT_TOOLS or slot_id in seen:
            continue
        seen[slot_id] = slot.model_copy(update={"id": slot_id})
    return sorted(seen.values(), key=lambda item: SLOT_ORDER.index(item.id))


def _slots_from_legacy_flags(decision: PlannerDecision) -> list[EvidenceSlot]:
    """旧调用方只传 needs_* 时按 must 反推槽位，保持原有计划不变。"""
    mapping = {
        "entity": decision.needs_stock_resolution,
        "time": decision.needs_current_time,
        "quote": decision.needs_market_data,
        "financial": decision.needs_financial_data,
        "sentiment": decision.needs_sentiment,
        "web": decision.needs_web_search,
        "advisor": decision.needs_advisor,
        "buffett": decision.needs_buffett,
    }
    return [EvidenceSlot(id=slot_id, priority="must") for slot_id, on in mapping.items() if on]


def _slots_for_question(
    *,
    target_type: str,
    text: str,
    codes: list[str],
    mentions: list[str],
    selected_tools: list[str],
    current_context: bool,
    market_like_intent: bool,
) -> list[EvidenceSlot]:
    """按问题语义推导槽位与优先级（确定性兜底路径）。"""
    lowered = (text or "").lower()
    wants = {
        "quote": _contains_any(lowered, _QUOTE_TERMS),
        "financial": _contains_any(lowered, _FINANCIAL_TERMS),
        "sentiment": _contains_any(lowered, _SENTIMENT_TERMS),
        "web": _contains_any(lowered, _WEB_TERMS),
        "judgement": _contains_any(lowered, _JUDGEMENT_TERMS),
    }
    slots: list[EvidenceSlot] = []
    stock_entity = target_type == "single_stock" and bool(codes or mentions)

    if stock_entity and mentions and not codes:
        slots.append(EvidenceSlot(id="entity", priority="must"))
    if current_context or stock_entity or market_like_intent:
        slots.append(EvidenceSlot(id="time", priority="must"))
    if "buffett" in set(selected_tools):
        slots.append(EvidenceSlot(id="buffett", priority="must"))

    if target_type == "single_stock":
        # 行情是任何个股回答的基线，一律 must；财务/舆情/参考按问题裁剪
        slots.append(EvidenceSlot(id="quote", priority="must"))
        if wants["financial"]:
            slots.append(EvidenceSlot(id="financial", priority="must"))
        elif wants["judgement"]:
            slots.append(EvidenceSlot(id="financial", priority="if_ok"))
        if wants["sentiment"]:
            slots.append(EvidenceSlot(id="sentiment", priority="must"))
        elif wants["judgement"]:
            slots.append(EvidenceSlot(id="sentiment", priority="if_ok"))
        if wants["web"]:
            slots.append(EvidenceSlot(id="web", priority="if_ok"))
        if wants["judgement"]:
            slots.append(EvidenceSlot(id="advisor", priority="must"))
    elif target_type in {"sector", "industry", "index", "fund", "market"}:
        slots.append(EvidenceSlot(id="quote", priority="must"))
        if target_type in {"sector", "industry", "fund"}:
            slots.append(EvidenceSlot(id="financial", priority="must"))
        if wants["web"] or target_type in {"market"}:
            slots.append(EvidenceSlot(id="web", priority="must"))
        if wants["sentiment"]:
            slots.append(EvidenceSlot(id="sentiment", priority="if_ok"))
        if wants["judgement"]:
            slots.append(EvidenceSlot(id="advisor", priority="if_ok"))
    elif target_type == "macro":
        slots.append(EvidenceSlot(id="web", priority="must"))
        if wants["sentiment"]:
            slots.append(EvidenceSlot(id="sentiment", priority="if_ok"))
        if wants["judgement"]:
            slots.append(EvidenceSlot(id="advisor", priority="if_ok"))
    elif target_type == "concept" and wants["web"]:
        slots.append(EvidenceSlot(id="web", priority="if_ok"))
    return _normalize_slots(slots)


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _answer_shape_for_target(target_type: str, judgement: bool = False) -> str:
    if target_type == "single_stock":
        return "stock_analysis" if judgement else "quick_quote"
    if target_type in {"sector", "industry", "index", "fund", "market", "macro"}:
        return "research"
    if target_type == "concept":
        return "explain"
    return "chat"


def _classify_target(text: str, codes: list[str], mentions: list[str]) -> tuple[str, list[str]]:
    normalized = text or ""
    if codes:
        return "single_stock", _dedupe([*mentions, *codes])

    sector_match = re_search_first(
        [
            r"([\u4e00-\u9fa5A-Za-z0-9]{2,16})(?:板块|行业|赛道)(?:最近|今天|现在|当前|怎么看|怎么样|行情|估值|景气)?",
            r"(?:怎么看|分析|聊聊)([\u4e00-\u9fa5A-Za-z0-9]{2,16})(?:板块|行业|赛道)",
        ],
        normalized,
    )
    if sector_match:
        target = _strip_target_suffix(sector_match)
        target_type = "industry" if "行业" in normalized or "赛道" in normalized else "sector"
        return target_type, [target]

    index_match = re_search_first(
        [
            r"(沪深300|中证500|中证1000|上证指数|深证成指|创业板指|科创50|上证50)",
            r"([\u4e00-\u9fa5A-Za-z0-9]{2,16})(?:指数)",
        ],
        normalized,
    )
    if index_match:
        return "index", [_strip_target_suffix(index_match)]

    fund_match = re_search_first(
        [
            r"([\u4e00-\u9fa5A-Za-z0-9]{2,20})(?:基金|ETF|etf)",
            r"((?:ETF|etf)[\u4e00-\u9fa5A-Za-z0-9]{0,16})",
        ],
        normalized,
    )
    if fund_match:
        target = fund_match if "基金" in fund_match or "ETF" in fund_match.upper() else f"{fund_match}基金"
        return "fund", [target]

    if mentions:
        return "single_stock", _dedupe([*mentions, *codes])

    if any(term in normalized for term in ["大盘", "A股", "市场", "指数整体", "风险偏好"]):
        return "market", ["A股市场"]
    if any(term in normalized for term in ["降息", "加息", "汇率", "通胀", "CPI", "PMI", "政策", "宏观"]):
        return "macro", ["宏观"]
    if _looks_like_concept_question(normalized):
        return "concept", []
    return "general_chat", []


def re_search_first(patterns: list[str], text: str) -> str:
    import re

    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return (match.group(1) or "").strip()
    return ""


def _strip_target_suffix(value: str) -> str:
    return (value or "").replace("板块", "").replace("行业", "").replace("赛道", "").replace("指数", "").strip()


def _looks_like_concept_question(text: str) -> bool:
    concept_terms = ["是什么", "什么意思", "怎么理解", "解释一下", "含义", "概念", "原理"]
    return any(term in text for term in concept_terms)


def _looks_like_current_market_question(text: str) -> bool:
    normalized = (text or "").lower()
    return any(
        term in normalized
        for term in [
            "走势",
            "行情",
            "估值",
            "涨跌",
            "表现",
            "交易",
            "盘中",
            "景气",
            "风险",
            "机会",
            "怎么看",
            "怎么样",
            "performance",
            "price action",
            "trading",
            "trade",
        ]
    )


def _answer_mode_for_target(target_type: str, text: str) -> str:
    if target_type == "concept":
        return "explain"
    if target_type in {"sector", "industry", "index", "fund", "market", "macro"}:
        return "research"
    if target_type == "single_stock":
        return "stock_analysis"
    return "chat"


def _looks_like_stock_analysis(text: str) -> bool:
    if not text:
        return False
    normalized = text.lower()
    intent_terms = [
        "股票",
        "怎样",
        "怎么样",
        "怎么看",
        "能买吗",
        "买吗",
        "适合",
        "值得",
        "风险",
        "投资",
        "价格",
        "股价",
        "走势",
        "表现",
        "交易",
        "盘中",
        "强不强",
        "涨跌",
        "涨跌幅",
        "今年",
        "年内",
        "今年以来",
        "今天",
        "现在",
        "当前",
        "最近",
        "最新",
        "估值",
        "行情",
        "财务",
        "财报",
        "业绩",
        "亏损",
        "亏了",
        "利润",
        "净利润",
        "营收",
        "新闻",
        "公告",
        "研报",
        "today",
        "now",
        "current",
        "recent",
        "latest",
        "performance",
        "price action",
        "trading",
        "trade",
        "trend",
        "quote",
        "price",
        "valuation",
        "financial",
        "news",
        "sentiment",
    ]
    return any(term in normalized for term in intent_terms)


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        normalized = (value or "").strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _filter_non_stock_mentions(mentions: list[str]) -> list[str]:
    return [name for name in mentions if name and name not in _NON_STOCK_MENTIONS]
