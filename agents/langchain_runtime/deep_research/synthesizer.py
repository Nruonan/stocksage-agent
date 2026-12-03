"""Forced risk conditions and conclusion gate (#18).

输出 ≥3 条"逻辑破坏条件 + 止损位"，并按条件裁决是否允许给出"买入"类结论：
- 任何一条硬性风险条件未满足（如评分过低、证据不足、目标价不可算）→
  强制把结论降级为"观察"，禁止出现"买入/建议买入"字样。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from agents.langchain_runtime.deep_research.scoring import MIN_TIER_COVERAGE

_BUY_WORDS = ("建议买入", "可以买入", "买入", "强烈推荐", "重仓")
_BEARISH_SIGNALS = {"MACD死叉", "KDJ死叉", "RSI超买", "均线空头排列"}


def build_risk_conditions(
    *,
    quote: dict[str, Any] | None = None,
    klines: list[dict] | None = None,
    score_card: dict | None = None,
    targets: dict | None = None,
    evidence_count: int = 0,
    signals: list[dict] | None = None,
) -> dict:
    """生成 ≥3 条逻辑破坏条件与止损位，并判定能否给出买入类结论。

    signals 为 technical 分析师采集的语义信号，供「技术结构破坏」条件引用。
    """
    quote = quote or {}
    klines = klines or []
    score_card = score_card or {}
    targets = targets or {}

    price = None
    try:
        price = float(str(quote.get("最新价")).replace(",", ""))
    except (TypeError, ValueError):
        price = None

    conditions: list[dict] = []

    if targets.get("available") and targets.get("stop_loss"):
        conditions.append(
            {
                "name": "跌破止损位",
                "level": price,
                "detail": f"现价 {price}，止损位 {targets['stop_loss']}（{targets.get('stop_basis', '')}）；跌破即触发",
                "hard": False,  # 监测条件：当前未触发，跌破后才拦截结论
            }
        )
    else:
        conditions.append(
            {
                "name": "止损位不可计算",
                "level": None,
                "detail": "缺少 K 线数据，无法给出量化止损位；应以最大可承受亏损比例人工设定",
                "hard": True,  # 无止损位 → 不允许给出买入类结论
            }
        )

    bearish = [s for s in (signals or score_card.get("signals_used") or []) if s.get("name") in _BEARISH_SIGNALS]
    structure_broken = len([s for s in bearish if s.get("name") in {"MACD死叉", "均线空头排列"}]) >= 2
    conditions.append(
        {
            "name": "技术结构破坏",
            "level": "MACD死叉+均线空头",
            "detail": "同时出现 MACD 死叉与均线空头排列（当前看空信号：" + ("、".join(s.get("name", "") for s in bearish) or "无") + "）",
            "hard": bool(structure_broken and bearish),  # 当前已破坏才拦截
        }
    )

    total = score_card.get("total")
    if total is not None:
        conditions.append(
            {
                "name": "基本面恶化",
                "level": f"评分 < {max(35, int(total) - 15)}",
                "detail": f"当前综合评分 {total}；若后续重评跌破 {max(35, int(total) - 15)} 分（ROE 大幅下滑/业绩转亏），逻辑破坏",
                "hard": bool(total < 45),  # 当前评分低于 45 → 已恶化，拦截（裁决段会再拦一次）
            }
        )
    else:
        conditions.append(
            {
                "name": "基本面恶化",
                "level": None,
                "detail": "暂无评分卡，无法量化基本面恶化阈值",
                "hard": False,
            }
        )

    # 结论裁决：风险条件里 hard=True 表示「前置条件不满足」，才禁止买入类结论。
    # 止损位/技术结构/基本面阈值是**监测条件**（hard=False），当前未触发不影响出结论；
    # 真正拦截的是：证据不足、目标价不可算、评分过低、评分卡数据覆盖不足。
    hard_failures = [c for c in conditions if c.get("hard")]
    can_buy = not hard_failures
    reasons: list[str] = [c.get("name", "") for c in hard_failures]
    if evidence_count < 2:
        reasons.append(f"有效证据仅 {evidence_count} 条（需 ≥2）")
    if not targets.get("available"):
        reasons.append("目标价/止损位不可计算")
    if can_buy and total is not None and total < 45:
        can_buy = False
        reasons.append(f"综合评分 {total} 低于 45 分")
    # 缺失维度已不计入总分，覆盖率过低时总分样本不足，不允许给买入类结论
    coverage = score_card.get("coverage_pct")
    if can_buy and coverage is not None and coverage < MIN_TIER_COVERAGE:
        can_buy = False
        reasons.append(f"评分卡数据覆盖率仅 {coverage}%（需 ≥{MIN_TIER_COVERAGE}%），样本不足以支撑买入类结论")

    return {
        "conditions": conditions,
        "can_buy": can_buy,
        "blocked_reasons": reasons,
        "conclusion_level": "可给出买入类结论" if can_buy else "仅允许观察类结论（风险条件未通过）",
    }


def enforce_risk_gate(text: str, risk: dict) -> str:
    """对已生成的结论文本强制执行风险门：不满足条件时把买入类措辞降级为观察。"""
    if risk.get("can_buy"):
        return text
    replaced = text
    for word in _BUY_WORDS:
        replaced = replaced.replace(word, "保持观察")
    notice = "\n\n> ⚠️ 风险门：本标的当前不满足买入类结论的前置条件（" + "；".join(risk.get("blocked_reasons") or ["存在未解除的风险条件"]) + "），相关措辞已强制降级为「保持观察」。以上内容仅供参考，不构成投资建议。"
    return replaced.rstrip() + notice


def format_risk_section(risk: dict) -> str:
    """风险条件 → 报告 markdown 片段。"""
    lines = [f"**结论资格：{risk.get('conclusion_level', '未知')}**", ""]
    for condition in risk.get("conditions", []):
        mark = "【硬性】" if condition.get("hard") else "【提示】"
        lines.append(f"- {mark}{condition.get('name')}：{condition.get('detail')}")
    if risk.get("blocked_reasons"):
        lines.append(f"- 未通过原因：{'；'.join(risk['blocked_reasons'])}")
    return "\n".join(lines)
