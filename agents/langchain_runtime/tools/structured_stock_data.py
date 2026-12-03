"""Structured stock data adapter backed by the backend market service."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from langchain.tools import tool


PROJECT_ROOT = Path(__file__).resolve().parents[3]

# 表格列裁剪：多行明细按 8 列，单行快照保留全部（评分卡要读换手率/动态 PE/ROE）
_MAX_TABLE_FIELDS = 8
_MAX_SNAPSHOT_FIELDS = 24


def structured_market_data_query(query: str) -> str:
    """Fetch structured market data for stocks, sectors, indexes and funds."""
    params = _parse_query_params(query)
    target_type = params.get("target_type") or ("single_stock" if _extract_stock_code(query) else "")
    target = params.get("target") or query
    question = params.get("question", "")
    try:
        market_service = _get_market_service()
    except Exception as exc:
        return f"结构化行情数据查询异常: 后端行情服务不可用: {exc}"

    if target_type == "single_stock":
        return _structured_single_stock_text(target, market_service, question, params.get("sections", ""))
    if target_type in {"sector", "industry"}:
         return _structured_sector_text(target, market_service, question)
    if target_type == "index":
         return _structured_index_text(target, market_service, question)
    if target_type == "fund":
        return _structured_fund_text(target, market_service)
    if target_type == "market":
        return _structured_market_overview_text(target, market_service)
    return "错误：结构化行情数据查询需要 target_type 和 target。"


def structured_stock_data_query(query: str) -> str:
    """Backward-compatible stock data entrypoint."""
    return structured_market_data_query(query)


@tool("structured_market_data")
def structured_market_data_tool(query: str) -> str:
    """查询结构化行情数据，支持个股、板块、指数、基金和市场。"""
    return structured_market_data_query(query)


_ALL_SECTIONS: tuple[str, ...] = ("quote", "financial", "profile", "holders", "technical")
# 问题相关的附加段归到所属主段，便于按 sections 裁剪
_SECTION_OF_DATA_TYPE = {
    "year_performance": "quote",
    "latest_report_profit": "financial",
    "technical_indicators": "quote",
 }
 
 
 # 指数名称 -> 中证指数代码（成分权重接口只支持 000 开头的中证系指数）

_INDEX_WEIGHT_CODES = {
    "沪深300": "000300",
    "上证50": "000016",
    "中证500": "000905",
    "中证1000": "000852",
    "中证100": "000903",
    "中证800": "000906",
    "上证180": "000010",
}


def _match_index_alias(name: str) -> str:
    """带后缀的指数名（沪深300指数） -> 权重代码；未命中给空串。"""
    text = (name or "").replace("指数", "").strip()
    return _INDEX_WEIGHT_CODES.get(text, "")


def _question_hint(target: str) -> str:
    """取 target 里的 question= 参数（规划器拼参时带问题原文，用于按需附加数据段）。"""
    params = _parse_query_params(target or "")
    return params.get("question", "") or (target or "")


def _structured_single_stock_text(
    target: str,
    market_service: Any,
    question: str = "",
    sections_param: str = "",
) -> str:
    code = _extract_stock_code(target)
    if not code:
        return "错误：结构化个股数据查询需要 6 位 A 股股票代码。"

    requested = {name.strip() for name in (sections_param or "").split(",") if name.strip()}
    # 未指定或出现未知段时退回全量，保持无 sections 参数时的旧行为
    if not requested or not requested <= set(_ALL_SECTIONS):
        requested = set(_ALL_SECTIONS)

    available = [
        ("行情数据", "quote", lambda: market_service.get_stock_quote(code)),
        ("财务指标", "financial", lambda: market_service.get_stock_financial(code)),
        ("公司概况", "profile", lambda: market_service.get_stock_profile(code)),
        ("股东信息", "holders", lambda: market_service.get_stock_holders(code)),
        ("技术指标与信号", "technical", lambda: market_service.get_stock_indicators(code, days=60)),
    ]
    sections = [section for section in available if section[1] in requested]
    sections.extend(
        extra
        for extra in _stock_question_specific_sections(code, question, market_service)
        if _SECTION_OF_DATA_TYPE.get(extra[1]) in requested and extra[1] not in {s[1] for s in sections}
    )
    return _format_sections("结构化个股数据", [f"股票代码: {code}"], sections)


def _stock_question_specific_sections(code: str, question: str, market_service: Any) -> list[tuple[str, str, Any]]:
    text = question or ""
    sections: list[tuple[str, str, Any]] = []
    needs_year_performance = any(term in text for term in ["今年", "年内", "今年以来", "涨跌幅", "涨了", "跌了"])
    needs_latest_report = any(term in text for term in ["财报", "报告期", "亏损", "亏了", "净利润", "利润", "营收", "业绩"])
    broad_stock_check = any(term in text for term in ["怎么样", "怎样", "怎么看", "能买吗", "值得", "适合", "投资"])
    if needs_year_performance or broad_stock_check:
        # 行情快照已含「年初至今涨跌幅」，不再发自然语言查询
        sections.append(
            ("年内表现", "year_performance", lambda: market_service.get_stock_quote(code))
        )
    if needs_latest_report or broad_stock_check:
        # 财务摘要直接返回最近报告期（营收/净利润/ROE 等全量指标）
        sections.append(
            ("最新财报利润", "latest_report_profit", lambda: market_service.get_stock_financial(code))
        )
    # 技术面问题（走势/金叉/超买/支撑压力）附带指标与语义信号
    needs_technical = any(
        term in text
        for term in ["技术", "金叉", "死叉", "超买", "超卖", "macd", "kdj", "rsi", "均线", "布林", "压力", "支撑"]
    )
    if needs_technical:
        sections.append(
            ("技术指标与信号", "technical_indicators", lambda: market_service.get_stock_indicators(code, days=60))
        )
    return sections


def _structured_sector_text(target: str, market_service: Any, question: str = "") -> str:
    name = _strip_target_value(target).replace("板块", "").replace("行业", "").strip()
    if not name:
        return "错误：结构化板块数据查询需要板块或行业名称。"
    sections = [
        ("行情数据", "sector_quote", lambda: market_service.get_sector_quote(name)),
        ("成分股", "sector_components", lambda: market_service.get_industry_components(name)),
    ]
    # 板块资讯（同花顺日度汇总：涨跌/资金/领涨股），明确问资讯/消息/资金时附带
    question = question or _question_hint(target)
    if any(term in question for term in ("资讯", "消息", "新闻", "资金", "领涨")):
        sections.append(("板块资讯", "board_summary", lambda: market_service.get_board_summary()))
    return _format_sections("结构化板块数据", [f"目标: {name}"], sections)


def _structured_index_text(target: str, market_service: Any, question: str = "") -> str:
    name = _strip_target_value(target)
    if not name:
        return "错误：结构化指数数据查询需要指数名称。"
    sections = [
        ("行情数据", "index_quote", lambda: market_service.get_index_quote(name)),
    ]
    question = question or _question_hint(target)
    # 涉及估值（贵不贵/PE/PB/分位）时附带指数估值段；成分权重用「成分/权重」触发
    if any(term in question for term in ("估值", "贵不贵", "pe", "pb", "市盈", "市净", "分位")):
        sections.append(("指数估值", "index_valuation", lambda: market_service.get_index_valuation(name)))
    if any(term in question for term in ("成分", "权重", "持仓")):
        code = _INDEX_WEIGHT_CODES.get(name) or _match_index_alias(name)
        if code:
            sections.append(
                ("成分权重", "index_cons_weight", lambda: market_service.get_index_cons_weight(code))
            )
    return _format_sections("结构化指数数据", [f"目标: {name}"], sections)


def _structured_fund_text(target: str, market_service: Any) -> str:
    raw = _strip_target_value(target)
    code = _extract_stock_code(raw) or raw
    if not code:
        return "错误：结构化基金数据查询需要基金代码（6 位数字）。"
    sections = [
        ("净值走势", "fund_nav", lambda: market_service.get_fund_nav(code)),
    ]
    return _format_sections("结构化基金数据", [f"目标: {code}"], sections)


def _structured_market_overview_text(target: str, market_service: Any) -> str:
    name = _strip_target_value(target) or "A股市场"
    sections = [
        ("主要指数", "market_indexes", lambda: market_service.get_index_quote("沪深300")),
        ("涨跌分布", "market_breadth", lambda: market_service.get_market_breadth()),
    ]
    return _format_sections("结构化市场数据", [f"目标: {name}"], sections)

def _format_sections(
    heading: str,
    metadata: list[str],
    sections: list[tuple[str, str, Any]],
) -> str:
    lines = [f"## {heading}", *metadata, "数据来源: akshare（仅 MX_APIKEY 已配置并回退时为妙想）"]
    # 各 section 的 loader 走市场服务缓存，并发执行可省掉串行等待
    if len(sections) <= 1:
        loaded = [_run_section(section) for section in sections]
    else:
        with ThreadPoolExecutor(max_workers=min(len(sections), 6)) as pool:
            loaded = list(pool.map(_run_section, sections))

    for (title, _data_type, _loader), section_lines in zip(sections, loaded):
        lines.append("")
        lines.append(f"### {title}")
        lines.extend(section_lines)
    return "\n".join(lines)


def _run_section(section: tuple[str, str, Any]) -> list[str]:
    title, data_type, loader = section
    try:
        result = loader()
    except Exception as exc:
        return [f"未获取 {title}: {exc}"]
    return _format_service_result(result, data_type, title)


def _get_market_service():
    import sys

    backend_dir = PROJECT_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from app.services import market_service

    return market_service


def _extract_stock_code(query: str) -> str:
    match = re.search(r"(?<!\d)([0-9]{6})(?!\d)", query or "")
    return match.group(1) if match else ""


def _parse_query_params(query: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for part in (query or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value:
            params[key] = value
    return params


def _strip_target_value(value: str) -> str:
    text = (value or "").strip()
    if ";" not in text:
        return text
    params = _parse_query_params(text)
    return params.get("target", text).strip()


def _format_service_result(result: Any, data_type: str, title: str) -> list[str]:
    if not isinstance(result, dict):
        return [f"未获取 {title}: 返回格式异常"]
    if not result.get("success"):
        error = result.get("error") or result.get("message") or "接口未返回成功状态"
        return [f"未获取 {title}: {error}"]

    lines: list[str] = []
    query = result.get("query")
    if query:
        lines.append(f"查询语句: {query}")
    meta = result.get("_mx_meta") or {}
    if isinstance(meta, dict) and meta:
        cache_state = "缓存" if meta.get("from_cache") else "实时"
        quota = "，数据降级" if meta.get("quota_exhausted") else ""
        lines.append(f"数据状态: {cache_state}{quota}")

    # 技术指标：klines/indicators 是并行数组而非 tables；输出最新指标行 + 语义信号摘要
    if result.get("indicators"):
        series = result["indicators"]
        latest = series[-1] if isinstance(series[-1], dict) else {}
        lines.append(f"最新指标（{latest.get('日期')}）: " + "，".join(
            f"{key}={value}" for key, value in latest.items() if key != "日期" and value is not None
        ))
        summary = result.get("signal_summary")
        if summary:
            lines.append(f"信号速览: {summary}")
        for sig in (result.get("signals") or [])[:5]:
            lines.append(f"- {sig.get('date')} {sig.get('name')}（{sig.get('type')}）: {sig.get('detail')}")
        return lines

    tables = result.get("tables") or []
    if not tables:
         return [*lines, f"未获取 {title}: 无表格数据"]
 
    for idx, table in enumerate(tables[:3], start=1):
         lines.extend(_format_table(table, default_name=f"{data_type}_{idx}"))
    return lines


def _format_table(table: Any, default_name: str) -> list[str]:
    if not isinstance(table, dict):
        return ["(表格格式异常)"]
    rows = table.get("rows") or []
    fieldnames = table.get("fieldnames") or table.get("fieldNames") or []
    name = table.get("sheet_name") or table.get("name") or default_name
    lines = [f"#### {name}"]
    if not rows:
        lines.append("(无数据)")
        return lines

    # 单行快照表（行情/财务）截断列等于丢字段：换手率、动态 PE、ROE 都在第 8 列之后，
    # 评分卡据此算分。只有多行明细表才按 8 列裁剪以控制 token。
    max_fields = _MAX_SNAPSHOT_FIELDS if len(rows) <= 2 else _MAX_TABLE_FIELDS
    fields = [str(field) for field in fieldnames[:max_fields]]
    if not fields and isinstance(rows[0], dict):
        fields = [str(field) for field in list(rows[0].keys())[:max_fields]]
    if not fields:
        lines.extend(f"- {row}" for row in rows[:8])
        return lines

    lines.append("| " + " | ".join(fields) + " |")
    lines.append("|" + "|".join(["---"] * len(fields)) + "|")
    for row in rows[:12]:
        if isinstance(row, dict):
            values = [str(row.get(field, "")) for field in fields]
        elif isinstance(row, list):
            values = [str(row[idx]) if idx < len(row) else "" for idx, _ in enumerate(fields)]
        else:
            values = [str(row), *[""] * (len(fields) - 1)]
        lines.append("| " + " | ".join(values) + " |")
    if len(rows) > 12:
        lines.append(f"*(仅显示前12行，共{len(rows)}行)*")
    return lines
