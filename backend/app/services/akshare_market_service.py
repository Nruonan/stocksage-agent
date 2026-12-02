"""港股 / 美股 akshare 数据服务。

字段统一映射为中文列名，与 A 股前端契约一致。

取数策略（按标的，不拉全市场快照）：
- 东财的全市场快照接口（stock_hk_spot_em / stock_us_spot_em）对单只股票查询代价极高
  （美股分页数百次请求，实测 40s 以上），因此单标的行情改由新浪日线最后两根推导，
  实测 1~3s；
- 日 K：港股东财主源 + 新浪兜底；美股直接用新浪（东财需要 105/106/107 内部码，
  且 push2 限流严格）；
- 使用独立限流分组（hk_push2 / us_push2 / hk_datacenter / us_datacenter），
  不与 A 股 push2 共享限流池。
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Optional

from app.services import akshare_service as _a, market_name_index

logger = logging.getLogger(__name__)
AkshareError = _a.AkshareError

# 单标的行情由日线推导，缓存短一些即可（日线本身日更）
TTL_QUOTE = 60.0


_HIST_ALIASES = (
    ("日期", ("日期", "date")),
    ("开盘", ("开盘", "open")),
    ("收盘", ("收盘", "close")),
    ("最高", ("最高", "high")),
    ("最低", ("最低", "low")),
    ("成交量", ("成交量", "volume", "vol")),
    ("成交额", ("成交额", "amount")),
    ("振幅", ("振幅", "amplitude")),
    ("涨跌幅", ("涨跌幅", "change_pct", "pct_chg")),
    ("涨跌额", ("涨跌额", "change", "price_change")),
    ("换手率", ("换手率", "turnover_rate", "turnoverrate")),
)

_MIN_ALIASES = (
    ("时间", ("时间", "日期", "day", "date")),
    ("开盘", ("开盘", "open")),
    ("收盘", ("收盘", "close")),
    ("最高", ("最高", "high")),
    ("最低", ("最低", "low")),
    ("成交量", ("成交量", "volume", "vol")),
    ("成交额", ("成交额", "amount")),
)

_PERIOD_KEYS = (
    "报告期",
    "截止日期",
    "公告日期",
    "REPORT_DATE",
    "STD_REPORT_DATE",
    "FINANCIAL_DATE",
)

_META_KEYS = {
    "序号",
    "代码",
    "名称",
    "股票代码",
    "证券代码",
    "证券名称",
    "SECUCODE",
    "SECURITY_CODE",
    "SECURITY_NAME_ABBR",
    "ORG_CODE",
    "SECURITY_INNER_CODE",
    "ACCOUNTING_STANDARDS",
    "NOTICE_DATE",
    "START_DATE",
    "CURRENCY",
}

# 美股东财内部码的市场前缀：105=NASDAQ / 106=NYSE / 107=AMEX
_US_SECID_PREFIXES = ("105", "106", "107")


def _map_row(row: dict, aliases: tuple) -> dict:
    out: dict = {}
    for target, sources in aliases:
        value = _a._pick(row, *sources)
        if value is not None:
            out[target] = value
    return out


def _us_bare(code: Any) -> str:
    """美股代码剥掉东财市场前缀：105.AAPL -> AAPL。"""
    return str(code or "").split(".")[-1].strip().upper()


def _normalize_period(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[:8] if len(digits) >= 8 else digits


def _split_financial_row(row: dict) -> tuple[str, dict]:
    """把财务宽表行拆成 (报告期 YYYYMMDD, 指标字典)。"""
    period = ""
    metrics: dict = {}
    for key, value in row.items():
        name = str(key)
        if name in _PERIOD_KEYS:
            candidate = _normalize_period(value)
            if candidate and not period:
                period = candidate
            continue
        if name in _META_KEYS:
            continue
        if value is None or str(value).strip() in ("", "--", "nan", "None"):
            continue
        metrics[name] = value
    return period, metrics


def _num(value: Any) -> Optional[float]:
    return _a._num(value)


# =============================================================================
# 单标的实时行情（由新浪日线最后两根推导）
# =============================================================================


def _sina_daily(market: str, symbol: str) -> list[dict]:
    """新浪单标的日线（一次请求，实测 1~3s），1h 缓存。"""
    cache_key = f"{market}:{symbol}"
    cached = _a._cache_get("sina_daily", cache_key, _a.TTL_HIST)
    if cached is not None:
        return cached

    import akshare as ak

    if market == "hk":
        source, fn = "stock_hk_hist_sina", ak.stock_hk_hist_sina
    else:
        source, fn = "stock_us_hist_sina", ak.stock_us_hist_sina

    rows = _a._records(_a._call("default", source, fn, symbol=symbol, retries=1))
    mapped = [_map_row(r, _HIST_ALIASES) for r in rows]
    mapped = [r for r in mapped if r.get("日期")]
    if not mapped:
        raise AkshareError(f"未获取到 {symbol} 的日线数据", kind="not_found", source=source)
    _a._cache_set("sina_daily", cache_key, mapped)
    return mapped


def quote_row(market: str, symbol: str) -> dict:
    """单标的行情行：由日线最后两根推导最新价/涨跌幅/昨收等。

    全市场快照接口对单只股票查询代价过高（美股 40s+），这里改用单标的日线。
    名称无法从日线接口获得，留空由前端兜底展示代码。
    """
    target = (symbol or "").strip().upper()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source=f"{market}_quote")

    cache_key = f"{market}:{target}"
    cached = _a._cache_get("quote", cache_key, TTL_QUOTE)
    if cached is not None:
        return cached

    rows = _sina_daily(market, target)
    last = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else {}

    close = _num(last.get("收盘"))
    prev_close = _num(prev.get("收盘"))
    if close is None:
        raise AkshareError(f"{target} 日线缺少收盘价", kind="parse", source=f"{market}_quote")

    change = None if prev_close is None else round(close - prev_close, 4)
    change_pct = (
        None if (prev_close in (None, 0) or change is None) else round(change / prev_close * 100, 3)
    )

    row = {
        "代码": target,
        "名称": market_name_index.name_of(market, target),
        "最新价": close,
        "昨收": prev_close,
        "今开": _num(last.get("开盘")),
        "最高": _num(last.get("最高")),
        "最低": _num(last.get("最低")),
        "成交量": _num(last.get("成交量")),
        "成交额": _num(last.get("成交额")),
        "涨跌额": change,
        "涨跌幅": change_pct,
    }
    row = {k: v for k, v in row.items() if v is not None}
    _a._cache_set("quote", cache_key, row)
    return row


def hk_quote_row(symbol: str) -> dict:
    return quote_row("hk", symbol)


def us_quote_row(symbol: str) -> dict:
    return quote_row("us", symbol)


# =============================================================================
# 历史日 K
# =============================================================================


def _sina_hist_rows(symbol: str, start: str, end: str) -> list[dict]:
    """新浪日线已按标的取全量，这里按起止日期截取。"""
    market = "hk" if len(symbol) <= 5 and symbol.isdigit() else "us"
    rows = _sina_daily(market, symbol)
    out = []
    for row in rows:
        day = str(row.get("日期") or "").replace("-", "")[:8]
        if day and start <= day <= end:
            out.append(row)
    return out


def hk_hist(symbol: str, start: str, end: str, adjust: str = "") -> list[dict]:
    """港股日 K：东财主源（按标的接口，速度快）+ 新浪兜底。"""
    cache_key = f"hk:{symbol}:{start}:{end}:{adjust}"
    cached = _a._cache_get("hist", cache_key, _a.TTL_HIST)
    if cached is not None:
        return cached

    import akshare as ak

    try:
        rows = _a._records(
            _a._call(
                "hk_push2",
                "stock_hk_hist_em",
                ak.stock_hk_hist_em,
                symbol=symbol,
                period="daily",
                start_date=start,
                end_date=end,
                adjust=adjust,
                retries=0,
            )
        )
        mapped = [_map_row(r, _HIST_ALIASES) for r in rows]
        mapped = [r for r in mapped if r.get("日期")]
        if mapped:
            _a._cache_set("hist", cache_key, mapped)
            return mapped
    except AkshareError as exc:
        logger.warning("stock_hk_hist_em 不可用（%s），回退新浪日 K", exc)

    fallback = _sina_hist_rows(symbol, start, end)
    if fallback:
        _a._cache_set("hist", cache_key, fallback)
        return fallback
    raise AkshareError(f"东财与新浪均未返回 {symbol} 的日 K", kind="network", source="stock_hk_hist_em")


def us_hist(symbol: str, start: str, end: str, adjust: str = "") -> list[dict]:
    """美股日 K：新浪单标的接口（东财需内部码且 push2 限流严格，故不作主源）。"""
    cache_key = f"us:{symbol}:{start}:{end}:{adjust}"
    cached = _a._cache_get("hist", cache_key, _a.TTL_HIST)
    if cached is not None:
        return cached

    rows = _sina_hist_rows(symbol, start, end)
    if not rows:
        raise AkshareError(
            f"新浪未返回 {symbol} 在 {start}~{end} 的日 K", kind="not_found", source="stock_us_hist_sina"
        )
    _a._cache_set("hist", cache_key, rows)
    return rows


# =============================================================================
# 分钟线
# =============================================================================


def hk_hist_min(symbol: str, period: str = "1", days: int = 1) -> list[dict]:
    cache_key = f"hk:{symbol}:{period}:{days}"
    cached = _a._cache_get("hist_min", cache_key, _a.TTL_MIN)
    if cached is not None:
        return cached

    import akshare as ak

    end = date.today()
    start = end.fromordinal(end.toordinal() - max(1, days))
    rows = _a._records(
        _a._call(
            "hk_push2",
            "stock_hk_hist_min_em",
            ak.stock_hk_hist_min_em,
            symbol=symbol,
            period=period,
            adjust="",
            start_date=f"{start.strftime('%Y-%m-%d')} 09:00:00",
            end_date=f"{end.strftime('%Y-%m-%d')} 23:59:00",
            retries=0,
        )
    )
    mapped = [_map_row(r, _MIN_ALIASES) for r in rows]
    mapped = [r for r in mapped if r.get("时间")]
    if not mapped:
        raise AkshareError(f"未获取到 {symbol} 的分钟线", kind="not_found", source="stock_hk_hist_min_em")
    _a._cache_set("hist_min", cache_key, mapped)
    return mapped


def us_hist_min(symbol: str, period: str = "1", days: int = 1) -> list[dict]:
    """美股分钟线：东财接口不带周期参数，仅支持 1 分钟。"""
    import akshare as ak

    if period != "1":
        raise AkshareError(
            "美股分钟线仅支持 1 分钟周期", kind="not_found", source="stock_us_hist_min_em"
        )
    cache_key = f"us:{symbol}:{period}:{days}"
    cached = _a._cache_get("hist_min", cache_key, _a.TTL_MIN)
    if cached is not None:
        return cached

    end = date.today()
    start = end.fromordinal(end.toordinal() - max(1, days))
    last_error: Optional[AkshareError] = None
    # 东财需要 105/106/107 内部码，依次试探，命中即用
    for prefix in _US_SECID_PREFIXES:
        secid = f"{prefix}.{_us_bare(symbol)}"
        try:
            rows = _a._records(
                _a._call(
                    "us_push2",
                    "stock_us_hist_min_em",
                    ak.stock_us_hist_min_em,
                    symbol=secid,
                    start_date=f"{start.strftime('%Y-%m-%d')} 09:00:00",
                    end_date=f"{end.strftime('%Y-%m-%d')} 23:59:00",
                    retries=0,
                )
            )
            mapped = [_map_row(r, _MIN_ALIASES) for r in rows]
            mapped = [r for r in mapped if r.get("时间")]
            if mapped:
                _a._cache_set("hist_min", cache_key, mapped)
                return mapped
        except AkshareError as exc:
            last_error = exc
            continue

    raise last_error or AkshareError(
        f"未获取到 {symbol} 的分钟线", kind="not_found", source="stock_us_hist_min_em"
    )


# =============================================================================
# 财务指标
# =============================================================================


def hk_financial(symbol: str) -> dict:
    """港股最新财务指标 -> {period: YYYYMMDD, metrics: {指标: 值}}。"""
    cache_key = f"hk:{symbol}"
    cached = _a._cache_get("financial", cache_key, _a.TTL_FINANCIAL)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _a._records(
        _a._call(
            "hk_datacenter",
            "stock_hk_financial_indicator_em",
            ak.stock_hk_financial_indicator_em,
            symbol=symbol,
            retries=1,
        )
    )
    if not rows:
        raise AkshareError(
            f"未获取到 {symbol} 的港股财务指标", kind="not_found", source="stock_hk_financial_indicator_em"
        )
    period, metrics = _split_financial_row(rows[0])
    result = {"period": period, "metrics": metrics}
    _a._cache_set("financial", cache_key, result)
    return result


def us_financial(symbol: str) -> dict:
    """美股最新年报财务指标 -> {period: YYYYMMDD, metrics: {指标: 值}}。"""
    cache_key = f"us:{symbol}"
    cached = _a._cache_get("financial", cache_key, _a.TTL_FINANCIAL)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _a._records(
        _a._call(
            "us_datacenter",
            "stock_financial_us_analysis_indicator_em",
            ak.stock_financial_us_analysis_indicator_em,
            symbol=symbol,
            indicator="年报",
            retries=1,
        )
    )
    if not rows:
        raise AkshareError(
            f"未获取到 {symbol} 的美股财务指标",
            kind="not_found",
            source="stock_financial_us_analysis_indicator_em",
        )
    # 返回多期，取最后一行（最新一期）
    period, metrics = _split_financial_row(rows[-1])
    result = {"period": period, "metrics": metrics}
    _a._cache_set("financial", cache_key, result)
    return result
