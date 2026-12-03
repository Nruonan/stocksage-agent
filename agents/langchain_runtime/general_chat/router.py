"""Deterministic intent router — runs before the LLM planner.

目标：闲聊与概念解释不进入 planner + 工具链，直接合成回答。
判定全部为确定性规则，不调用 LLM；置信度不足时由调用方回落 planner。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .entities import detect_known_stock_mentions, extract_stock_codes

# 低于该置信度时调用方必须回落 planner，宁可多花一次 LLM 也不误杀需要数据的问句
ROUTE_MIN_CONFIDENCE = 0.6

_RECOMMEND_TERMS = (
    "推荐", "选股", "买什么", "好票", "挑几只", "挑几支", "组合建议", "有什么标的",
    "值得关注", "值得买", "值得投资", "适合买入", "哪些股票",
)
# 解释型问法：命中且无 6 位代码时视为概念题
_CONCEPT_TERMS = (
    "是什么", "什么是", "什么叫", "什么意思", "怎么理解", "解释一下", "含义", "原理",
    "区别", "对比", "为什么", "为何", "好还是", "是怎么算", "如何计算", "怎么看出来的",
)
_QUOTE_FIELD_TERMS = (
    "股价", "价格", "行情", "涨跌", "收盘", "开盘", "成交", "换手", "估值", "市盈",
    "市净", "pe", "pb", "市值", "涨停", "跌停", "点位", "多少钱", "新高", "新低",
)
_FINANCIAL_FIELD_TERMS = (
    "财报", "财务", "营收", "收入", "净利润", "利润", "毛利", "亏损", "扣非", "roe",
    "eps", "现金流", "负债", "净利率", "毛利率", "报表", "预增", "预亏",
)
_JUDGEMENT_TERMS = (
    "分析", "怎么看", "怎么样", "怎样", "值得", "能买", "买吗", "上车", "建议",
    "风险", "机会", "性价比", "目标价", "止损", "仓位", "该不该", "评估", "判断",
    "看法", "强不强", "稳不稳", "贵不贵", "还能拿", "拿得住",
)
# 短句闲聊的兜底信号：出现任一即不判 chat，交回 planner
_FINANCE_HINTS = (
    *_QUOTE_FIELD_TERMS, *_FINANCIAL_FIELD_TERMS, *_JUDGEMENT_TERMS, *_RECOMMEND_TERMS,
    "股票", "股市", "基金", "板块", "行业", "指数", "大盘", "宏观", "政策", "新闻",
)
_GREETING_TERMS = ("你好", "您好", "嗨", "hello", "hi", "在吗", "谢谢", "多谢", "早上好", "晚上好")


@dataclass(frozen=True)
class RouteResult:
    """路由结果：kind 决定走哪条链路，confidence 决定是否信任本次判定。"""

    kind: str
    needs_tools: bool
    confidence: float
    reason: str


def route_message(message: str) -> RouteResult:
    """按固定顺序判定意图；未命中明确规则时回落 analysis（交给 planner）。"""
    text = (message or "").strip()
    lowered = text.lower()
    if not text:
        return RouteResult("analysis", True, 0.4, "空消息，回落规划器")

    codes = extract_stock_codes(text)
    has_named_stock = bool(detect_known_stock_mentions(text))

    # 推荐意图必须叠加「无明确标的」：否则"600519 值得买吗"会被送进选股引擎，
    # 退化成全市场 top-N（条件抽取抽不到行业/PE/ROE）
    if _contains(lowered, _RECOMMEND_TERMS) and not codes and not has_named_stock:
        return RouteResult("recommend", True, 0.8, "命中推荐意图且无明确标的")

    if not codes and _contains(lowered, _CONCEPT_TERMS):
        return RouteResult("concept", False, 0.75, "解释型问法且无具体代码")

    # 判断型问法且已明确标的：必须先于"命中代码→fact"，否则"600519 值得买吗"
    # 会被当成单纯取数，丢掉判断诉求
    if _contains(lowered, _JUDGEMENT_TERMS) and (has_named_stock or codes):
        return RouteResult("analysis", True, 0.8, "判断型问法且已明确标的")

    if codes or _contains(lowered, _QUOTE_FIELD_TERMS) or _contains(lowered, _FINANCIAL_FIELD_TERMS):
        return RouteResult("fact", True, 0.85, "命中代码或行情/财务字段词")

    if _is_short_chat(text, lowered):
        return RouteResult("chat", False, 0.7, "短句问候且无金融信号")

    return RouteResult("analysis", True, 0.4, "未命中明确规则，回落规划器")


def _contains(lowered: str, terms: tuple[str, ...]) -> bool:
    return any(term in lowered for term in terms)


def _is_short_chat(text: str, lowered: str) -> bool:
    """仅问候类短句判为闲聊；其余短句交回 planner，避免误杀无关键词的实质提问。"""
    if len(re.sub(r"\s+", "", text)) > 12:
        return False
    if _contains(lowered, _FINANCE_HINTS):
        return False
    return _contains(lowered, _GREETING_TERMS)
