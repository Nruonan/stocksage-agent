"""市场代码解析 — 统一 cn / hk / us 市场标识与纯代码拆分。

内部约定：
- cn：A 股 6 位数字，storage_code 保持裸码（兼容存量 DB / URL / 唯一键）。
- hk：港股，storage_code 为 ``hk`` + 数字代码，如 ``hk00700``。
- us：美股，storage_code 为 ``us`` + 大写 ticker，如 ``usAAPL`` / ``usBRK.B``。

实体表（自选股 / 模拟交易）落库时用 ``market + symbol``（纯代码），
日志 / 关联表与缓存 key 用 ``storage_code``（带市场前缀，避免不同市场撞 key）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_HK_RE = re.compile(r"^(?i:hk)(\d{1,5})$")
_US_RE = re.compile(r"^us([a-z0-9.\-]+)$", re.I)
_CN_RE = re.compile(r"^\d{6}$")
_TICKER_RE = re.compile(r"^[a-z][a-z0-9.\-]*$", re.I)
_EM_US_RE = re.compile(r"^\d{3}\.[a-z][a-z0-9.\-]*$", re.I)


@dataclass(frozen=True)
class MarketCode:
    """市场代码三元组。

    - market: cn / hk / us
    - symbol: 传给 akshare 的纯代码
    - storage_code: 落库日志、URL、缓存 key 使用的带前缀代码
    """

    market: str
    symbol: str
    storage_code: str


def parse_market_code(raw: str) -> MarketCode:
    """把用户输入 / URL 代码解析成市场三元组。

    解析顺序：
    1. ``hk`` + 数字 -> 港股；
    2. ``us`` + ticker -> 美股；
    3. 6 位数字 -> A 股（裸码）；
    4. 字母开头的 ticker（含 ``BRK.B``）-> 美股；
    5. ``105.AAPL`` 形式 -> 美股（东财内部码）；
    6. 其余保持原样交给 A 股逻辑，兼容历史非标准输入。
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("股票代码不能为空")

    m = _HK_RE.match(text)
    if m:
        symbol = m.group(1)
        return MarketCode("hk", symbol, f"hk{symbol}")

    m = _US_RE.match(text)
    if m:
        symbol = m.group(1).upper()
        return MarketCode("us", symbol, f"us{symbol}")

    if _CN_RE.match(text):
        return MarketCode("cn", text, text)

    if _TICKER_RE.match(text) or _EM_US_RE.match(text):
        symbol = text.upper()
        return MarketCode("us", symbol, f"us{symbol}")

    return MarketCode("cn", text, text)
