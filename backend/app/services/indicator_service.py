"""技术指标计算（MACD / KDJ / RSI / MA / BOLL）。

纯计算模块：输入 akshare 的行数据（中文列名：日期/开盘/收盘/最高/最低/成交量），
输出与 K 线逐行对齐的指标序列。不联网、不依赖 akshare，便于单测。

指标参数取 A 股常用值：
- MACD(12, 26, 9)，柱状值按国内习惯 ×2
- KDJ(9, 3, 3)
- RSI(6, 12, 24)
- MA(5, 10, 20, 60)
- BOLL(20, 2)

注意：指标需要预热。MACD 的 EMA 需要约 4 倍周期才收敛，调用方应先取更长历史
算完再截取尾部，否则开头几十根的数值不可信。
"""

from __future__ import annotations

import math
from typing import Any, Optional

import pandas as pd

_NUMERIC_COLUMNS = ("开盘", "收盘", "最高", "最低", "成交量")


def _num(value: Any) -> Optional[float]:
    """把 pandas/numpy 标量转成 python float；NaN / inf 统一给 None。"""
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result):
        return None
    return round(result, 4)


def _to_frame(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    for column in _NUMERIC_COLUMNS:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _rsi(close: pd.Series, periods: int) -> pd.Series:
    """Wilder 平滑 RSI；无下跌（loss=0）时按 100 处理。"""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / periods, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / periods, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    rsi = 100 - 100 / (1 + rs)
    return rsi.fillna(100.0)


def compute_indicators(rows: list[dict]) -> list[dict]:
    """按行输出指标序列，字段与输入行一一对齐（长度相同）。"""
    frame = _to_frame(rows)
    if frame.empty or "收盘" not in frame.columns:
        return []

    close = frame["收盘"]
    high = frame["最高"] if "最高" in frame.columns else close
    low = frame["最低"] if "最低" in frame.columns else close

    # ---- MACD ----
    ema_fast = _ema(close, 12)
    ema_slow = _ema(close, 26)
    dif = ema_fast - ema_slow
    dea = _ema(dif, 9)
    macd_hist = (dif - dea) * 2

    # ---- KDJ ----
    low9 = low.rolling(9, min_periods=1).min()
    high9 = high.rolling(9, min_periods=1).max()
    span = (high9 - low9).replace(0, float("nan"))
    rsv = ((close - low9) / span * 100).fillna(50.0)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d

    # ---- RSI ----
    rsi6 = _rsi(close, 6)
    rsi12 = _rsi(close, 12)
    rsi24 = _rsi(close, 24)

    # ---- MA ----
    ma5 = close.rolling(5, min_periods=1).mean()
    ma10 = close.rolling(10, min_periods=1).mean()
    ma20 = close.rolling(20, min_periods=1).mean()
    ma60 = close.rolling(60, min_periods=1).mean()

    # ---- BOLL ----
    boll_mid = close.rolling(20, min_periods=1).mean()
    boll_std = close.rolling(20, min_periods=1).std(ddof=0)
    boll_up = boll_mid + 2 * boll_std
    boll_low = boll_mid - 2 * boll_std

    # 日线用「日期」，分钟线用「时间」；统一输出到 date 维度，前端按它对齐主图
    date_column = "日期" if "日期" in frame.columns else ("时间" if "时间" in frame.columns else None)
    dates = frame[date_column] if date_column else pd.Series([""] * len(frame))

    result: list[dict] = []
    for index in range(len(frame)):
        result.append(
            {
                "日期": str(dates.iloc[index]),
                "dif": _num(dif.iloc[index]),
                "dea": _num(dea.iloc[index]),
                "macd": _num(macd_hist.iloc[index]),
                "k": _num(k.iloc[index]),
                "d": _num(d.iloc[index]),
                "j": _num(j.iloc[index]),
                "rsi6": _num(rsi6.iloc[index]),
                "rsi12": _num(rsi12.iloc[index]),
                "rsi24": _num(rsi24.iloc[index]),
                "ma5": _num(ma5.iloc[index]),
                "ma10": _num(ma10.iloc[index]),
                "ma20": _num(ma20.iloc[index]),
                "ma60": _num(ma60.iloc[index]),
                "boll_mid": _num(boll_mid.iloc[index]),
                "boll_up": _num(boll_up.iloc[index]),
                "boll_low": _num(boll_low.iloc[index]),
            }
        )
    return result

# =============================================================================
# 语义信号（金叉/死叉/超买超卖/均线多头/布林挤压/放量）— 供报告「信号速览」与 Agent 证据
# =============================================================================

_SIGNAL_LIMIT = 10


def compute_signals(rows: list[dict], indicators: Optional[list[dict]] = None, lookback: int = 5) -> dict:
    """从指标序列提炼语义信号；指标序列缺省时内部调用 compute_indicators。

    返回 {"signals": [{"date","name","type","detail"}], "summary": "信号速览文本"}。
    只看最近 lookback 根 K 线内出现的新信号，避免把一个月前的金叉当今日结论。
    """
    if indicators is None:
        indicators = compute_indicators(rows)
    if not indicators or not rows:
        return {"signals": [], "summary": "暂无技术信号（数据不足）"}

    n = len(indicators)
    signals: list[dict] = []

    def _val(idx: int, key: str) -> Optional[float]:
        if 0 <= idx < n:
            return _num((indicators[idx] or {}).get(key))
        return None

    def _close(idx: int) -> Optional[float]:
        if 0 <= idx < len(rows):
            return _num((rows[idx] or {}).get("收盘"))
        return None

    def _volume(idx: int) -> Optional[float]:
        if 0 <= idx < len(rows):
            return _num((rows[idx] or {}).get("成交量"))
        return None

    def _add(idx: int, name: str, kind: str, detail: str) -> None:
        signals.append(
            {
                "date": str((indicators[idx] or {}).get("日期") or ""),
                "name": name,
                "type": kind,
                "detail": detail,
            }
        )

    start = max(1, n - max(1, int(lookback)))
    for i in range(start, n):
        prev, cur = i - 1, i

        # MACD 金叉/死叉：DIF 上穿/下穿 DEA
        dif_p, dea_p = _val(prev, "dif"), _val(prev, "dea")
        dif_c, dea_c = _val(cur, "dif"), _val(cur, "dea")
        if None not in (dif_p, dea_p, dif_c, dea_c):
            if dif_p <= dea_p and dif_c > dea_c:
                _add(i, "MACD金叉", "bullish", f"DIF {dif_c} 上穿 DEA {dea_c}")
            elif dif_p >= dea_p and dif_c < dea_c:
                _add(i, "MACD死叉", "bearish", f"DIF {dif_c} 下穿 DEA {dea_c}")

        # KDJ 金叉/死叉：K 上穿/下穿 D
        k_p, d_p = _val(prev, "k"), _val(prev, "d")
        k_c, d_c = _val(cur, "k"), _val(cur, "d")
        if None not in (k_p, d_p, k_c, d_c):
            if k_p <= d_p and k_c > d_c:
                _add(i, "KDJ金叉", "bullish", f"K {k_c} 上穿 D {d_c}")
            elif k_p >= d_p and k_c < d_c:
                _add(i, "KDJ死叉", "bearish", f"K {k_c} 下穿 D {d_c}")

    last = n - 1
    rsi6 = _val(last, "rsi6")
    if rsi6 is not None:
        if rsi6 >= 80:
            _add(last, "RSI超买", "bearish", f"RSI6={rsi6}（≥80）")
        elif rsi6 <= 20:
            _add(last, "RSI超卖", "bullish", f"RSI6={rsi6}（≤20）")

    # 均线多头/空头排列：收盘价与 MA5/MA10/MA20 的顺序
    close = _close(last)
    ma5, ma10, ma20 = _val(last, "ma5"), _val(last, "ma10"), _val(last, "ma20")
    if None not in (close, ma5, ma10, ma20):
        if close > ma5 > ma10 > ma20:
            _add(last, "均线多头排列", "bullish", f"收盘 {close} > MA5 {ma5} > MA10 {ma10} > MA20 {ma20}")
        elif close < ma5 < ma10 < ma20:
            _add(last, "均线空头排列", "bearish", f"收盘 {close} < MA5 {ma5} < MA10 {ma10} < MA20 {ma20}")

    # 布林挤压：带宽处于近 60 根的低位（<30 分位），暗示变盘临近
    band_widths = []
    for i in range(max(0, n - 60), n):
        up, low = _val(i, "boll_up"), _val(i, "boll_low")
        mid = _val(i, "boll_mid")
        if None not in (up, low, mid) and mid:
            band_widths.append((up - low) / mid)
    if len(band_widths) >= 30 and last >= 0:
        cur_width = band_widths[-1]
        rank = sum(1 for w in band_widths if w <= cur_width) / len(band_widths)
        if rank <= 0.3:
            _add(last, "布林带收口", "neutral", f"带宽处于近60日 {rank:.0%} 分位，波动收敛")

    # 放量：最新成交量 > 5 日均量 1.5 倍
    vols = [_volume(i) for i in range(max(0, n - 6), n)]
    if len(vols) == 6 and all(v is not None for v in vols):
        avg5 = sum(vols[:5]) / 5
        if avg5 and vols[-1] > avg5 * 1.5:
            _add(last, "放量", "neutral", f"成交量 {vols[-1]:.0f} 为 5 日均量 {avg5:.0f} 的 {vols[-1] / avg5:.1f} 倍")

    # 同一天多个信号合并展示，最多保留 _SIGNAL_LIMIT 条
    summary_parts = [f"{s['name']}（{s['type']}）" for s in signals[-_SIGNAL_LIMIT:]]
    summary = "；".join(summary_parts) if summary_parts else "近 5 根 K 线无新增语义信号"
    return {"signals": signals[-_SIGNAL_LIMIT:], "summary": summary}