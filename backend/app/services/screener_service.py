"""
智能股票分析助手 — 智能选股服务层

主路径：akShare 全市场实时快照 + 本地条件过滤（免 Key）。
回退路径：配置了 MX_APIKEY 且本地条件无法解析时，调用妙想 mx-xuangu 自然语言选股。

akShare 快照只含行情与估值字段（价格/涨跌幅/成交额/换手率/量比/PE/PB/市值等），
不含 ROE、净利润增速等财务报表指标，因此这两类条件不在支持范围内。
"""

from __future__ import annotations

import copy
import math
import re
import sys
from pathlib import Path
from typing import Any, Optional

_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
_AGENTS_DIR = _PROJECT_ROOT / "agents"
_SKILLS_XUANGU = _PROJECT_ROOT / "skills" / "智能选股" / "mx-xuangu"

for p in [_AGENTS_DIR, _SKILLS_XUANGU, str(_PROJECT_ROOT)]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.config import settings
from app.services import akshare_service
from app.services.mx_timed_cache import get_mx_timed_cache, mx_cache_ttl_seconds
from app.utils.mx_fixture import try_load_raw_fixture
from app.utils.mx_quota import MX_QUOTA_HINT, is_mx_quota_exhausted, quota_exhausted_no_cache_message

# 最多返回的股票数（避免把 5000+ 行全推给前端）
_MAX_RESULTS = 50

# (关键词候选, 快照列名, 数值倍率说明)
_CONDITION_SPECS = (
    (("市盈率", "PE", "pe"), "市盈率-动态"),
    (("市净率", "PB", "pb"), "市净率"),
    (("换手率",), "换手率"),
    (("量比",), "量比"),
    (("振幅",), "振幅"),
    (("涨跌幅", "涨幅"), "涨跌幅"),
    (("成交额",), "成交额"),
    (("总市值", "市值"), "总市值"),
    (("流通市值",), "流通市值"),
    (("最新价", "股价", "价格", "现价"), "最新价"),
)

_OP_PATTERN = (
    r"(大于等于|小于等于|不低于|不高于|不小于|不大于|大于|高于|超过|小于|低于|不足|>=|<=|>|<)"
)

_OP_ALIASES = {
    ">": ">",
    "大于": ">",
    "高于": ">",
    "超过": ">",
    "低于": "<",
    "小于": "<",
    "不足": "<",
    "<": "<",
    "不低于": ">=",
    "不小于": ">=",
    "大于等于": ">=",
    ">=": ">=",
    "不高于": "<=",
    "不大于": "<=",
    "小于等于": "<=",
    "<=": "<=",
}

_UNIT_SCALE = {"亿": 1e8, "万": 1e4, "％": 1.0, "%": 1.0}

# 指数成分股别名 -> akshare 指数代码
_INDEX_ALIASES = {
    "沪深300": "000300",
    "上证50": "000016",
    "中证500": "000905",
    "创业板指": "399006",
    "科创50": "000688",
    "上证指数": "000001",
}


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    text = str(value).replace(",", "").replace("%", "").strip()
    if not text or text in ("--", "-"):
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _scale(unit: Optional[str]) -> float:
    if not unit:
        return 1.0
    return _UNIT_SCALE.get(unit, 1.0)


def _compare(value: float, op: str, threshold: float) -> bool:
    if op == ">":
        return value > threshold
    if op == "<":
        return value < threshold
    if op == ">=":
        return value >= threshold
    return value <= threshold


def _parse_universe(query: str) -> tuple[list, list, list]:
    """解析选股域（板块 / 指数成分），返回 (rows, describes, unknown)。"""
    rows: list = []
    describes: list = []
    unknown: list = []

    for alias, index_code in _INDEX_ALIASES.items():
        if alias in query and ("成分" in query or "成分股" in query):
            try:
                rows = akshare_service.index_cons(index_code)
            except akshare_service.AkshareError as exc:
                unknown.append(f"{alias}成分股：{exc}")
                continue
            describes.append({"describe": f"{alias}成分股", "stock_count": len(rows)})
            return rows, describes, unknown

    match = re.search(r"([\u4e00-\u9fa5A-Za-z]{2,10}?)(板块|行业|概念)", query)
    if match:
        name = match.group(1)
        try:
            rows = akshare_service.industry_cons(name)
        except akshare_service.AkshareError as exc:
            unknown.append(f"{name}{match.group(2)}：{exc}")
        else:
            describes.append({"describe": f"{name}{match.group(2)}成分", "stock_count": len(rows)})
            return rows, describes, unknown

    return rows, describes, unknown


def _parse_filters(query: str) -> tuple[list, list]:
    """把自然语言条件解析成 [(列名, 操作符, 阈值, 描述)]，返回 (filters, unknown)。"""
    filters: list = []
    unknown: list = []
    consumed: list[tuple[int, int]] = []

    for keywords, column in _CONDITION_SPECS:
        for keyword in keywords:
            # 形如「市盈率小于20」「成交额大于10亿」「涨跌幅大于2%」
            pattern = (
                re.escape(keyword)
                + r"[^0-9]{0,6}"
                + _OP_PATTERN
                + r"\s*(\d+(?:\.\d+)?)\s*(亿|万|％|%)?"
            )
            for match in re.finditer(pattern, query):
                op = _OP_ALIASES.get(match.group(1))
                if op is None:
                    continue
                threshold = float(match.group(2)) * _scale(match.group(3))
                filters.append(
                    (
                        column,
                        op,
                        threshold,
                        f"{column} {op} {_fmt_threshold(threshold)}",
                    )
                )
                consumed.append(match.span())

    # 区间条件：「股价在10元到20元之间」
    range_pattern = (
        r"(?:最新价|股价|价格|现价|市盈率|市净率|换手率|成交额|总市值)"
        r"[^0-9]{0,6}(\d+(?:\.\d+)?)\s*(亿|万|元)?\s*(?:到|至|~|-)\s*(\d+(?:\.\d+)?)\s*(亿|万|元)?"
    )
    for match in re.finditer(range_pattern, query):
        column = next(
            (
                col
                for kws, col in _CONDITION_SPECS
                if any(re.search(k, match.group(0)) for k in kws)
            ),
            "",
        )
        if not column:
            continue
        scale = _scale(match.group(2) or match.group(4))
        low = float(match.group(1)) * scale
        high = float(match.group(3)) * scale
        if low > high:
            low, high = high, low
        filters.append((column, ">=", low, f"{column} >= {_fmt_threshold(low)}"))
        filters.append((column, "<=", high, f"{column} <= {_fmt_threshold(high)}"))
        consumed.append(match.span())

    # 未识别的数字型条件：包含数字但与已解析片段不重叠，提示用户而非静默忽略
    for match in re.finditer(r"[^\s，,。;；]{2,12}\d+(?:\.\d+)?\s*(?:亿|万|％|%)?", query):
        start, end = match.span()
        if any(s <= start < e or s < end <= e for s, e in consumed):
            continue
        token = match.group(0)
        if re.search(r"板块|行业|概念|成分|股", token):
            continue
        if any(alias in token for alias in _INDEX_ALIASES):
            continue
        unknown.append(token)

    return filters, unknown


def _fmt_threshold(value: float) -> str:
    if value >= 1e8:
        return f"{value / 1e8:g}亿"
    if value >= 1e4:
        return f"{value / 1e4:g}万"
    return f"{value:g}"


def _filter_rows(rows: list, column: str, op: str, threshold: float) -> list:
    hits = []
    for row in rows:
        value = _num(row.get(column))
        if value is None:
            continue
        if _compare(value, op, threshold):
            hits.append(row)
    return hits


def _screen_with_akshare(query: str) -> dict:
    """本地选股：全市场快照（120s 缓存）+ 条件过滤。"""
    universe_rows, universe_desc, universe_errors = _parse_universe(query)
    unknown_filters = list(universe_errors)
    filters, extra_unknown = _parse_filters(query)
    unknown_filters.extend(extra_unknown)

    if not filters and not universe_rows:
        raise akshare_service.AkshareError(
            "未能识别选股条件，支持：涨跌幅/最新价/成交额/换手率/量比/振幅/市盈率/市净率/总市值/流通市值"
            "（示例：市盈率小于20、涨幅大于2%、成交额大于10亿、股价在10元到20元之间、白酒板块、沪深300成分股）",
            kind="not_found",
            source="akshare:screener",
        )

    rows = universe_rows if universe_rows else akshare_service.stock_spot_all()

    conditions: list = list(universe_desc)
    for column, op, threshold, describe in filters:
        rows = _filter_rows(rows, column, op, threshold)
        conditions.append({"describe": describe, "stock_count": len(rows)})

    rows = sorted(rows, key=lambda r: _num(r.get("涨跌幅")) or 0.0, reverse=True)
    total = len(rows)
    stocks = rows[:_MAX_RESULTS]

    payload = {
        "success": True,
        "query": query,
        "total_count": total,
        "data_source": "akshare:stock_zh_a_spot_em",
        "stocks": stocks,
        "conditions": conditions,
        "error": None,
        "_mx_meta": {
            "from_cache": False,
            "quota_exhausted": False,
            "cache_ttl_seconds": int(mx_cache_ttl_seconds()),
            "channel": "akshare:screener",
            "source": "akshare:screener",
            "fetched_at": akshare_service.now_text(),
        },
    }
    if unknown_filters:
        payload["unrecognized"] = unknown_filters
    return payload


def _meta_block(*, from_cache: bool, quota_exhausted: bool, channel: str) -> dict:
    m = {
        "from_cache": from_cache,
        "quota_exhausted": quota_exhausted,
        "cache_ttl_seconds": int(mx_cache_ttl_seconds()),
        "channel": channel,
        "source": channel,
        "fetched_at": akshare_service.now_text(),
    }
    if quota_exhausted:
        m["hint"] = MX_QUOTA_HINT
    return m


def _attach(payload: dict, meta: dict) -> dict:
    out = copy.deepcopy(payload)
    out["_mx_meta"] = meta
    return out


def _mx_key_configured() -> bool:
    return bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")


def _fetch_screen_live(query: str) -> dict:
    """妙想 mx-xuangu 回退路径（自然语言选股）。"""
    import mx_xuangu as _mx

    result = {
        "success": False,
        "query": query,
        "total_count": 0,
        "data_source": "",
        "stocks": [],
        "conditions": [],
        "error": None,
    }

    raw_fixture = try_load_raw_fixture("mx_xuangu", query)
    raw_result = raw_fixture

    try:
        if raw_result is None:
            key_ok = bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")
            if not key_ok:
                result["error"] = "MX_APIKEY 未配置，且无匹配的本地 fixture"
                return result
            screener = _mx.MXSelectStock(api_key=settings.MX_APIKEY)
            raw_result = screener.search(query)

        rows, data_source, error = _mx.MXSelectStock.extract_data(raw_result)

        if error:
            result["error"] = (f"[fixture] {error}" if raw_fixture is not None else error)
            return result

        data = raw_result.get("data", {})
        inner_data = data.get("data", {})
        response_conditions = inner_data.get("responseConditionList", []) or []

        conditions = []
        for cond in response_conditions:
            if isinstance(cond, dict):
                conditions.append({
                    "describe": cond.get("describe", ""),
                    "stock_count": cond.get("stockCount", 0),
                })

        result["success"] = True
        result["total_count"] = len(rows)
        result["data_source"] = data_source
        result["stocks"] = rows
        result["conditions"] = conditions
        return result

    except Exception as e:
        result["error"] = (f"[fixture] {e}" if raw_fixture is not None else str(e))
        return result


def _screen_with_mx(query: str) -> dict:
    """妙想选股（计时缓存 + 额度用尽时的过期缓存降级）。"""
    result = {
        "success": False,
        "query": query,
        "total_count": 0,
        "data_source": "",
        "stocks": [],
        "conditions": [],
        "error": None,
    }

    key_missing = not settings.MX_APIKEY or settings.MX_APIKEY == "your-mx-apikey-here"
    if key_missing and not settings.MX_REPLAY_FIXTURES:
        result["error"] = "MX_APIKEY 未配置"
        return result

    cache = get_mx_timed_cache()
    ttl = mx_cache_ttl_seconds()
    key = cache.make_key("mx_xuangu", query)

    fresh = cache.get_fresh(key, ttl)
    if fresh is not None:
        return _attach(fresh, _meta_block(from_cache=True, quota_exhausted=False, channel="mx_xuangu"))

    live = _fetch_screen_live(query)

    if live["success"]:
        cache.set(key, live)
        return _attach(live, _meta_block(from_cache=False, quota_exhausted=False, channel="mx_xuangu"))

    err = live.get("error") or ""
    if is_mx_quota_exhausted(err):
        stale = cache.get_stale(key)
        if stale:
            merged = copy.deepcopy(stale)
            merged["success"] = True
            merged["query"] = query
            return _attach(merged, _meta_block(from_cache=True, quota_exhausted=True, channel="mx_xuangu"))
        live["error"] = quota_exhausted_no_cache_message(err)
        return live

    return live


def screen_stocks(query: str) -> dict:
    """执行选股：akShare 本地过滤优先，无法解析时回退妙想自然语言选股。"""
    query = (query or "").strip()
    try:
        return _screen_with_akshare(query)
    except akshare_service.AkshareError as exc:
        reason = str(exc)

    if not _mx_key_configured():
        return {
            "success": False,
            "query": query,
            "total_count": 0,
            "data_source": "akshare:stock_zh_a_spot_em",
            "stocks": [],
            "conditions": [],
            "error": reason,
        }

    fallback = _screen_with_mx(query)
    meta = fallback.get("_mx_meta") if isinstance(fallback, dict) else None
    if isinstance(meta, dict):
        meta["fallback_from"] = "akshare"
        meta["fallback_reason"] = reason
    return fallback


def get_available_conditions() -> dict:
    """获取常用的选股条件参考（静态说明，不调用远端）"""
    return {
        "success": True,
        "categories": [
            {
                "name": "行情指标",
                "description": "基于实时行情快照的筛选条件",
                "examples": [
                    "今日涨幅大于2%",
                    "成交额大于10亿",
                    "股价在10元到20元之间",
                    "换手率大于5%",
                    "量比大于1.5",
                    "振幅大于3%",
                ],
            },
            {
                "name": "估值指标",
                "description": "基于估值快照的筛选条件",
                "examples": [
                    "市盈率小于20",
                    "市净率小于2",
                    "总市值小于100亿",
                    "流通市值大于50亿",
                ],
            },
            {
                "name": "行业板块",
                "description": "限定行业或板块范围的筛选",
                "examples": [
                    "新能源板块",
                    "白酒板块",
                    "半导体行业",
                    "银行股",
                ],
            },
            {
                "name": "指数成分",
                "description": "指定指数成分股内筛选",
                "examples": [
                    "沪深300成分股",
                    "上证50成分股",
                    "中证500成分股",
                    "科创50成分股",
                ],
            },
        ],
        "limitations": [
            "ROE、净利润增长率、股息率等财务报表指标不在快照中，暂不支持；可先选股再查财务",
        ],
    }
