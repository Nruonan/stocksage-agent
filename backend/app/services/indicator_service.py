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
