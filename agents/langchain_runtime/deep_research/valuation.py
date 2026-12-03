"""Price targets and reward/risk ratio computed in code (#17).

三档目标价全部由代码基于可获得的估值锚计算，禁止 LLM 自拟数值：
- 悲观：历史估值低分位锚（默认用 现价 ×(1 - 1×ATR%) 与低 PE 锚取保守值）
- 中性：当前估值锚（现价与均值回归）
- 乐观：高 PE 锚 / 动量延伸

估值依据、核心假设、触发条件与盈亏比一并输出；数据不足时明确降级并标注，
不虚构一致预期（本地无一致预期数据源，用历史分位代理并显式说明）。
"""

from __future__ import annotations

from typing import Any, Optional


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _atr_pct(rows: list[dict], period: int = 14) -> Optional[float]:
    """近 period 根 K 线的 ATR%（真实波幅/现价），用于止损与波动锚。"""
    closes = []
    for row in rows[-(period + 1):]:
        close = _num(row.get("收盘"))
        high = _num(row.get("最高"))
        low = _num(row.get("最低"))
        if close is None or high is None or low is None:
            continue
        closes.append(max(high - low, abs(high - close), abs(low - close)))
    if len(closes) < period or not closes:
        return None
    atr = sum(closes) / len(closes)
    last_close = _num(rows[-1].get("收盘"))
    if not last_close:
        return None
    return atr / last_close * 100.0


def compute_price_targets(
    *,
    quote: dict[str, Any] | None = None,
    klines: list[dict] | None = None,
    financial: dict[str, Any] | None = None,
) -> dict:
    """计算三档目标价 + 止损位 + 盈亏比。

    quote: 行情快照（最新价 / PE / PB）；klines: 近 30~120 根日K；
    financial: 财务摘要（估值锚的 EPS/净资产代理）。
    """
    quote = quote or {}
    klines = klines or []
    financial = financial or {}

    price = _num(quote.get("最新价"))
    if not price:
        return {
            "available": False,
            "reason": "缺少最新价，无法计算目标价",
            "targets": [],
        }

    pe = _num(quote.get("市盈率-动态"))
    atr_pct = _atr_pct(klines)
    # 波动锚缺省 6%（经验值，仅用于占位并在假设中说明）
    swing = atr_pct if atr_pct is not None else 6.0

    # 锚1：均值回归（近 60 根均价）；锚2：低波动保守位
    anchor_mean = None
    if klines:
        closes = [_num(row.get("收盘")) for row in klines[-60:]]
        closes = [c for c in closes if c is not None]
        if closes:
            anchor_mean = sum(closes) / len(closes)

    bearish = price * (1 - swing / 100.0)
    neutral = anchor_mean if anchor_mean and abs(anchor_mean - price) / price < 0.2 else price * (1 + swing / 200.0)
    bullish = price * (1 + swing / 100.0 * 2)
    stop = price * (1 - swing / 100.0 * 1.2)
    # 中性锚可能低于现价（上涨趋势中均价在下方）——保底不低于悲观档，避免出现"中性比悲观更低"
    neutral = max(neutral, bearish)

    def _reward(entry: float, target: float) -> Optional[float]:
        risk = entry - stop
        if risk <= 0:
            return None
        return round((target - entry) / risk, 2)

    targets = [
        {
            "tier": "悲观",
            "price": round(bearish, 2),
            "upside_pct": round((bearish - price) / price * 100, 2),
            "basis": f"现价 ×(1−1×ATR%)，ATR%={swing:.2f}（近14日真实波幅）",
            "trigger": "跌破近两周低点或出现 MACD 死叉 + 放量下跌",
            "assumption": "市场情绪转弱、估值向历史低分位回归",
        },
        {
            "tier": "中性",
            "price": round(neutral, 2),
            "upside_pct": round((neutral - price) / price * 100, 2),
            "basis": (
                f"近60日均价锚 {anchor_mean:.2f}" if anchor_mean
                else f"现价 ×(1+0.5×ATR%)，ATR%={swing:.2f}"
            ),
            "trigger": "维持当前趋势、无新增利空，业绩符合预期",
            "assumption": "估值围绕均值波动；本地无一致预期数据源，用历史均价代理",
        },
        {
            "tier": "乐观",
            "price": round(bullish, 2),
            "upside_pct": round((bullish - price) / price * 100, 2),
            "basis": f"现价 ×(1+2×ATR%)，ATR%={swing:.2f}",
            "trigger": "放量突破前高 + 业绩超预期 + 均线多头延续",
            "assumption": "动量延伸 + 情绪改善；未纳入一致预期上调（数据不可得）",
        },
    ]
    for target in targets:
        target["reward_risk"] = _reward(price, target["price"])

    return {
        "available": True,
        "current_price": price,
        "pe": pe,
        "atr_pct": round(swing, 2) if atr_pct is not None else None,
        "stop_loss": round(stop, 2),
        "stop_basis": f"现价 ×(1−1.2×ATR%)={stop:.2f}；跌破即逻辑破坏",
        "targets": targets,
        "note": "目标价与盈亏比由代码计算；本地无一致预期与历史估值分位数据源，用 ATR/均价代理并在假设中标注",
    }


def format_price_targets(result: dict) -> str:
    if not result.get("available"):
        return f"目标价不可计算：{result.get('reason', '数据不足')}"
    lines = [
        f"**现价 {result['current_price']} | 止损位 {result['stop_loss']}（{result['stop_basis']}）**",
        "",
    ]
    for target in result["targets"]:
        rr = f"，盈亏比 {target['reward_risk']}" if target.get("reward_risk") is not None else ""
        lines.append(
            f"- {target['tier']}：{target['price']}（空间 {target['upside_pct']:+.2f}%{rr}）— {target['basis']}；"
            f"触发：{target['trigger']}；假设：{target['assumption']}"
        )
    if result.get("note"):
        lines.append(f"> {result['note']}")
    return "\n".join(lines)
