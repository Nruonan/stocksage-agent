"""
智能股票分析助手 — 智能选股服务层

主路径：akShare 全市场实时快照 + 本地条件过滤（免 Key）。
回退路径：配置了 MX_APIKEY 且本地条件无法解析时，调用妙想 mx-xuangu 自然语言选股。

akShare 快照只含行情与估值字段（价格/涨跌幅/成交额/换手率/量比/PE/PB/市值等），
 ROE、净利润增速等财务条件通过 akshare 财务摘要按代码逐票过滤（见 _screen_financial_filters）。
"""

from __future__ import annotations

import copy
import logging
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

logger = logging.getLogger(__name__)

# 结果展示字段：(规范键, 表头, 原始列名前缀候选, 转换方式, 小数位)
# 原始列名在各数据源下带不同后缀（如「最新价(元) 2026.12.02」），只能前缀匹配；
# kind: text 原样文本 / num 数值 / yi 数值换算成亿。
_DISPLAY_FIELDS = (
    ("代码", "代码", ("代码", "品种代码"), "text", 0),
    ("名称", "名称", ("名称", "品种名称"), "text", 0),
    ("最新价", "最新价(元)", ("最新价",), "num", 2),
    ("涨跌幅", "涨跌幅(%)", ("涨跌幅",), "num", 2),
    ("涨跌额", "涨跌额(元)", ("涨跌额",), "num", 2),
    ("成交额", "成交额(亿)", ("成交额",), "yi", 2),
    ("换手率", "换手率(%)", ("换手率",), "num", 2),
    ("量比", "量比", ("量比",), "num", 2),
    ("市盈率", "市盈率(动)", ("市盈率",), "num", 2),
    ("市净率", "市净率", ("市净率",), "num", 2),
    ("振幅", "振幅(%)", ("振幅",), "num", 2),
    ("ROE", "ROE(%)", ("净资产收益率",), "num", 2),
    ("总市值", "总市值(亿)", ("总市值",), "yi", 2),
    ("流通市值", "流通市值(亿)", ("流通市值",), "yi", 2),
    ("60日涨跌幅", "60日涨跌幅(%)", ("60日涨跌幅",), "num", 2),
)

# 分页约束
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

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


# 财务条件（快照没有的 ROE / 净利润增速类）：关键词候选 -> (财务摘要指标名, 归一化方式)
# growth 归一化：akshare 财务摘要里增长率为小数（0.05=5%），统一 ×100 变百分数，便于与「大于15%」这类条件比较
_FINANCIAL_CONDITION_SPECS = (
    (("ROE", "roe", "净资产收益率"), ("净资产收益率(ROE)", "percent")),
    (("净利润增速", "净利润增长率", "归母净利润增长率", "利润增速"), ("归属母公司净利润增长率", "growth")),
    (("营收增速", "营收增长率", "收入增速", "营业总收入增长率"), ("营业总收入增长率", "growth")),
)

# 财务过滤一次最多核查的候选股数量（按行情条件预筛后的前 N 只），避免逐票拉财务摘要拖垮请求
_FINANCIAL_CHECK_LIMIT = 200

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

def _parse_quantity(value: Any) -> Optional[float]:
    """解析「4.27亿」「673.35万」「115.44|2026三季报」等原始值，统一成基本单位数值。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return _num(value)
    text = str(value).split("|")[0].replace(",", "").strip()
    scale = 1.0
    for suffix in ("亿", "万", "千"):
        if text.endswith(suffix):
            scale = {"亿": 1e8, "万": 1e4, "千": 1e3}[suffix]
            text = text[: -len(suffix)].strip()
            break
    text = text.replace("%", "").strip()
    if not text or text in ("--", "-"):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number * scale if math.isfinite(number) else None


def _convert_value(value: Any, kind: str, digits: int) -> Optional[Any]:
    if value is None:
        return None
    if kind == "text":
        text = str(value).strip()
        return text or None
    number = _parse_quantity(value)
    if number is None:
        return None
    if kind == "yi":
        number /= 1e8
    return round(number, digits)


def _field_map(raw_keys: tuple) -> dict[str, str]:
    """原始列名 -> 规范键（同一批数据列名一致，按列名元组建一次映射即可）。"""
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for raw_key in raw_keys:
        for key, _label, prefixes, _kind, _digits in _DISPLAY_FIELDS:
            if key in used or not raw_key.startswith(prefixes):
                continue
            mapping[raw_key] = key
            used.add(key)
            break
    return mapping


def _normalize_rows(rows: list[dict]) -> list[dict]:
    """把各数据源的原始行转成统一的展示字段（键名、单位、精度一致）。"""
    kinds = {key: (kind, digits) for key, _label, _prefixes, kind, digits in _DISPLAY_FIELDS}
    maps: dict[tuple, dict[str, str]] = {}
    normalized: list[dict] = []
    for row in rows:
        signature = tuple(row.keys())
        mapper = maps.get(signature)
        if mapper is None:
            mapper = maps[signature] = _field_map(signature)
        item: dict = {}
        for raw_key, key in mapper.items():
            kind, digits = kinds[key]
            value = _convert_value(row.get(raw_key), kind, digits)
            if value is not None:
                item[key] = value
        normalized.append(item)
    return normalized


def _columns_for(rows: list[dict]) -> list[dict]:
    """按实际出现的字段生成列元信息，供前端渲染表头与数值格式。"""
    present = {key for row in rows for key in row}
    return [
        {
            "key": key,
            "label": label,
            "align": "left" if kind == "text" else "right",
            "digits": digits,
            "sortable": kind != "text",
        }
        for key, label, _prefixes, kind, digits in _DISPLAY_FIELDS
        if key in present
    ]


def _sort_rows(rows: list[dict], key: str, order: str) -> list[dict]:
    """按数值字段排序；缺失该字段的行始终排在末尾。"""
    valued = [row for row in rows if isinstance(row.get(key), (int, float))]
    missing = [row for row in rows if not isinstance(row.get(key), (int, float))]
    valued.sort(key=lambda row: row[key], reverse=order != "asc")
    return valued + missing


def _paginate(
    payload: dict,
    page: int,
    page_size: int,
    sort_by: Optional[str],
    sort_order: str,
) -> dict:
    """统一做字段归一、排序与分页，只把当前页数据推给前端。"""
    rows = _normalize_rows(payload.get("stocks") or [])
    columns = _columns_for(rows)
    sortable_keys = {col["key"] for col in columns if col["sortable"]}
    # 调用方显式指定排序键但该列不存在时返回 sort_by=None，由调用方披露降级；
    # 未指定排序时沿用历史默认（涨跌幅降序），不影响选股页现有交互。
    if sort_by is None:
        sort_key = "涨跌幅" if "涨跌幅" in sortable_keys else None
    else:
        sort_key = sort_by if sort_by in sortable_keys else None
    if sort_key:
        rows = _sort_rows(rows, sort_key, sort_order)

    total = len(rows)
    total_pages = max(1, math.ceil(total / page_size))
    page = min(max(page, 1), total_pages)
    start = (page - 1) * page_size

    result = {key: value for key, value in payload.items() if key != "stocks"}
    result.update(
        {
            "stocks": rows[start : start + page_size],
            "columns": columns,
            "total_count": total,
            "page": page,
            "page_size": page_size,
            "sort_by": sort_key,
            "sort_order": sort_order if sort_key else None,
        }
    )
    return result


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


def _parse_financial_filters(query: str) -> list:
    """解析 ROE / 净利润增速 / 营收增速类财务条件（快照没有，需逐票查财务摘要）。

    返回 [(指标名, op, 阈值(百分数), 描述)]；阈值统一按百分数口径（ROE 15、增速 10）。
    """
    filters: list = []
    lowered = query or ""
    for keywords, (metric, normalize) in _FINANCIAL_CONDITION_SPECS:
        for keyword in keywords:
            pattern = (
                re.escape(keyword)
                + r"[^0-9\-]{0,6}"
                + _OP_PATTERN
                + r"\s*(-?\d+(?:\.\d+)?)\s*(％|%)?"
            )
            for match in re.finditer(pattern, lowered):
                op = _OP_ALIASES.get(match.group(1))
                if op is None:
                    continue
                threshold = float(match.group(2))
                # 同指标同操作符同阈值只保留一条（「净利润增速」与「利润增速」会重叠命中）
                entry = (metric, op, threshold, f"{keyword} {match.group(1)} {match.group(2)}%")
                if any(e[0] == metric and e[1] == op and e[2] == threshold for e in filters):
                    continue
                filters.append(entry)
    return filters
 
 
def _financial_value(code: str, metric: str) -> Optional[float]:
     """取单只股票某财务指标的百分数值；无数据/解析失败给 None。"""
     try:
         payload = akshare_service.stock_financial_latest(code)
     except akshare_service.AkshareError:
         return None
     raw = (payload.get("metrics") or {}).get(metric)
     if raw is None:
         return None
     value = _parse_quantity(raw)
     if value is None:
         return None
     # 增长率在摘要里是小数（0.05），ROE 等比率是百分数（15.2）：按量级归一到百分数
     if value <= 1.5:
         value *= 100
     return value
 
 
def _apply_financial_filters(rows: list, filters: list) -> tuple[list, list]:
    """对候选股逐票核查财务条件（线程池并发，最多 _FINANCIAL_CHECK_LIMIT 只）。
 
    返回 (通过筛选的行, 附加的 conditions 描述)；候选超出上限时只核查前 N 只并明示截断。
    """
    from concurrent.futures import ThreadPoolExecutor
 
    candidates = rows[:_FINANCIAL_CHECK_LIMIT]
    codes = [str(row.get("代码") or "").strip() for row in candidates]
    metric_names = sorted({f[0] for f in filters})
 
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = dict(zip(codes, pool.map(lambda c: {m: _financial_value(c, m) for m in metric_names}, codes)))
 
    kept = []
    for row, code in zip(candidates, codes):
        metrics = values.get(code) or {}
        ok = True
        for metric, op, threshold, _describe in filters:
            value = metrics.get(metric)
            if value is None or not _compare(value, op, threshold):
                ok = False
                break
        if ok:
            row = dict(row)
            for metric in metric_names:
                value = metrics.get(metric)
                if value is not None:
                    row[metric] = round(value, 2)
            kept.append(row)
    return kept, candidates[len(candidates):]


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


def _attach_quotes(rows: list) -> list:
    """指数成分股只带代码/名称，补一份快照行情，避免表格除代码外整体空着。"""
    if not rows or "最新价" in rows[0]:
        return rows
    try:
        quotes = {
            str(row.get("代码") or "").strip(): row
            for row in akshare_service.stock_spot_all()
        }
    except akshare_service.AkshareError as exc:
        logger.warning("成分股行情补全失败，仅展示代码与名称：%s", exc)
        return rows
    merged = []
    for row in rows:
        code = str(row.get("代码") or row.get("品种代码") or "").strip()
        merged.append({**(quotes.get(code) or {}), **row})
    return merged


def _screen_with_akshare(query: str) -> dict:
    """本地选股：全市场快照（120s 缓存）+ 条件过滤 + 财务条件逐票核查。"""
    universe_rows, universe_desc, universe_errors = _parse_universe(query)
    unknown_filters = list(universe_errors)
    filters, extra_unknown = _parse_filters(query)
    unknown_filters.extend(extra_unknown)
    financial_filters = _parse_financial_filters(query)

    if not filters and not universe_rows and not financial_filters:
        raise akshare_service.AkshareError(
            "未能识别选股条件，支持：涨跌幅/最新价/成交额/换手率/量比/振幅/市盈率/市净率/总市值/流通市值"
            "/ROE/净利润增速/营收增速"
            "（示例：市盈率小于20、涨幅大于2%、成交额大于10亿、股价在10元到20元之间、白酒板块、沪深300成分股、ROE大于15%）",
            kind="not_found",
            source="akshare:screener",
        )

    rows = _attach_quotes(universe_rows) if universe_rows else akshare_service.stock_spot_all()

    conditions: list = list(universe_desc)
    for column, op, threshold, describe in filters:
        # 快照可能降级为腾讯源，缺少成交额/市值等列；此时明确报错，别静默返回 0 只
        if rows and column not in rows[0]:
            raise akshare_service.AkshareError(
                f"当前行情快照缺少「{column}」字段，无法按该条件筛选",
                kind="not_found",
                source="akshare:screener",
            )
        rows = _filter_rows(rows, column, op, threshold)
        conditions.append({"describe": describe, "stock_count": len(rows)})

    # 财务条件在行情条件过滤之后执行：先用快照缩圈，再对候选逐票查财务摘要（有并发与上限）
    truncated = 0
    if financial_filters:
        rows, overflow = _apply_financial_filters(rows, financial_filters)
        truncated = len(overflow)
        for _metric, _op, _threshold, describe in financial_filters:
            conditions.append({"describe": describe, "stock_count": len(rows)})

    payload = {
        "success": True,
        "query": query,
        "total_count": len(rows),
        "data_source": "akshare:stock_zh_a_spot_em",
        # 原始行先整批传出，字段归一与分页统一在 _paginate 里做
        "stocks": rows,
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
    if truncated:
        payload["financial_check_truncated"] = truncated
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


def screen_stocks(
    query: str,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort_by: Optional[str] = None,
    sort_order: str = "desc",
) -> dict:
    """执行选股：akShare 本地过滤优先，无法解析时回退妙想自然语言选股。

    结果统一归一字段后按 page/page_size 分页返回，避免把整表推给前端。
    """
    query = (query or "").strip()
    try:
        screened = _screen_with_akshare(query)
        return _paginate(screened, page, page_size, sort_by, sort_order)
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
    if fallback.get("success"):
        fallback = _paginate(fallback, page, page_size, sort_by, sort_order)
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
             {
                 "name": "财务指标",
                 "description": "ROE / 净利润增速 / 营收增速条件（逐票查最新财报，候选过多时只核查前 200 只）",
                 "examples": [
                     "ROE大于15%",
                     "净资产收益率大于10%",
                     "净利润增速大于20%",
                     "营收增速大于10% 市盈率小于30",
                 ],
             },
         ],
         "limitations": [
             "股息率、经营现金流等指标暂不支持；财务条件按最新报告期核查",
         ],
    }
