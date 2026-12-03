"""
智能股票分析助手 — 行情数据服务层

封装金融数据查询、解析和格式化逻辑，供API路由层调用。
 含妙想 mx_data 计时缓存与兜底通道不可用时的缓存降级（meta.quota_exhausted 为通用降级标记）。
"""

from __future__ import annotations

import copy
import logging
import math
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

# 确保skills路径可导入
_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent  # backend/app/services -> project root
_AGENTS_DIR = _PROJECT_ROOT / "agents"
_SKILLS_DATA = _PROJECT_ROOT / "skills" / "金融数据" / "mx-data"

for p in [_AGENTS_DIR, _SKILLS_DATA, str(_PROJECT_ROOT)]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.config import settings
from app.services.mx_timed_cache import get_mx_timed_cache, mx_cache_ttl_seconds
from app.services.quality_service import attach_financial_quality
from app.utils.mx_fixture import try_load_raw_fixture
from app.utils.mx_quota import MX_QUOTA_HINT, is_mx_quota_exhausted, quota_exhausted_no_cache_message
from app.utils.units import humanize_amount_row
from app.services import akshare_service, akshare_market_service, indicator_service, market_name_index
from app.services.market_code import parse_market_code

# 仪表盘指数卡片：从 mx tables 中解析列名（妙想返回的表头差异较大）
_PRICE_HDR = re.compile(
    r"点位|最新点|收盘点|指数点位|收盘价|最新价|现价|收盘|价格|数值|行情|昨收|今开|当前价|最新报价|报价",
    re.I,
)
_CHANGE_HDR = re.compile(
    r"涨跌幅|涨跌幅度|当日涨幅|日涨跌幅|涨跌|涨幅|变动率",
    re.I,
)
_DATE_HDR = re.compile(r"日期|时间|^date$", re.I)
_LONG_PRICE_LABEL = re.compile(
    r"点位|最新点|收盘点|指数点位|收盘价|最新价|现价|收盘|价格|最新|上证|深证|成指|沪深300|创业板指",
)
_LONG_CHANGE_LABEL = re.compile(r"涨跌幅|涨跌幅度|当日涨幅|涨跌|涨幅|变动率")


def _parse_pct_cell(val: Any) -> Optional[float]:
    """解析涨跌幅单元格为浮点数（百分比数值，不带 % 也可）"""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        x = float(val)
        return x if math.isfinite(x) else None
    s = str(val).strip()
    if not s or s in ("--", "—", "-", "暂无"):
        return None
    s = re.sub(r"[%％,，]", "", s)
    s = s.replace("＋", "+").replace("−", "-").replace("－", "-")
    m = re.search(r"[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?", s, re.I)
    if not m:
        return None
    try:
        x = float(m.group(0))
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _cell_at(names: list, row: dict, idx: int) -> Any:
    if idx < 0 or not isinstance(row, dict):
        return None
    if idx >= len(names):
        return None
    return row.get(names[idx])


def _heuristic_index_from_row(row: dict, names: list[str]) -> tuple[Optional[str], Optional[float]]:
    """列名无法识别时，按数值量级与 % 符号兜底"""
    change: Optional[float] = None
    price_disp: Optional[str] = None
    best: float = -1.0
    keys = [n for n in names if n in row] if names else list(row.keys())
    for k in keys:
        if _DATE_HDR.search(str(k)):
            continue
        raw = row[k]
        if raw is None:
            continue
        sv = str(raw).strip()
        if not sv:
            continue
        if "%" in sv or "％" in sv:
            p = _parse_pct_cell(sv)
            if p is not None:
                change = p
            continue
        p = _parse_pct_cell(sv)
        if p is None:
            continue
        # A 股主要指数点位多在数百～数万之间
        if 500 <= abs(p) <= 50000:
            if abs(p) > best:
                best = abs(p)
                price_disp = sv
    return price_disp, change


def _extract_index_card_one_table(t0: dict) -> tuple[Optional[str], Optional[float]]:
    """从 mx_data 单个 sheet 解析点位与涨跌幅（字段名与行结构随品种变化较大）"""
    names: list = list(t0.get("fieldnames") or t0.get("fieldNames") or [])
    rows = t0.get("rows") or []
    if not rows:
        return None, None

    # 长表：恰两列，每行一个指标
    if len(names) == 2:
        lk, vk = names[0], names[1]
        price_s: Optional[str] = None
        change_v: Optional[float] = None
        for r in rows:
            if not isinstance(r, dict):
                continue
            lab = str(r.get(lk, "")).strip()
            raw = r.get(vk)
            if _LONG_CHANGE_LABEL.search(lab):
                c = _parse_pct_cell(raw)
                if c is not None:
                    change_v = c
            elif _LONG_PRICE_LABEL.search(lab):
                if price_s is None and raw is not None and str(raw).strip():
                    price_s = str(raw).strip()
        if price_s or change_v is not None:
            return price_s, change_v

    date_idx = next((i for i, n in enumerate(names) if _DATE_HDR.search(str(n))), -1)
    data_row = rows[-1] if date_idx >= 0 and len(rows) > 1 else rows[0]

    if isinstance(data_row, list):
        pi = next((i for i, n in enumerate(names) if _PRICE_HDR.search(str(n))), -1)
        ci = next((i for i, n in enumerate(names) if _CHANGE_HDR.search(str(n))), -1)
        raw_p = data_row[pi] if 0 <= pi < len(data_row) else None
        raw_c = data_row[ci] if 0 <= ci < len(data_row) else None
        ps = str(raw_p).strip() if raw_p is not None and str(raw_p).strip() else None
        cv = _parse_pct_cell(raw_c)
        if ps or cv is not None:
            return ps, cv
        return None, None

    if isinstance(data_row, dict):
        pi = next((i for i, n in enumerate(names) if _PRICE_HDR.search(str(n))), -1)
        ci = next((i for i, n in enumerate(names) if _CHANGE_HDR.search(str(n))), -1)
        raw_p = _cell_at(names, data_row, pi)
        raw_c = _cell_at(names, data_row, ci)
        ps = str(raw_p).strip() if raw_p is not None and str(raw_p).strip() else None
        cv = _parse_pct_cell(raw_c)
        if ps or cv is not None:
            return ps, cv
        return _heuristic_index_from_row(data_row, names)

    return None, None


def _extract_index_card_from_tables(tables: list) -> tuple[Optional[str], Optional[float]]:
    """从 mx_data 全部 sheet 解析仪表盘展示字段（妙想常返回多表，首表可能是说明性空表）"""
    if not tables:
        return None, None
    merged_p: Optional[str] = None
    merged_c: Optional[float] = None
    for t in tables:
        if not isinstance(t, dict):
            continue
        p, c = _extract_index_card_one_table(t)
        if p is not None and c is not None:
            return p, c
        if merged_p is None and p is not None:
            merged_p = p
        if merged_c is None and c is not None:
            merged_c = c
        if merged_p is not None and merged_c is not None:
            return merged_p, merged_c
    return merged_p, merged_c


def _enrich_index_quote_result(result: dict) -> dict:
    """成功返回时附加 display_*，供前端直接使用；deepcopy 避免污染进程内缓存对象"""
    if not result.get("success"):
        return result
    out = copy.deepcopy(result)
    price, chg = _extract_index_card_from_tables(out.get("tables") or [])
    if price is not None:
        out["display_price"] = price
    if chg is not None:
        out["display_change_pct"] = chg
    return out


def _mx_result_meta(*, from_cache: bool, quota_exhausted: bool, channel: str, source: str = "", stale_seconds: Optional[float] = None) -> dict:
    ttl = int(mx_cache_ttl_seconds())
    m = {
        "from_cache": from_cache,
        "quota_exhausted": quota_exhausted,
        "cache_ttl_seconds": ttl,
        "channel": channel,
        "source": source or channel,
        "fetched_at": akshare_service.now_text(),
    }
    if stale_seconds is not None:
        m["stale_seconds"] = round(float(stale_seconds), 1)
    if quota_exhausted:
        m["hint"] = MX_QUOTA_HINT
    return m


def _attach_meta(payload: dict, meta: dict) -> dict:
    out = copy.deepcopy(payload)
    out["_mx_meta"] = meta
    return out


def _humanize_amounts(payload: dict) -> dict:
    """把表格行里的「元 / 股」大数换算成亿、万，避免展示 187482000000 这类长数字。"""
    if not isinstance(payload, dict) or not payload.get("success"):
        return payload
    tables = payload.get("tables")
    if not isinstance(tables, list) or not tables:
        return payload
    out = copy.deepcopy(payload)
    for table in out["tables"]:
        rows = table.get("rows") if isinstance(table, dict) else None
        if isinstance(rows, list):
            table["rows"] = [
                humanize_amount_row(row) if isinstance(row, dict) else row for row in rows
            ]
    return out


def _finalize(payload: dict, *, data_type: str, identifier: str = "", record: bool = True) -> dict:
    """统一出口：先做金额换算，再附加数据质量信息（前端与 Agent 共用同一份可读数据）。"""
    return attach_financial_quality(
        _humanize_amounts(payload),
        data_type=data_type,
        identifier=identifier,
        record=record,
    )


# =============================================================================
# akShare 主数据路径
# =============================================================================
#
# 输出沿用妙想的 tables 契约（sheet_name / fieldnames / rows），因此前端
# Dashboard.vue、StockAnalysis.vue 与 quality_service 的结构校验无需改动。
# 列名统一映射成前端已识别的中文列名，避免前端再做一层字段猜测。

logger = logging.getLogger(__name__)

_QUOTE_FIELDS = (
    "名称",
    "代码",
    "最新价",
    "涨跌幅",
    "涨跌额",
    "今开",
    "最高",
    "最低",
    "昨收",
    "成交量",
    "成交额",
    "换手率",
    "量比",
    "市盈率-动态",
    "市净率",
    "总市值",
    "流通市值",
    "60日涨跌幅",
    "年初至今涨跌幅",
)

_INDEX_FIELDS = (
    "名称",
    "代码",
    "最新价",
    "涨跌幅",
    "涨跌额",
    "今开",
    "昨收",
    "最高",
    "最低",
    "成交额",
    "换手率",
    "市盈率-动态",
    "市净率",
)

_SECTOR_FIELDS = (
    "板块名称",
    "板块代码",
    "最新价",
    "涨跌幅",
    "涨跌额",
    "总市值",
    "换手率",
    "上涨家数",
    "下跌家数",
    "领涨股票",
    "领涨股票-涨跌幅",
)

# akshare 列名 -> 前端已识别的规范列名
_PROFILE_ALIASES = (
    ("证券简称", ("股票简称", "证券简称", "名称")),
    ("行业", ("行业", "所属行业")),
    ("总股本", ("总股本",)),
    ("流通股", ("流通股", "流通股本")),
    ("总市值", ("总市值",)),
    ("流通市值", ("流通市值",)),
    ("上市时间", ("上市时间", "上市日期")),
)

_HOLDER_ALIASES = (
    ("股东名称", ("股东名称", "持有人名称")),
    ("股份类型", ("股份类型",)),
    ("持股数量", ("持股数量", "持股数")),
    ("持股比例", ("持股比例", "占总股本持股比例")),
    ("增减", ("增减",)),
    ("变动比率", ("变动比率",)),
)
def _ak_payload(query: str, dataset: str, fieldnames: list, rows: list, sheet_name: str, meta: Optional[dict] = None) -> dict:
    """组装 akshare 结果（只保留有值的列，避免前端出现整列为空的卡片）。"""
    present = [f for f in fieldnames if any(f in row for row in rows)]
    payload = {
        "success": True,
        "query": query,
        "tables": [{"sheet_name": sheet_name, "fieldnames": present, "rows": rows}],
        "condition_parts": [],
        "total_rows": len(rows),
        "error": None,
    }
    m = _mx_result_meta(
        from_cache=False,
        quota_exhausted=False,
        channel=dataset,
        source=dataset,
    )
    if isinstance(meta, dict):
        m["from_cache"] = bool(meta.get("from_cache", False))
        m["source"] = str(meta.get("source") or m["source"])
        if meta.get("stale_seconds") is not None:
            m["stale_seconds"] = round(float(meta["stale_seconds"]), 1)
    payload["_mx_meta"] = m
    return payload


def _ak_error(query: str, error: str) -> dict:
    return {
        "success": False,
        "query": query,
        "tables": [],
        "condition_parts": [],
        "total_rows": 0,
        "error": error,
    }


def _mx_key_configured() -> bool:
    return bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")


def _ak_or_mx(query: str, dataset: str, loader, mx_query: str) -> dict:
    """akshare 主路径取数；失败且配置了 MX_APIKEY 时回退妙想自然语言查询。"""
    try:
        return loader()
    except akshare_service.AkshareError as exc:
        reason = str(exc)
        logger.warning("akshare 取数失败(%s)：%s", dataset, reason)

    if not _mx_key_configured():
        return _ak_error(query, reason)

    fallback = query_financial_data(mx_query)
    meta = fallback.get("_mx_meta") if isinstance(fallback, dict) else None
    if isinstance(meta, dict):
        meta["fallback_from"] = "akshare"
        meta["fallback_reason"] = reason
    return fallback


def _normalize_row(row: dict, aliases: tuple) -> dict:
    """按别名表抽取规范列，丢弃未命中的原始列。"""
    out: dict = {}
    for target, sources in aliases:
        for src in sources:
            value = row.get(src)
            if value is not None and str(value).strip() not in ("", "--"):
                out[target] = value
                break
    return out


def _hist_rows_for(mc, start: str, end: str, adjust: str) -> list[dict]:
    """按市场取历史日 K（cn 走 A 股链路，hk/us 走独立链路）。"""
    if mc.market == "hk":
        return akshare_market_service.hk_hist(mc.symbol, start, end, adjust)
    if mc.market == "us":
        return akshare_market_service.us_hist(mc.symbol, start, end, adjust)
    return akshare_service.stock_hist(mc.symbol, start, end, adjust)


def _load_quote(code: str) -> dict:
    mc = parse_market_code(code)
    if mc.market == "hk":
        row = akshare_market_service.hk_quote_row(mc.symbol)
        meta = None
        source = "stock_hk_spot_em"
    elif mc.market == "us":
        row = akshare_market_service.us_quote_row(mc.symbol)
        meta = None
        source = "stock_us_spot_em"
    else:
        rows, meta = akshare_service.stock_spot_all_with_meta()
        row = next(
            (r for r in rows if str(r.get("代码") or "").strip().upper() == mc.symbol.upper()),
            None,
        )
        source = "stock_zh_a_spot_em"
        if row is None:
            raise akshare_service.AkshareError(
                f"未找到股票代码 {mc.symbol} 的实时行情",
                kind="not_found",
                source=source,
            )
    if not any(f in row for f in ("最新价", "涨跌幅")):
        raise akshare_service.AkshareError(
            f"{code} 行情缺少最新价/涨跌幅字段",
            kind="parse",
            source=source,
        )
    return _ak_payload(
        f"{code} 实时行情（akshare: {source}）",
        f"akshare:spot:{mc.market}" if mc.market != "cn" else "akshare:spot",
        list(_QUOTE_FIELDS),
        [row],
        "个股行情",
        meta=meta,
    )


def _load_index(name: str) -> dict:
    label = (name or "").strip()
    mapping, meta = akshare_service.index_spot_map_with_meta()
    row = mapping.get(label)
    if row is None:
        for full_name, candidate in mapping.items():
            if label in full_name or full_name in label:
                row = candidate
                break
    if row is None:
        raise akshare_service.AkshareError(
            f"未找到指数 {label} 的实时行情",
            kind="not_found",
            source="index_zh_spot_em",
        )
    payload = _ak_payload(
        f"{name} 指数行情（akshare: index_zh_spot_em）",
        "akshare:index",
        list(_INDEX_FIELDS),
        [row],
        "指数行情",
        meta=meta,
    )
    price = row.get("最新价")
    if price is not None:
        payload["display_price"] = price
    change = _parse_pct_cell(row.get("涨跌幅"))
    if change is not None:
        payload["display_change_pct"] = change
    return payload


def _load_financial(code: str) -> dict:
    mc = parse_market_code(code)
    if mc.market == "hk":
        data = akshare_market_service.hk_financial(mc.symbol)
        source = "stock_hk_financial_indicator_em"
    elif mc.market == "us":
        data = akshare_market_service.us_financial(mc.symbol)
        source = "stock_financial_us_analysis_indicator_em"
    else:
        data = akshare_service.stock_financial_latest(mc.symbol)
        source = "stock_financial_abstract"
    period = data["period"]
    metrics = data["metrics"]
    label = f"{period[:4]}-{period[4:6]}-{period[6:8]}" if len(period) >= 8 else (period or "最新")
    row = {"报告期": label, **metrics}
    return _ak_payload(
        f"{code} 财务指标（akshare: {source} 报告期 {label}）",
        "akshare:financial",
        ["报告期", *metrics.keys()],
        [row],
        "财务指标",
    )


def _load_profile(code: str) -> dict:
    row = _normalize_row(akshare_service.stock_profile(code), _PROFILE_ALIASES)
    if not row:
        raise akshare_service.AkshareError(
            f"{code} 公司概况无可用字段",
            kind="parse",
            source="stock_individual_info_em",
        )
    return _ak_payload(
        f"{code} 公司概况（akshare: stock_individual_info_em）",
        "akshare:profile",
        [name for name, _ in _PROFILE_ALIASES],
        [row],
        "公司概况",
    )


def _load_holders(code: str) -> dict:
    raws = akshare_service.stock_holders(code)
    rows = [_normalize_row(r, _HOLDER_ALIASES) for r in raws]
    rows = [r for r in rows if r]
    if not rows:
        raise akshare_service.AkshareError(
            f"{code} 十大股东无可用字段",
            kind="parse",
            source="stock_gdfx_top_10_em",
        )
    return _ak_payload(
        f"{code} 十大股东（akshare: stock_gdfx_top_10_em）",
        "akshare:holders",
        [name for name, _ in _HOLDER_ALIASES],
        rows,
        "十大股东",
    )


def _load_sector(name: str) -> dict:
    row = akshare_service.sector_row(name)
    return _ak_payload(
        f"{name}板块行情（akshare: stock_board_industry_name_em）",
        "akshare:sector",
        list(_SECTOR_FIELDS),
        [row],
        "板块行情",
    )


def _fetch_mx_data_live(query: str) -> dict:
    """直连妙想 mx_data；MX_REPLAY_FIXTURES 时优先读本地原始 JSON（不修额度）"""
    import mx_data as _mx

    result = {
        "success": False,
        "query": query,
        "tables": [],
        "condition_parts": [],
        "total_rows": 0,
        "error": None,
    }

    raw_fixture = try_load_raw_fixture("mx_data", query)
    if raw_fixture is not None:
        try:
            tables, condition_parts, total_rows, error = _mx.MXData.parse_result(raw_fixture)
            if error:
                result["error"] = f"[fixture] {error}"
                return result
            result["success"] = True
            result["tables"] = tables
            result["condition_parts"] = condition_parts
            result["total_rows"] = total_rows
            return result
        except Exception as e:
            result["error"] = f"[fixture] 解析失败: {e}"
            return result

    key_ok = bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")
    if not key_ok:
        result["error"] = "MX_APIKEY 未配置，且无匹配的本地 fixture（设置 MX_REPLAY_FIXTURES=1 并放置 JSON）"
        return result

    try:
        querier = _mx.MXData(api_key=settings.MX_APIKEY)
        raw_result = querier.query(query)
        tables, condition_parts, total_rows, error = _mx.MXData.parse_result(raw_result)

        if error:
            result["error"] = error
            return result

        result["success"] = True
        result["tables"] = tables
        result["condition_parts"] = condition_parts
        result["total_rows"] = total_rows
        return result

    except Exception as e:
        result["error"] = str(e)
        return result


def query_financial_data(query: str) -> dict:
    """执行金融数据查询并返回结构化结果（带计时缓存与额度降级）

    缓存键为规范化后的自然语言 query：
    - 相同查询串在 TTL 内不会重复请求妙想；
    - 股票代码 / 财务指标不同会得到不同 query，从而自动区分。
    """
    result = {
        "success": False,
        "query": query,
        "tables": [],
        "condition_parts": [],
        "total_rows": 0,
        "error": None,
    }

    key_missing = not settings.MX_APIKEY or settings.MX_APIKEY == "your-mx-apikey-here"
    if key_missing and not settings.MX_REPLAY_FIXTURES:
        result["error"] = "MX_APIKEY 未配置"
        return result

    cache = get_mx_timed_cache()
    ttl = mx_cache_ttl_seconds()
    key = cache.make_key("mx_data", query)

    fresh = cache.get_fresh(key, ttl)
    if fresh is not None:
        return _attach_meta(
            fresh,
            _mx_result_meta(from_cache=True, quota_exhausted=False, channel="mx_data"),
        )

    live = _fetch_mx_data_live(query)

    if live["success"]:
        cache.set(key, live)
        return _attach_meta(
            live,
            _mx_result_meta(from_cache=False, quota_exhausted=False, channel="mx_data"),
        )

    err = live.get("error") or ""
    if is_mx_quota_exhausted(err):
        stale = cache.get_stale(key)
        if stale:
            merged = copy.deepcopy(stale)
            merged["success"] = True
            merged["query"] = query
            return _attach_meta(
                merged,
                _mx_result_meta(from_cache=True, quota_exhausted=True, channel="mx_data"),
            )
        live["error"] = quota_exhausted_no_cache_message(err)
        return live

    return live


def get_stock_quote(code: str) -> dict:
    """查询个股实时行情（akshare 全市场快照，文件缓存优先）

    akshare 快照本身已含 OHLC/昨收/换手率/估值，供前端「当日价位快照」图使用。
    """
    from app.services.stock_file_cache import get_stock_file_cache
    fc = get_stock_file_cache()

    cached = fc.get(code, "quote", same_day_only=True)
    if cached and cached.get("data"):
        cached_data = cached["data"]
        if cached_data.get("success"):
            return _finalize(cached_data, data_type="quote", identifier=code)

    result = _ak_or_mx(
        f"{code} 实时行情",
        "akshare:spot",
        lambda: _load_quote(code),
        f"{code} 最新价 涨跌幅 涨跌额 今开 开盘 最高 最低 昨收 昨收盘价 成交量 成交额 换手率",
    )
    if result.get("success"):
        result = _finalize(result, data_type="quote", identifier=code, record=False)
        fc.set(code, "quote", result)
    return _finalize(result, data_type="quote", identifier=code)


def get_stock_financial(code: str, indicators: str = "净利润 营业收入 净资产收益率 每股收益") -> dict:
    """查询个股财务指标（akshare 返回最新报告期全量指标）

    indicators 仅用于妙想回退路径：akshare 的财务摘要已包含全部指标。
    """
    from app.services.stock_file_cache import get_stock_file_cache
    fc = get_stock_file_cache()

    cached = fc.get(code, "financial")
    if cached and cached.get("data") and cached["data"].get("success"):
        return _finalize(cached["data"], data_type="financial", identifier=code)

    result = _ak_or_mx(
        f"{code} 财务指标",
        "akshare:financial",
        lambda: _load_financial(code),
        f"{code} {indicators}",
    )
    if result.get("success"):
        result = _finalize(result, data_type="financial", identifier=code, record=False)
        fc.set(code, "financial", result)
    return _finalize(result, data_type="financial", identifier=code)


def get_stock_profile(code: str) -> dict:
    """查询公司概况（文件缓存优先）"""
    from app.services.stock_file_cache import get_stock_file_cache
    fc = get_stock_file_cache()

    cached = fc.get(code, "profile")
    if cached and cached.get("data") and cached["data"].get("success"):
        return _finalize(cached["data"], data_type="profile", identifier=code)

    result = _ak_or_mx(
        f"{code} 公司概况",
        "akshare:profile",
        lambda: _load_profile(code),
        f"{code} 公司简介 主营业务 成立时间 董事长 总股本",
    )
    if result.get("success"):
        result = _finalize(result, data_type="profile", identifier=code, record=False)
        fc.set(code, "profile", result)
    return _finalize(result, data_type="profile", identifier=code)


def get_stock_holders(code: str) -> dict:
    """查询十大股东（文件缓存优先）"""
    from app.services.stock_file_cache import get_stock_file_cache
    fc = get_stock_file_cache()

    cached = fc.get(code, "holders")
    if cached and cached.get("data") and cached["data"].get("success"):
        return _finalize(cached["data"], data_type="holders", identifier=code)

    result = _ak_or_mx(
        f"{code} 十大股东",
        "akshare:holders",
        lambda: _load_holders(code),
        f"{code} 十大股东",
    )
    if result.get("success"):
        result = _finalize(result, data_type="holders", identifier=code, record=False)
        fc.set(code, "holders", result)
    return _finalize(result, data_type="holders", identifier=code)


def get_index_quote(index_name: str = "沪深300") -> dict:
    """查询指数行情（附带 display_price / display_change_pct 供仪表盘稳定展示）"""
    result = _ak_or_mx(
        f"{index_name} 指数行情",
        "akshare:index",
        lambda: _load_index(index_name),
        f"{index_name} 最新点位 涨跌幅",
    )
    enriched = _enrich_index_quote_result(result)
    return _finalize(enriched, data_type="index", identifier=index_name)


def get_sector_quote(sector_name: str) -> dict:
    """查询板块行情"""
    result = _ak_or_mx(
        f"{sector_name}板块行情",
        "akshare:sector",
        lambda: _load_sector(sector_name),
        f"{sector_name}板块最新行情",
    )
    return _finalize(result, data_type="sector", identifier=sector_name)


_MAX_HISTORY_DAYS = 30


def get_stock_history(code: str, days: int = _MAX_HISTORY_DAYS, adjust: str = "") -> dict:
    """个股历史日线（最多 30 个交易日；adjust="qfq" 为前复权）"""
    hold = max(1, min(int(days or _MAX_HISTORY_DAYS), _MAX_HISTORY_DAYS))
    end = date.today()
    # 日历日冗余 3 倍，保证覆盖 hold 个交易日（含周末与节假日）
    start = end - timedelta(days=hold * 3)
    mc = parse_market_code(code)
    try:
        rows = _hist_rows_for(
            mc, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), adjust
        )
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{code} 历史行情", str(exc))

    rows = rows[-hold:]
    if not rows:
        return _ak_error(f"{code} 历史行情", "未获取到足够的交易日数据")

    payload = _ak_payload(
        f"{code} 近 {hold} 个交易日（akshare: stock_zh_a_hist_em）",
        "akshare:history",
        list(rows[0].keys()),
        rows,
        "历史行情",
    )
    return _finalize(payload, data_type="history", identifier=code)


def get_fund_nav(code: str) -> dict:
    """开放式基金净值走势"""
    try:
        rows = akshare_service.fund_nav(code)
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{code} 基金净值", str(exc))

    fields = [key for key in rows[0].keys()] if rows else []
    payload = _ak_payload(
        f"{code} 基金净值（akshare: fund_open_fund_info_em）",
        "akshare:fund",
        fields,
        rows,
        "基金净值",
    )
    return attach_financial_quality(payload, data_type="fund", identifier=code)


def get_market_breadth() -> dict:
    """全市场涨跌分布与总成交额"""
    try:
        stats, meta = akshare_service.market_breadth_with_meta()
    except akshare_service.AkshareError as exc:
        return _ak_error("A股涨跌分布", str(exc))

    row = {
        "股票总数": stats["total"],
        "上涨家数": stats["up"],
        "下跌家数": stats["down"],
        "平盘家数": stats["flat"],
        "总成交额": stats["amount"],
    }
    payload = _ak_payload(
        "A股涨跌分布（akshare: stock_zh_a_spot_em 统计）",
        "akshare:breadth",
        list(row.keys()),
        [row],
        "涨跌分布",
        meta=meta,
    )
    return _finalize(payload, data_type="breadth", identifier="A股")


def get_index_valuation(index_name: str) -> dict:
    """指数估值（PE/PB 与中位数，乐咕乐股；支持沪深300/上证50/中证500 等主要指数）"""
    try:
         data = akshare_service.index_valuation(index_name)
    except akshare_service.AkshareError as exc:
         return _ak_error(f"{index_name} 指数估值", str(exc))
 
    payload = _ak_payload(
         f"{index_name} 指数估值（akshare: stock_index_pe_lg / stock_index_pb_lg）",
         "akshare:index_valuation",
         ["指数名称", "日期", "指数点位", "滚动市盈率", "滚动市盈率中位数", "等权滚动市盈率", "市净率", "市净率中位数", "等权市净率"],
         [
             {
                 "指数名称": data["index_name"],
                 "日期": data["date"],
                 "指数点位": data["index_value"],
                 "滚动市盈率": data["pe"],
                 "滚动市盈率中位数": data["pe_median"],
                 "等权滚动市盈率": data["pe_equal_weight"],
                 "市净率": data["pb"],
                 "市净率中位数": data["pb_median"],
                 "等权市净率": data["pb_equal_weight"],
             }
         ],
         "指数估值",
    )
    return _finalize(payload, data_type="index_valuation", identifier=index_name)
 
 
def get_index_cons_weight(index_code: str, top: int = 20) -> dict:
    """指数成分权重（中证官网；000 开头指数支持，399 开头明确报错）"""
    try:
         data = akshare_service.index_cons_weight(index_code, top=top)
    except akshare_service.AkshareError as exc:
         return _ak_error(f"{index_code} 成分权重", str(exc))
 
    rows = [
         {"代码": item["code"], "名称": item["name"], "权重%": item["weight"]}
         for item in data["items"]
    ]
    meta_row = {
         "指数代码": data["index_code"],
         "指数名称": data["index_name"],
         "数据日期": data["as_of"],
         "成分股总数": data["total"],
         "权重合计%": data["total_weight"],
    }
    payload = _ak_payload(
         f"{index_code} 指数成分权重前 {top}（akshare: index_stock_cons_weight_csindex）",
         "akshare:index_cons_weight",
         list(meta_row.keys()),
         [meta_row],
         "成分权重（前N）",
    )
    payload["tables"].append(
         {"sheet_name": "权重明细", "fieldnames": ["代码", "名称", "权重%"], "rows": rows}
    )
    return _finalize(payload, data_type="index_cons_weight", identifier=index_code)
 
 
def get_board_summary() -> dict:
    """行业板块日度汇总（涨跌/资金/领涨股，同花顺）— 板块资讯数据源"""
    try:
         rows = akshare_service.board_summary()
    except akshare_service.AkshareError as exc:
         return _ak_error("板块资讯", str(exc))
 
    fields = list(rows[0].keys()) if rows else []
    payload = _ak_payload(
         "行业板块日度汇总（akshare: stock_board_industry_summary_ths）",
         "akshare:board_summary",
         fields,
         rows,
         "板块汇总",
    )
    return _finalize(payload, data_type="board_summary", identifier="板块")

def get_industry_components(name: str) -> dict:
    """行业板块成分股"""
    try:
        rows = akshare_service.industry_cons(name)
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{name}板块成分股", str(exc))

    payload = _ak_payload(
        f"{name}板块成分股（akshare: stock_board_industry_cons_em）",
        "akshare:industry_cons",
        list(rows[0].keys()) if rows else [],
        rows,
        "板块成分股",
    )
    return _finalize(payload, data_type="industry", identifier=name)


def get_stock_minute(code: str, period: str = "1", days: int = 1) -> dict:
    """个股分钟线（分时/5/15/30/60 分钟）"""
    mc = parse_market_code(code)
    try:
        if mc.market == "hk":
            rows = akshare_market_service.hk_hist_min(mc.symbol, period=period, days=days)
        elif mc.market == "us":
            rows = akshare_market_service.us_hist_min(mc.symbol, period=period, days=days)
        else:
            rows = akshare_service.stock_hist_min(mc.symbol, period=period, days=days)
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{code} 分钟线", str(exc))

    series = indicator_service.compute_indicators(rows)
    payload = _ak_payload(
        f"{code} 分钟线（akshare: stock_zh_a_hist_min_em period={period}）",
        "akshare:minute",
        list(rows[0].keys()) if rows else [],
        rows,
        "分钟线",
    )
    # 分钟线也带技术指标，供主图叠加均线/布林与下方 MACD/KDJ/RSI 使用
    payload["indicators"] = series
    return _finalize(payload, data_type="minute", identifier=code)


def get_index_history(name: str, days: int = 30) -> dict:
    """指数日线（首页行情图只开放顶部四个指数）"""
    hold = max(1, min(int(days or 30), 120))
    try:
        rows = akshare_service.index_daily(name, hold)
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{name} 指数日线", str(exc))

    payload = _ak_payload(
        f"{name} 近 {hold} 个交易日（akshare: index_zh_daily_sina）",
        "akshare:index_history",
        list(rows[0].keys()),
        rows,
        "历史行情",
    )
    return _finalize(payload, data_type="index_history", identifier=name, record=False)


def get_index_minute(name: str, period: str = "1", days: int = 1) -> dict:
    """指数分钟线（首页行情图只开放顶部四个指数）"""
    try:
        rows = akshare_service.index_minute(name, period, days)
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{name} 指数分钟线", str(exc))

    payload = _ak_payload(
        f"{name} {period} 分钟线（akshare: stock_zh_a_hist_min_sina）",
        "akshare:index_minute",
        list(rows[0].keys()),
        rows,
        "分钟线",
    )
    return _finalize(payload, data_type="index_minute", identifier=name, record=False)


def get_index_quotes(names: list[str]) -> dict:
    """批量指数行情（一次取数，供仪表盘首屏合并请求使用）"""
    try:
        matched = akshare_service.index_rows_for(names)
    except akshare_service.AkshareError as exc:
        return _ak_error("指数行情", str(exc))

    items = []
    for entry in matched:
        row = entry["row"]
        items.append(
            {
                "name": entry["name"],
                "code": row.get("代码"),
                "price": row.get("最新价"),
                "change": _parse_pct_cell(row.get("涨跌幅")),
                "change_amount": row.get("涨跌额"),
                "open": row.get("今开"),
                "prev_close": row.get("昨收"),
                "high": row.get("最高"),
                "low": row.get("最低"),
                "amount": row.get("成交额"),
            }
        )

    payload = {
        "success": True,
        "query": "，".join(names),
        "items": items,
        "total": len(items),
        "error": None,
    }
    payload["_mx_meta"] = _mx_result_meta(
        from_cache=False,
        quota_exhausted=False,
        channel="akshare:index",
        source="akshare:index",
    )
    return payload


def get_stock_indicators(code: str, days: int = 60) -> dict:
    """个股技术指标（MACD/KDJ/RSI/MA/BOLL），返回与 K 线逐根对齐的序列。

    指标需要预热：先取 4 倍长度（至少 160 个交易日）算完再截取尾部，
    否则 MACD 的 EMA 开头几十根不收敛。
    """
    target = (code or "").strip()
    if not target:
        return _ak_error("技术指标", "股票代码不能为空")

    hold = max(10, min(int(days or 60), 120))
    warmup_days = max(hold * 4, 160)
    end = date.today()
    start = end - timedelta(days=warmup_days * 2)

    mc = parse_market_code(target)
    try:
        rows = _hist_rows_for(
            mc, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), "qfq"
        )
    except akshare_service.AkshareError as exc:
        return _ak_error(f"{target} 技术指标", str(exc))

    series = indicator_service.compute_indicators(rows)[-hold:]
    if not series:
        return _ak_error(f"{target} 技术指标", "未获取到足够的K线用于计算指标")

    klines = rows[-len(series):]
    # 语义信号（金叉/超买/均线多头等）供报告信号速览与 Agent 证据
    signals = indicator_service.compute_signals(rows, indicator_service.compute_indicators(rows))
    payload = {
        "success": True,
        "query": f"{target} 近 {len(series)} 根技术指标",
        "code": target,
        "days": len(series),
        "klines": [
            {
                "日期": item.get("日期"),
                "开盘": item.get("开盘"),
                "收盘": item.get("收盘"),
                "最高": item.get("最高"),
                "最低": item.get("最低"),
                "成交量": item.get("成交量"),
            }
            for item in klines
        ],
        "indicators": series,
        "signals": signals["signals"],
        "signal_summary": signals["summary"],
        "error": None,
    }
    payload["_mx_meta"] = _mx_result_meta(
        from_cache=False,
        quota_exhausted=False,
        channel="akshare:indicators",
        source="akshare:indicators",
    )
    return payload

def _search_candidate(market: str, code: str, name: str) -> dict:
    prefix = "" if market == "cn" else market
    return {"market": market, "code": code, "storage_code": f"{prefix}{code}", "name": name}


def _cn_name_rows() -> list[dict]:
    """A 股代码/名称列表。

    优先用已预热的全市场快照（含代码与名称、有磁盘快照兜底），
    快照不可用时才回退 24h 缓存的代码表（冷启动要翻 18 页，约 30s）。
    """
    try:
        rows = akshare_service.stock_spot_all()
        out = [
            {"code": str(r.get("代码") or "").strip(), "name": str(r.get("名称") or "").strip()}
            for r in rows
        ]
        out = [r for r in out if r["code"]]
        if out:
            return out
    except akshare_service.AkshareError:
        pass
    return akshare_service.stock_code_list()


def search_stocks(keyword: str, market: str = "auto", limit: int = 10) -> dict:
    """按代码或名称搜索标的。

    A 股支持代码与名称（名称源优先用已预热的全市场快照，回退 24h 代码表）；
    港股 / 美股没有廉价的名称来源（东财全市场快照 40s 以上且易限流），只按代码命中。
    """
    text = (keyword or "").strip()
    if not text:
        return {"success": False, "items": [], "error": "请输入代码或名称"}

    scope = (market or "auto").strip().lower()
    if scope not in ("auto", "cn", "hk", "us"):
        scope = "auto"
    allow_cn = scope in ("auto", "cn")
    allow_hk = scope in ("auto", "hk")
    allow_us = scope in ("auto", "us")
    safe_limit = max(1, min(int(limit or 10), 20))

    exact: list[dict] = []
    fuzzy: list[dict] = []

    # 1) 港股 / 美股：代码直配 + 本地名称索引（离线预热，此处不打远端）
    try:
        mc = parse_market_code(text)
    except ValueError:
        mc = None
    if mc is not None and mc.market == "hk" and allow_hk:
        exact.append(_search_candidate("hk", mc.symbol, market_name_index.name_of("hk", mc.symbol)))
    elif mc is not None and mc.market == "us" and allow_us:
        exact.append(_search_candidate("us", mc.symbol, market_name_index.name_of("us", mc.symbol)))
    elif text.isdigit() and len(text) <= 5 and allow_hk:
        hk_code = text.zfill(5)
        exact.append(_search_candidate("hk", hk_code, market_name_index.name_of("hk", hk_code)))

    seen = {item["storage_code"] for item in exact}
    for name_market in ("hk", "us"):
        if (name_market == "hk" and not allow_hk) or (name_market == "us" and not allow_us):
            continue
        for hit in market_name_index.search(name_market, text, safe_limit):
            candidate = _search_candidate(name_market, hit["code"], hit["name"])
            if candidate["storage_code"] in seen:
                continue
            seen.add(candidate["storage_code"])
            fuzzy.append(candidate)

    # 2) A 股代码 / 名称
    if allow_cn:
        try:
            rows = _cn_name_rows()
        except akshare_service.AkshareError as exc:
            if not exact:
                return {"success": False, "items": [], "error": f"代码表不可用：{exc}"}
            rows = []

        for row in rows:
            code = str(row.get("code") or "").strip()
            name = str(row.get("name") or "").strip()
            if not code:
                continue
            if code == text or name == text:
                exact.append(_search_candidate("cn", code, name))
            elif code.startswith(text) or (name and text in name):
                fuzzy.append(_search_candidate("cn", code, name))
            if len(exact) + len(fuzzy) >= safe_limit * 4:
                break

    items = (exact + fuzzy)[:safe_limit]
    return {"success": True, "items": items, "total": len(items), "error": None}
