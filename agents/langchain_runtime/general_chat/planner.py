"""Semantic intent planning for general financial chat."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from agents.langchain_runtime.context import compact_history
from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings

from .entities import detect_known_stock_mentions, extract_stock_codes
from .entity_resolution import extract_probable_stock_mentions
from .prompts import PLANNER_PROMPT


class PlannerDecision(BaseModel):
    target_type: str = "general_chat"
    targets: list[str] = Field(default_factory=list)
    answer_mode: str = "chat"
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
        messages.extend(compact_history(history or [], max_messages=4, max_chars=2000))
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
        return _merge_strong_signals(decision, strong, selected_tools=selected_tools)
    except Exception:
        return strong


def strong_signal_decision(message: str, selected_tools: list[str] | None = None) -> PlannerDecision:
    text = message or ""
    lowered = text.lower()
    codes = extract_stock_codes(text)
    mentions = _dedupe([*detect_known_stock_mentions(text), *extract_probable_stock_mentions(text)])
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
        needs_current_time=current_context or stock_entity or market_like_intent,
        needs_stock_resolution=target_type == "single_stock" and bool(mentions and not codes),
        needs_web_search=market_like_intent or (target_type == "concept" and current_context),
        needs_market_data=stock_entity or target_type in {"sector", "industry", "index", "fund", "market"},
        needs_financial_data=stock_entity or target_type in {"sector", "industry", "fund"},
        needs_sentiment=stock_entity or target_type in {"sector", "industry", "market", "macro"},
        needs_advisor=stock_entity or target_type in {"sector", "industry", "index", "fund", "market", "macro"},
        needs_buffett="buffett" in set(selected_tools or []),
        stock_mentions=mentions,
        stock_codes=codes,
        missing_fields=["stock_code"] if target_type == "single_stock" and mentions and not codes else [],
        confidence=0.62 if market_like_intent else 0.55 if stock_intent else 0.45 if mentions or codes or explicit_time else 0.35,
        reason="由强确定信号生成的 fallback 计划。",
    )
    return PlannerDecision.model_validate(_repair_planner_consistency(decision.model_dump()))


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
) -> PlannerDecision:
    data = decision.model_dump()
    data["target_type"] = decision.target_type if decision.target_type != "general_chat" else strong.target_type
    data["targets"] = _dedupe([*decision.targets, *strong.targets])
    data["answer_mode"] = decision.answer_mode if decision.answer_mode != "chat" else strong.answer_mode
    data["needs_current_time"] = decision.needs_current_time or strong.needs_current_time
    data["needs_stock_resolution"] = decision.needs_stock_resolution or (
        strong.needs_stock_resolution and not decision.stock_codes
    )
    # If the LLM planner returned valid JSON, its tool/data needs are authoritative.
    # Deterministic signals only fill entities and time context; they are not the primary router.
    data["needs_web_search"] = decision.needs_web_search
    data["needs_market_data"] = decision.needs_market_data
    data["needs_financial_data"] = decision.needs_financial_data
    data["needs_sentiment"] = decision.needs_sentiment
    data["needs_advisor"] = decision.needs_advisor
    data["stock_codes"] = _dedupe([*decision.stock_codes, *strong.stock_codes])
    data["stock_mentions"] = _dedupe([*decision.stock_mentions, *strong.stock_mentions])
    if "buffett" not in set(selected_tools or []):
        data["needs_buffett"] = False
    data = _repair_planner_consistency(data)
    return PlannerDecision.model_validate(data)


def _repair_planner_consistency(data: dict[str, Any]) -> dict[str, Any]:
    """Repair contradictory LLM plans without replacing semantic routing."""
    target_type = data.get("target_type")
    answer_mode = data.get("answer_mode")
    topic_type = data.get("topic_type") or ""
    has_stock_target = bool(data.get("stock_codes") or data.get("stock_mentions") or data.get("targets"))
    is_single_stock_analysis = target_type == "single_stock" and (
        answer_mode == "stock_analysis" or "stock" in topic_type or has_stock_target
    )
    if is_single_stock_analysis:
        data["needs_current_time"] = True
        data["needs_market_data"] = True
        data["needs_financial_data"] = True
        data["needs_sentiment"] = True
        data["needs_advisor"] = True
        if data.get("stock_mentions") and not data.get("stock_codes"):
            missing_fields = list(data.get("missing_fields") or [])
            if "stock_code" not in missing_fields:
                missing_fields.append("stock_code")
            data["missing_fields"] = missing_fields
    return data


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
