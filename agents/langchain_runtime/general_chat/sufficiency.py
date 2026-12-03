"""Deterministic evidence sufficiency check for lazy tool steps.

#54：must 步骤全部返回后，由本模块判断"已有证据是否已覆盖某个槽位"，
已覆盖的 if_ok 步骤不再执行。判定只读工具输出文本，不调用 LLM。
"""

from __future__ import annotations

import re

from .evidence import ToolExecutionResult

_GAP_KEYWORDS = ("错误", "异常", "未配置", "未返回", "查询失败", "未找到", "失败")
_PRICE_PATTERNS = (r"最新价", r"现价", r"收盘价", r"股价", r"price")
_CHANGE_PATTERNS = (r"涨跌幅", r"涨跌", r"change")
_PERIOD_PATTERNS = (r"报告期", r"截止", r"20\d{2}[-年]")
_PROFIT_PATTERNS = (r"净利润", r"营业收入", r"营收")
# 资讯/网页至少 3 条才算覆盖，单条标题不足以支撑舆情判断
_MIN_ITEMS = 3


def satisfied_slots(results: list[ToolExecutionResult]) -> set[str]:
    """返回已被前序证据满足的槽位；失败与缺口结果不计入。"""
    usable = {result.tool: result for result in results if is_usable(result)}
    done: set[str] = set()

    structured = next(
        (
            usable[tool]
            for tool in ("structured_market_data", "structured_stock_data", "mx_data")
            if tool in usable
        ),
        None,
    )
    if structured is not None:
        text = structured.output
        if _has(text, _PRICE_PATTERNS) and _has(text, _CHANGE_PATTERNS):
            done.add("quote")
        if _has(text, _PERIOD_PATTERNS) and _has(text, _PROFIT_PATTERNS):
            done.add("financial")

    if "mx_search" in usable and _item_count(usable["mx_search"].output) >= _MIN_ITEMS:
        done.add("sentiment")
    if "tavily_search" in usable and _item_count(usable["tavily_search"].output) >= _MIN_ITEMS:
        done.add("web")
    return done


def evidence_is_sufficient(results: list[ToolExecutionResult]) -> bool:
    """行情与财务都已到手时视为足以回答，资讯类 if_ok 步骤可跳过。

    这是 #54 的收敛依据：同一槽位只能由同一工具交付，因此"槽位已满足"不足以跳过；
    真正可省的是"must 证据已覆盖价格与基本面"之后仍要补的资讯/联网检索。
    """
    return {"quote", "financial"} <= satisfied_slots(results)


def is_usable(result: ToolExecutionResult) -> bool:
    text = (result.output or "").strip()
    if result.status != "ok" or not text:
        return False
    return not any(keyword in text for keyword in _GAP_KEYWORDS)


def _has(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, re.I) for pattern in patterns)


def _item_count(text: str) -> int:
    return len([line for line in (text or "").splitlines() if line.strip()])
