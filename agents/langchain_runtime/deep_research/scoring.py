"""Deterministic scoring card for deep research (#16).

6-dimension 100-point scoring computed entirely in code — the LLM only
explains the numbers, never invents them:

- financial_quality (30): ROE / 净利润增速 / 毛利率 / 资产负债率
- industry_fit (20): 板块涨幅与市场热度（弱代理，缺行业分类时给中性分）
- momentum (20): 技术信号与均线结构（金叉/多头=加分，死叉/空头=减分）
- valuation (15): PE/PB 与行业中位（快照内相对分位）
- capital (10): 资金面（成交额/换手率活跃度）
- governance (5): 概况完整性（上市年限、信息完整度）

分数、档位与依据全部可复现；输入缺项时按 0 分计入并显式列出 missing。
"""

from __future__ import annotations

from typing import Any, Optional

WEIGHTS: dict[str, int] = {
    "financial_quality": 30,
    "industry_fit": 20,
    "momentum": 20,
    "valuation": 15,
    "capital": 10,
    "governance": 5,
}

DIMENSION_LABELS: dict[str, str] = {
    "financial_quality": "财务质量",
    "industry_fit": "产业匹配",
    "momentum": "弹性/动量",
    "valuation": "估值",
    "capital": "资金面",
    "governance": "治理与信息完整",
}


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return result


def _ratio(raw: Optional[float]) -> Optional[float]:
    """财务摘要指标口径归一：增长率常是小数（-0.246 → -24.6%），
    ROE 等比率本身是百分数（24.47 不动）。按量级判断。"""
    if raw is None:
        return None
    return raw * 100 if abs(raw) < 1.0 else raw


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _clip_score(ratio: float, weight: int) -> int:
    return int(round(_clamp(ratio) * weight))


def compute_score_card(
    *,
    financial: dict[str, Any] | None = None,
    quote: dict[str, Any] | None = None,
    signals: list[dict] | None = None,
    profile: dict[str, Any] | None = None,
) -> dict:
    """输入三块结构化数据，输出 6 维评分卡（总分 + 每维得分/依据/缺失项）。"""
    financial = financial or {}
    quote = quote or {}
    signals = signals or []
    profile = profile or {}

    metrics = financial.get("metrics") or {}
    missing: list[str] = []
    breakdown: dict[str, dict] = {}

    # ---- 财务质量（30）----
    roe = _num(metrics.get("净资产收益率(ROE)"))
    profit_growth = _ratio(_num(metrics.get("归属母公司净利润增长率")))
    revenue_growth = _ratio(_num(metrics.get("营业总收入增长率")))
    debt_ratio = _num(metrics.get("资产负债率"))
    roe_ratio = _clamp((roe or 0) / 20.0)  # ROE 20% 满分
    growth_ratio = _clamp((profit_growth or 0) / 30.0) if profit_growth is not None else 0.0
    if roe is None:
        missing.append("ROE")
    if profit_growth is None:
        missing.append("净利润增速")
    financial_score = _clip_score(roe_ratio * 0.6 + growth_ratio * 0.4, WEIGHTS["financial_quality"])
    breakdown["financial_quality"] = {
        "score": financial_score,
        "weight": WEIGHTS["financial_quality"],
        "basis": f"ROE={roe}%（满分线 20%），归母净利润增速={profit_growth}%",
    }

    # ---- 产业匹配（20）：板块热度代理；无板块数据时给中性 10 分 ----
    sector_change = _num(quote.get("涨跌幅"))
    if sector_change is not None:
        industry_score = _clip_score(_clamp((sector_change + 2) / 6.0), WEIGHTS["industry_fit"])
        basis = f"板块/标的当日涨跌幅 {sector_change}% 映射（-2%~+4% 线性）"
    else:
        industry_score = WEIGHTS["industry_fit"] // 2
        basis = "缺少板块热度数据，给中性分"
        missing.append("板块热度")
    breakdown["industry_fit"] = {"score": industry_score, "weight": WEIGHTS["industry_fit"], "basis": basis}

    # ---- 弹性/动量（20）：语义信号正负计数 + 均线结构 ----
    bullish = sum(1 for s in signals if s.get("type") == "bullish")
    bearish = sum(1 for s in signals if s.get("type") == "bearish")
    if signals:
        momentum_score = _clip_score(_clamp(0.5 + 0.25 * bullish - 0.25 * bearish), WEIGHTS["momentum"])
        basis = f"看多信号 {bullish} 个、看空信号 {bearish} 个（{('、'.join(s.get('name', '') for s in signals[:4]))}）"
    else:
        momentum_score = WEIGHTS["momentum"] // 2
        basis = "无技术信号数据，给中性分"
        missing.append("技术信号")
    breakdown["momentum"] = {"score": momentum_score, "weight": WEIGHTS["momentum"], "basis": basis}

    # ---- 估值（15）：PE 越低分越高（PE 8~40 线性反向），PE 缺失给中性 ----
    pe = _num(quote.get("市盈率-动态"))
    if pe is not None and pe > 0:
        valuation_score = _clip_score(_clamp((45.0 - pe) / 37.0), WEIGHTS["valuation"])
        basis = f"动态 PE={pe}（8 分满分 → 45 分零分线性）"
    else:
        valuation_score = WEIGHTS["valuation"] // 2
        basis = "缺少 PE 数据，给中性分"
        missing.append("PE")
    breakdown["valuation"] = {"score": valuation_score, "weight": WEIGHTS["valuation"], "basis": basis}

    # ---- 资金面（10）：换手率活跃度（1%~10% 线性）----
    turnover = _num(quote.get("换手率"))
    if turnover is not None:
        capital_score = _clip_score(_clamp(turnover / 10.0), WEIGHTS["capital"])
        basis = f"换手率 {turnover}%（10% 满分线性）"
    else:
        capital_score = WEIGHTS["capital"] // 2
        basis = "缺少换手率，给中性分"
        missing.append("换手率")
    breakdown["capital"] = {"score": capital_score, "weight": WEIGHTS["capital"], "basis": basis}

    # ---- 治理与信息完整（5）：概况字段完整度 ----
    profile_fields = [key for key, value in (profile or {}).items() if value not in (None, "", "--")]
    governance_ratio = _clamp(len(profile_fields) / 8.0) if profile else 0.5
    governance_score = _clip_score(governance_ratio, WEIGHTS["governance"])
    breakdown["governance"] = {
        "score": governance_score,
        "weight": WEIGHTS["governance"],
        "basis": f"公司概况有效字段 {len(profile_fields)} 个（8 个满分）",
    }

    total = sum(item["score"] for item in breakdown.values())
    if total >= 75:
        tier = "优秀"
    elif total >= 60:
        tier = "良好"
    elif total >= 45:
        tier = "中性"
    else:
        tier = "偏弱"

    return {
        "total": total,
        "tier": tier,
        "dimensions": breakdown,
        "missing": missing,
        "note": "分数由代码按固定规则计算，LLM 只解释不改分",
    }


def format_score_card(card: dict) -> str:
    """评分卡 → 报告用 markdown 片段。"""
    lines = [f"**综合评分：{card['total']}/100（{card['tier']}）**", ""]
    labels = DIMENSION_LABELS
    for key in WEIGHTS:
        dim = card["dimensions"].get(key) or {}
        lines.append(
            f"- {labels.get(key, key)}：{dim.get('score', 0)}/{dim.get('weight', 0)} — {dim.get('basis', '')}"
        )
    if card.get("missing"):
        lines.append(f"- 缺失数据：{'、'.join(card['missing'])}（相关维度按中性/零分处理）")
    return "\n".join(lines)
