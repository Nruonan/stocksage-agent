"""Deterministic scoring card for deep research (#16).

6-dimension 100-point scoring computed entirely in code — the LLM only
explains the numbers, never invents them. 不读取任何用户输入：所有入参都来自
行情/财务数据采集结果。

维度与口径（实现即文档，改动请同步本段）：

- financial_quality (30): ROE（20% 为满分线）0.6 + 归母净利润增速（30% 满分线）0.4
- short_term_strength (20): 标的当日涨跌幅（-2%~+4% 线性）。**只反映短期价格强度，
  不含行业分类与产业景气度**，故不命名为"产业匹配"
- momentum (20): 本地指标产出的技术信号正负计数（0.5 ± 0.25 × 多/空个数）
- valuation (15): 优先本股 PE 与**同行业中位**的相对位置（0.6 倍满分 / 1.4 倍零分）；
  缺同业数据时回退绝对 PE 分档（8 分满分 / 45 分零分），回退时标 proxy
- capital (10): 近 20 日主力净流入方向（净占比均值 7 : 净流入天数占比 3）；
  缺明细时回退换手率活跃度（代理指标）
- info_completeness (5): 公司概况字段可得性。**衡量的是数据完整度，
  不是治理质量评级**

缺失维度的处理：不计入 available_weight，总分按有效权重折算回百分制，
并输出 coverage_pct 披露覆盖率；覆盖不足 60% 时 tier 最高只到「中性」，
避免"只拿到一维数据却评出优秀"。
"""

from __future__ import annotations

from typing import Any, Optional

WEIGHTS: dict[str, int] = {
    "financial_quality": 30,
    "short_term_strength": 20,
    "momentum": 20,
    "valuation": 15,
    "capital": 10,
    "info_completeness": 5,
}

DIMENSION_LABELS: dict[str, str] = {
    "financial_quality": "财务质量",
    "short_term_strength": "短期强度",
    "momentum": "弹性/动量",
    "valuation": "估值",
    "capital": "资金面",
    "info_completeness": "信息完整度",
}

TOTAL_WEIGHT: int = sum(WEIGHTS.values())

# 覆盖率低于该阈值时，总分不再区分"优秀/良好"
MIN_TIER_COVERAGE: int = 60

# 维度状态：ok=数据直接可得；proxy=用代理指标近似；missing=无可用输入
STATUS_OK = "ok"
STATUS_PROXY = "proxy"
STATUS_MISSING = "missing"


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return result


def _ratio(value: Any) -> Optional[float]:
    """增长率量纲归一。

    带 % 号的视为已是百分数，原样使用；纯数值且绝对值 < 1 视为小数
    （-0.246 → -24.6%）。带 % 的判断优先，避免把 0.5%（已是百分数）
    误放大成 50%。
    """
    if value is None:
        return None
    text = str(value).strip()
    raw = _num(text)
    if raw is None:
        return None
    if text.endswith("%"):
        return raw
    return raw * 100 if abs(raw) < 1.0 else raw


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _clip_score(ratio: float, weight: int) -> int:
    """比例 → 分项得分（四舍五入，避免 round 的银行家舍入偏差）。"""
    return int(_clamp(ratio) * weight + 0.5)


# 换手率活跃度分段（换手率% → 0~1）。大盘蓝筹常年 0.1%~1%，用 0~10% 直接线性
# 会把银行等低换手标的永久打成 0 分，故按「冷清/中性/活跃/过热」分档插值。
_TURNOVER_POINTS: tuple[tuple[float, float], ...] = (
    (0.1, 0.25),
    (0.5, 0.40),
    (1.0, 0.50),
    (3.0, 0.75),
    (8.0, 1.00),
)


def _turnover_activity(turnover: float) -> float:
    """换手率 → 活跃度（分段线性，两端夹紧）。"""
    if turnover <= _TURNOVER_POINTS[0][0]:
        return _TURNOVER_POINTS[0][1]
    for (x0, y0), (x1, y1) in zip(_TURNOVER_POINTS, _TURNOVER_POINTS[1:]):
        if turnover <= x1:
            return y0 + (y1 - y0) * (turnover - x0) / (x1 - x0)
    return _TURNOVER_POINTS[-1][1]


def _flow_stats(fund_flow: list[dict] | None) -> Optional[dict]:
    """近 20 日主力资金净流入统计：净占比均值 + 净流入天数占比。

    fund_flow 行取自 akshare `stock_fund_flow_individual_hist_em`，
    「主力净流入-净占比」是主力净额占当日成交额的比例（%），已做量纲归一。
    """
    rows = [r for r in (fund_flow or []) if isinstance(r, dict)][-20:]
    pcts = [v for v in (_num(r.get("主力净流入-净占比")) for r in rows) if v is not None]
    if not pcts:
        return None
    inflow_days = sum(1 for v in pcts if v > 0)
    return {
        "days": len(pcts),
        "avg_pct": sum(pcts) / len(pcts),
        "inflow_days": inflow_days,
        "inflow_ratio": inflow_days / len(pcts),
    }


def _profile_fields(profile: dict[str, Any] | None) -> list[str]:
    return [key for key, value in (profile or {}).items() if value not in (None, "", "--")]


def _tier_of(total: int) -> str:
    if total >= 75:
        return "优秀"
    if total >= 60:
        return "良好"
    if total >= 45:
        return "中性"
    return "偏弱"


def compute_score_card(
    *,
    financial: dict[str, Any] | None = None,
    quote: dict[str, Any] | None = None,
    signals: list[dict] | None = None,
    profile: dict[str, Any] | None = None,
    fund_flow: list[dict] | None = None,
    peers: dict[str, Any] | None = None,
) -> dict:
    """输入结构化数据，输出 6 维评分卡（总分 + 每维得分/依据/状态/缺失项）。

    fund_flow 为个股资金流明细行（近 20 日主力净流入），缺失时资金面回退换手率活跃度。
    peers 为同业对比块（含 stats.pe_median），提供时估值改按行业内相对分位。
    """
    financial = financial or {}
    quote = quote or {}
    signals = signals or []
    profile = profile or {}

    metrics = financial.get("metrics") or {}
    missing: list[str] = []
    breakdown: dict[str, dict] = {}

    def _put(key: str, score: int, status: str, basis: str) -> None:
        breakdown[key] = {"score": score, "weight": WEIGHTS[key], "status": status, "basis": basis}

    # ---- 财务质量（30）：ROE 0.6 + 归母净利润增速 0.4 ----
    roe = _num(metrics.get("净资产收益率(ROE)"))
    profit_growth = _ratio(metrics.get("归属母公司净利润增长率"))
    if roe is None:
        missing.append("ROE")
    if profit_growth is None:
        missing.append("净利润增速")
    if roe is None and profit_growth is None:
        _put("financial_quality", 0, STATUS_MISSING, "缺少 ROE 与净利润增速")
    else:
        roe_ratio = _clamp((roe or 0) / 20.0)  # ROE 20% 满分
        growth_ratio = _clamp((profit_growth or 0) / 30.0)  # 增速 30% 满分
        _put(
            "financial_quality",
            _clip_score(roe_ratio * 0.6 + growth_ratio * 0.4, WEIGHTS["financial_quality"]),
            STATUS_OK,
            f"ROE={roe}%（满分线 20%，权重 0.6），归母净利润增速={profit_growth}%（满分线 30%，权重 0.4）",
        )

    # ---- 短期强度（20）：标的当日涨跌幅，非产业景气度 ----
    day_change = _num(quote.get("涨跌幅"))
    if day_change is not None:
        _put(
            "short_term_strength",
            _clip_score(_clamp((day_change + 2) / 6.0), WEIGHTS["short_term_strength"]),
            STATUS_PROXY,
            f"标的当日涨跌幅 {day_change}%（-2%~+4% 线性映射）；仅反映短期价格强度，不含行业分类",
        )
    else:
        missing.append("当日涨跌幅")
        _put("short_term_strength", 0, STATUS_MISSING, "缺少当日涨跌幅")

    # ---- 弹性/动量（20）：技术信号正负计数 ----
    bullish = sum(1 for s in signals if s.get("type") == "bullish")
    bearish = sum(1 for s in signals if s.get("type") == "bearish")
    if signals:
        _put(
            "momentum",
            _clip_score(_clamp(0.5 + 0.25 * bullish - 0.25 * bearish), WEIGHTS["momentum"]),
            STATUS_OK,
            f"看多信号 {bullish} 个、看空信号 {bearish} 个（{'、'.join(s.get('name', '') for s in signals[:4])}）",
        )
    else:
        missing.append("技术信号")
        _put("momentum", 0, STATUS_MISSING, "无技术信号数据")

    # ---- 估值（15）：优先行业内相对分位，缺同业数据回退绝对 PE ----
    pe = _num(quote.get("市盈率-动态"))
    peer_stats = (peers or {}).get("stats") or {}
    pe_median = _num(peer_stats.get("pe_median"))
    if pe is not None and pe > 0 and pe_median and pe_median > 0:
        # 本股 PE 相对行业中位：0.6 倍及以下满分，1.4 倍及以上零分
        rel = pe / pe_median
        percentile = peer_stats.get("self_pe_percentile")
        _put(
            "valuation",
            _clip_score(_clamp((1.4 - rel) / 0.8), WEIGHTS["valuation"]),
            STATUS_OK,
            f"动态 PE={pe}，行业中位 {pe_median}（{peer_stats.get('count', 0)} 家样本，"
            f"本股处于行业 {percentile}% 分位；0.6 倍满分 → 1.4 倍零分）",
        )
    elif pe is not None and pe > 0:
        _put(
            "valuation",
            _clip_score(_clamp((45.0 - pe) / 37.0), WEIGHTS["valuation"]),
            STATUS_PROXY,
            f"动态 PE={pe}（8 分满分 → 45 分零分线性）；无同业数据，回退绝对阈值，跨行业不可比",
        )
    else:
        missing.append("PE")
        _put("valuation", 0, STATUS_MISSING, "缺少动态 PE")

    # ---- 资金面（10）：主力资金方向优先，缺资金流时回退换手率活跃度 ----
    flow = _flow_stats(fund_flow)
    turnover = _num(quote.get("换手率"))
    if flow is not None:
        # 净占比均值 ±6% 映射 0~1，再与净流入天数占比 7:3 加权
        direction = _clamp(0.5 + flow["avg_pct"] / 12.0)
        capital_ratio = 0.7 * direction + 0.3 * flow["inflow_ratio"]
        _put(
            "capital",
            _clip_score(capital_ratio, WEIGHTS["capital"]),
            STATUS_OK,
            f"近 {flow['days']} 日主力净流入净占比均值 {flow['avg_pct']:.2f}%、"
            f"净流入 {flow['inflow_days']}/{flow['days']} 天（±6% 映射 + 天数占比 7:3）",
        )
    elif turnover is not None:
        _put(
            "capital",
            _clip_score(_turnover_activity(turnover), WEIGHTS["capital"]),
            STATUS_PROXY,
            f"换手率 {turnover}%（0.2%~8% 分段映射，缺资金流明细，代理指标）",
        )
    else:
        missing.append("资金流")
        _put("capital", 0, STATUS_MISSING, "缺少资金流与换手率")

    # ---- 信息完整度（5）：公司概况字段可得性，不构成治理评价 ----
    profile_fields = _profile_fields(profile)
    if not profile_fields:
        missing.append("公司概况")
        _put("info_completeness", 0, STATUS_MISSING, "缺少公司概况")
    else:
        _put(
            "info_completeness",
            _clip_score(_clamp(len(profile_fields) / 8.0), WEIGHTS["info_completeness"]),
            STATUS_OK,
            f"公司概况有效字段 {len(profile_fields)} 个（8 个满分）；反映数据可得性，非治理质量评级",
        )

    # ---- 汇总：缺失维度不计分，按有效权重折算回百分制 ----
    available_weight = sum(item["weight"] for item in breakdown.values() if item["status"] != STATUS_MISSING)
    raw_score = sum(item["score"] for item in breakdown.values())
    total = int(raw_score / available_weight * 100 + 0.5) if available_weight else 0
    coverage_pct = int(available_weight / TOTAL_WEIGHT * 100 + 0.5)
    tier = _tier_of(total)
    tier_capped = False
    if coverage_pct < MIN_TIER_COVERAGE and tier in ("优秀", "良好"):
        tier = "中性"
        tier_capped = True

    return {
        "total": total,
        "raw_score": raw_score,
        "available_weight": available_weight,
        "coverage_pct": coverage_pct,
        "tier": tier,
        "tier_capped": tier_capped,
        "dimensions": breakdown,
        "missing": missing,
        "note": "分数由代码按固定规则计算，LLM 只解释不改分；缺失维度不计入总分，按有效权重折算",
    }


def format_score_card(card: dict) -> str:
    """评分卡 → 报告用 markdown 片段。"""
    lines = [f"**综合评分：{card['total']}/100（{card['tier']}）**", ""]
    proxies: list[str] = []
    missings: list[str] = []
    for key in WEIGHTS:
        dim = card["dimensions"].get(key) or {}
        label = DIMENSION_LABELS.get(key, key)
        status = dim.get("status")
        if status == STATUS_MISSING:
            missings.append(label)
            lines.append(f"- {label}：未计入总分，{dim.get('basis', '')}")
            continue
        if status == STATUS_PROXY:
            proxies.append(label)
        lines.append(f"- {label}：{dim.get('score', 0)}/{dim.get('weight', 0)} — {dim.get('basis', '')}")
    coverage = card.get("coverage_pct")
    if coverage is not None:
        lines.append(f"- 数据覆盖：{coverage}%，未计入的维度不参与总分折算")
    if proxies:
        lines.append(f"- 代理指标：{'、'.join(proxies)}，用近似口径替代缺失的原始数据")
    if card.get("tier_capped"):
        lines.append(f"- 覆盖率低于 {MIN_TIER_COVERAGE}%，评分档位最高按「中性」计")
    return "\n".join(lines)
