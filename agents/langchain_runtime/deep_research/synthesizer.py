"""Forced risk conditions and conclusion gate (#18).

输出 ≥3 条"逻辑破坏条件 + 止损位"，并按条件裁决是否允许给出"买入"类结论：
- 任何一条硬性风险条件未满足（如评分过低、证据不足、目标价不可算）→
  强制把结论降级为"观察"，禁止出现"买入/建议买入"字样。
"""

from __future__ import annotations

import logging
from typing import Any

from agents.langchain_runtime.deep_research.scoring import MIN_TIER_COVERAGE

logger = logging.getLogger(__name__)

# 等长替换：已流出的正文无法回撤，替换一旦改变长度，后续增量就会错位（残句/重复）。
# 改这里必须保持「被替换词与替换词等长」。
_BUY_WORD_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("建议买入", "建议观察"),
    ("可以买入", "可以观察"),
    ("强烈推荐", "谨慎观察"),
    ("买入", "观察"),
    ("重仓", "轻仓"),
)
_BUY_WORDS = tuple(word for word, _ in _BUY_WORD_REPLACEMENTS)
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


def downgrade_buy_words(text: str) -> str:
    """把买入类措辞等长替换为观察类措辞（长度不变，可安全用于流式输出）。"""
    result = text or ""
    for word, replacement in _BUY_WORD_REPLACEMENTS:
        result = result.replace(word, replacement)
    return result


def _safe_prefix_length(buffer: str) -> int:
    """返回可安全发出的前缀长度：尾部可能是某个关键词的前半截，必须留到下一轮。"""
    hold = 0
    for word in _BUY_WORDS:
        for size in range(1, len(word)):
            if buffer.endswith(word[:size]):
                hold = max(hold, size)
    return len(buffer) - hold


class RiskGateStreamer:
    """流式风险门：正文在 yield 之前完成措辞降级。

    已流出的内容无法回撤，所以降级必须发生在发送前；等长替换保证总长度不变，
    尾部保留可能是关键词前缀的字符，避免关键词被 chunk 边界切断而漏替换。
    """

    def __init__(self, risk: dict) -> None:
        self._active = not risk.get("can_buy")
        self._buffer = ""

    def feed(self, text: str) -> str:
        if not self._active:
            return text
        self._buffer += text
        safe = _safe_prefix_length(self._buffer)
        if safe <= 0:
            return ""
        head, self._buffer = self._buffer[:safe], self._buffer[safe:]
        return downgrade_buy_words(head)

    def flush(self) -> str:
        if not self._active or not self._buffer:
            return ""
        tail, self._buffer = self._buffer, ""
        return downgrade_buy_words(tail)


def enforce_risk_gate(text: str, risk: dict) -> tuple[str, str]:
    """最终校验并追加风险门提示，返回 (全文, 提示)；can_buy=True 时提示为空串。

    措辞降级已在流式阶段完成（RiskGateStreamer），这里只校验并追加尾部提示。
    不再按长度切片补发正文——替换会改变长度，切片起点会落进正文内部，
    既把尾部重复发一遍，又让修正结果永远送不到前端。
    """
    if risk.get("can_buy"):
        return text, ""
    if any(word in (text or "") for word in _BUY_WORDS):
        logger.warning("风险门最终校验发现正文仍含买入类措辞，流式降级存在未覆盖片段")
    notice = (
        "\n\n> ⚠️ 风险门：本标的当前不满足买入类结论的前置条件（"
        + "；".join(risk.get("blocked_reasons") or ["存在未解除的风险条件"])
        + "），相关措辞已强制降级为观察类表述。以上内容仅供参考，不构成投资建议。"
    )
    return text.rstrip() + notice, notice


def format_risk_section(risk: dict) -> str:
    """风险条件 → 报告 markdown 片段。"""
    lines = [f"**结论资格：{risk.get('conclusion_level', '未知')}**", ""]
    for condition in risk.get("conditions", []):
        mark = "【硬性】" if condition.get("hard") else "【提示】"
        lines.append(f"- {mark}{condition.get('name')}：{condition.get('detail')}")
    if risk.get("blocked_reasons"):
        lines.append(f"- 未通过原因：{'；'.join(risk['blocked_reasons'])}")
    return "\n".join(lines)
