"""推荐引擎与买入建议（#27 / #28）。

推荐复用 screener 的全市场快照过滤与字段归一，不新增数据源、不另开线程池；
买入建议才按单标的拉 30 日日K 计算 ATR / MA20 / BOLL。数据不足时只给观察条件，不给区间。
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional

from agents.langchain_runtime.deep_research.scoring import DIMENSION_LABELS, compute_score_card

from app.services import market_service, screener_service

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 5
MAX_LIMIT = 10
# 覆盖率低于该阈值不进候选：半份数据不足以支撑推荐
MIN_COVERAGE_PCT = 60
_CANDIDATE_POOL = 100
# 风险承受度 → 建议仓位上限（百分数），实际取值还要受用户 max_position 约束
_POSITION_BY_STYLE = {"保守": 5.0, "稳健": 10.0, "积极": 15.0}
_HORIZON_DAYS = {"short": (5, 10), "mid": (20, 40), "long": (60, 120)}


def recommend_stocks(
    keyword: str = "",
    *,
    pe_max: Optional[float] = None,
    roe_min: Optional[float] = None,
    market_cap_min: Optional[float] = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """按基本面/估值条件筛出候选并按评分排序，返回 top-N。"""
    size = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    query, filters, degraded = _build_screen_query(keyword, pe_max, roe_min, market_cap_min)
    result = _run_screen(query)
    if not result.get("success") and not degraded:
        degraded = f"条件筛选未生效（{result.get('error') or '接口异常'}），已退回全市场快照"
        result = _run_screen("最新价大于0")

    rows = result.get("stocks") or []
    scored: list[dict] = []
    for row in rows:
        card = _score_row(row)
        if not card:
            continue
        if card["coverage_pct"] < MIN_COVERAGE_PCT:
            continue
        scored.append(
            {
                "code": str(row.get("代码") or ""),
                "name": str(row.get("名称") or ""),
                "score": card["total"],
                "tier": card["tier"],
                "coverage_pct": card["coverage_pct"],
                "score_breakdown": _breakdown(card),
                "reasons": _reasons(card, row),
                "risks": _risks(row),
                "data_gaps": card["missing"],
                "price": _num(row.get("最新价")),
                "change_pct": _num(row.get("涨跌幅")),
                "pe": _num(row.get("市盈率")),
                "roe": _num(row.get("ROE")),
            }
        )

    scored.sort(key=lambda item: item["score"], reverse=True)
    return {
        "success": True,
        "as_of": _now_iso(),
        "universe_size": len(rows),
        "filters_applied": filters,
        "degraded": degraded,
        "candidates": scored[:size],
        "error": None,
    }


def build_buy_advice(
    code: str,
    *,
    style: str = "稳健",
    horizon: str = "mid",
    max_position: Optional[float] = None,
) -> dict:
    """单标的买入建议：区间 / 仓位 / 止损 / 周期 / 风险提示。"""
    code = (code or "").strip()
    if len(code) != 6 or not code.isdigit():
        return {"success": False, "code": code, "error": "需要 6 位 A 股代码"}

    rows = _history_rows(code)
    if len(rows) < 20:
        return {
            "success": False,
            "code": code,
            "error": "近 30 日日K 不足 20 根，无法计算区间与止损",
            "observe_conditions": _observe_conditions(style),
        }

    closes = [_num(row.get("收盘")) for row in rows]
    highs = [_num(row.get("最高")) for row in rows]
    lows = [_num(row.get("最低")) for row in rows]
    if any(value is None for value in closes[-20:]):
        return {
            "success": False,
            "code": code,
            "error": "日K 收盘价缺失，无法计算区间与止损",
            "observe_conditions": _observe_conditions(style),
        }

    price = closes[-1]
    ma20 = sum(closes[-20:]) / 20
    atr = _atr(rows, period=14)
    low_30 = min(value for value in lows if value is not None)
    high_30 = max(value for value in highs if value is not None)
    std = _std(closes[-20:])
    boll_low = ma20 - 2 * std

    entry_low = max(low_30, ma20, boll_low) - 0.5 * atr
    entry_high = min(price, high_30)
    if entry_high <= entry_low:
        entry_high = round(price, 2)

    stop_loss = max(price - 2 * atr, ma20)
    position = _POSITION_BY_STYLE.get(style, 5.0)
    if max_position:
        position = min(position, float(max_position))
    days = _HORIZON_DAYS.get(horizon, _HORIZON_DAYS["mid"])

    return {
        "success": True,
        "code": code,
        "as_of": _now_iso(),
        "price": round(price, 2),
        "entry_range": [round(entry_low, 2), round(entry_high, 2)],
        "position_pct": position,
        "stop_loss": round(stop_loss, 2),
        "horizon_days": list(days),
        "atr": round(atr, 3),
        "ma20": round(ma20, 2),
        "risks": _advice_risks(price, ma20, atr, entry_high),
        "note": "区间与止损由日K与 ATR 计算，未计手续费与滑点；不构成投资建议。",
    }


def _build_screen_query(
    keyword: str, pe_max: Optional[float], roe_min: Optional[float], market_cap_min: Optional[float]
) -> tuple[str, list[str], str]:
    parts: list[str] = []
    filters: list[str] = []
    if keyword:
        parts.append(keyword)
        filters.append(f"关键词: {keyword}")
    if pe_max is not None:
        parts.append(f"市盈率小于{pe_max}")
        filters.append(f"动态 PE < {pe_max}")
    if market_cap_min is not None:
        parts.append(f"总市值大于{market_cap_min}亿")
        filters.append(f"总市值 > {market_cap_min} 亿")
    if roe_min is not None:
        parts.append(f"ROE大于{roe_min}")
        filters.append(f"ROE > {roe_min}%")
    if not parts:
        return "最新价大于0", ["无附加条件：按全市场评分排序"], ""
    return " ".join(parts), filters, ""


def _run_screen(query: str) -> dict:
    try:
        return screener_service.screen_stocks(
            query, page=1, page_size=_CANDIDATE_POOL, sort_by="ROE", sort_order="desc"
        )
    except Exception as exc:
        logger.warning("推荐筛选失败: query=%s error=%s", query, exc)
        return {"success": False, "stocks": [], "error": str(exc)}


def _score_row(row: dict) -> Optional[dict]:
    quote = {
        "涨跌幅": row.get("涨跌幅"),
        "市盈率-动态": row.get("市盈率"),
        "换手率": row.get("换手率"),
        "最新价": row.get("最新价"),
    }
    metrics = {"净资产收益率(ROE)": row.get("ROE")}
    try:
        return compute_score_card(financial={"metrics": metrics}, quote=quote)
    except Exception as exc:
        logger.warning("推荐打分失败: code=%s error=%s", row.get("代码"), exc)
        return None


def _breakdown(card: dict) -> dict:
    return {
        key: {"score": dim.get("score"), "weight": dim.get("weight"), "status": dim.get("status")}
        for key, dim in (card.get("dimensions") or {}).items()
    }


def _reasons(card: dict, row: dict) -> list[str]:
    reasons: list[str] = []
    dimensions = card.get("dimensions") or {}
    for key in ("financial_quality", "valuation", "capital", "short_term_strength"):
        dim = dimensions.get(key) or {}
        if dim.get("status") == "missing" or not dim.get("basis"):
            continue
        reasons.append(f"{DIMENSION_LABELS.get(key, key)}：{dim['basis']}")
    if not reasons:
        reasons.append("可用维度不足，仅按现有行情与估值数据排序")
    return reasons[:3]


def _risks(row: dict) -> list[str]:
    risks: list[str] = []
    pe = _num(row.get("市盈率"))
    roe = _num(row.get("ROE"))
    change_60 = _num(row.get("60日涨跌幅"))
    if pe is not None and pe <= 0:
        risks.append("动态 PE 为负，当前处于亏损状态")
    elif pe is not None and pe > 45:
        risks.append(f"动态 PE {pe:.1f} 高于 45，估值处于高位区间")
    if roe is not None and roe < 8:
        risks.append(f"ROE {roe:.1f}% 低于 8%，盈利能力偏弱")
    if change_60 is not None and change_60 < -20:
        risks.append(f"近 60 日下跌 {abs(change_60):.1f}%，趋势偏弱")
    return risks or ["未触发硬性风险条件"]


def _advice_risks(price: float, ma20: float, atr: float, entry_high: float) -> list[str]:
    risks: list[str] = []
    if price < ma20:
        risks.append(f"现价 {price:.2f} 低于 MA20 {ma20:.2f}，处于短期弱势")
    if atr / price > 0.05:
        risks.append(f"ATR 占价格 {atr / price * 100:.1f}%，波动偏高，需降低仓位")
    if entry_high < price:
        risks.append("上沿低于现价，当前价位已超出建议区间，不宜追高")
    return risks or ["未触发硬性风险条件"]


def _observe_conditions(style: str) -> list[str]:
    return [
        "等待日K 数据恢复后再评估买入区间与止损位",
        f"若坚持关注，仓位不超过 {_POSITION_BY_STYLE.get(style, 5.0)}% 并设固定止损",
        "财报披露期前后避免基于旧报告期数据做判断",
    ]


def _history_rows(code: str) -> list[dict]:
    try:
        payload = market_service.get_stock_history(code, days=30)
    except Exception as exc:
        logger.warning("买入建议拉取日K失败: code=%s error=%s", code, exc)
        return []
    if not payload.get("success"):
        return []
    tables = payload.get("tables") or []
    return list(tables[0].get("rows") or []) if tables else []


def _atr(rows: list[dict], period: int = 14) -> float:
    ranges: list[float] = []
    previous_close: Optional[float] = None
    for row in rows:
        high, low, close = _num(row.get("最高")), _num(row.get("最低")), _num(row.get("收盘"))
        if high is None or low is None or close is None:
            continue
        if previous_close is None:
            ranges.append(high - low)
        else:
            ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_close = close
    window = ranges[-period:]
    if not window:
        return 0.0
    return sum(window) / len(window)


def _std(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return math.sqrt(variance)


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "")
    try:
        return float(text)
    except ValueError:
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
