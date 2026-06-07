"""Structured stock data adapter backed by the backend market service."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from langchain.tools import tool


PROJECT_ROOT = Path(__file__).resolve().parents[3]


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
        return _structured_single_stock_text(target, market_service, question)
    if target_type in {"sector", "industry"}:
        return _structured_sector_text(target, market_service)
    if target_type == "index":
        return _structured_index_text(target, market_service)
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


@tool("structured_stock_data")
def structured_stock_data_tool(query: str) -> str:
    """查询单只 A 股的结构化行情、财务、公司概况和股东数据。"""
    return structured_stock_data_query(query)


def _structured_single_stock_text(target: str, market_service: Any, question: str = "") -> str:
    code = _extract_stock_code(target)
    if not code:
        return "错误：结构化个股数据查询需要 6 位 A 股股票代码。"

    sections = [
        ("行情数据", "quote", lambda: market_service.get_stock_quote(code)),
        ("财务指标", "financial", lambda: market_service.get_stock_financial(code)),
        ("公司概况", "profile", lambda: market_service.get_stock_profile(code)),
        ("股东信息", "holders", lambda: market_service.get_stock_holders(code)),
    ]
    sections.extend(_stock_question_specific_sections(code, question, market_service))
    return _format_sections("结构化个股数据", [f"股票代码: {code}"], sections)


def _stock_question_specific_sections(code: str, question: str, market_service: Any) -> list[tuple[str, str, Any]]:
    text = question or ""
    sections: list[tuple[str, str, Any]] = []
    needs_year_performance = any(term in text for term in ["今年", "年内", "今年以来", "涨跌幅", "涨了", "跌了"])
    needs_latest_report = any(term in text for term in ["财报", "报告期", "亏损", "亏了", "净利润", "利润", "营收", "业绩"])
    broad_stock_check = any(term in text for term in ["怎么样", "怎样", "怎么看", "能买吗", "值得", "适合", "投资"])
    if needs_year_performance or broad_stock_check:
        sections.append(
            (
                "年内表现",
                "year_performance",
                lambda: market_service.query_financial_data(f"{code} 今年以来涨跌幅 年内涨跌幅 近一年历史行情 最新价"),
            )
        )
    if needs_latest_report or broad_stock_check:
        sections.append(
            (
                "最新财报利润",
                "latest_report_profit",
                lambda: market_service.query_financial_data(
                    f"{code} 最新财报 报告期 营业收入 净利润 归母净利润 扣非净利润 亏损额"
                ),
            )
        )
    return sections


def _structured_sector_text(target: str, market_service: Any) -> str:
    name = _strip_target_value(target).replace("板块", "").replace("行业", "").strip()
    if not name:
        return "错误：结构化板块数据查询需要板块或行业名称。"
    sections = [
        ("行情数据", "sector_quote", lambda: market_service.get_sector_quote(name)),
        ("估值与基本面", "sector_valuation", lambda: market_service.query_financial_data(f"{name} 板块 估值 基本面 财务指标")),
        ("成分股与资金", "sector_components", lambda: market_service.query_financial_data(f"{name} 板块 成分股 主力资金 涨跌幅")),
        ("历史对比", "sector_history", lambda: market_service.query_financial_data(f"{name} 板块 近一年历史行情 同比 环比")),
    ]
    return _format_sections("结构化板块数据", [f"目标: {name}"], sections)


def _structured_index_text(target: str, market_service: Any) -> str:
    name = _strip_target_value(target)
    if not name:
        return "错误：结构化指数数据查询需要指数名称。"
    sections = [
        ("行情数据", "index_quote", lambda: market_service.get_index_quote(name)),
        ("估值数据", "index_valuation", lambda: market_service.query_financial_data(f"{name} 指数估值 市盈率 市净率 股息率")),
        ("成分与权重", "index_components", lambda: market_service.query_financial_data(f"{name} 成分股 权重 涨跌幅")),
        ("历史对比", "index_history", lambda: market_service.query_financial_data(f"{name} 近一年历史行情 涨跌幅 同比 环比")),
    ]
    return _format_sections("结构化指数数据", [f"目标: {name}"], sections)


def _structured_fund_text(target: str, market_service: Any) -> str:
    name = _strip_target_value(target)
    if not name:
        return "错误：结构化基金数据查询需要基金名称。"
    sections = [
        ("净值与规模", "fund_nav", lambda: market_service.query_financial_data(f"{name} 基金 净值 规模 最新涨跌幅")),
        ("持仓配置", "fund_holdings", lambda: market_service.query_financial_data(f"{name} 基金 持仓 行业配置 重仓股")),
        ("历史收益与回撤", "fund_return", lambda: market_service.query_financial_data(f"{name} 基金 历史收益 回撤 同比 环比")),
    ]
    return _format_sections("结构化基金数据", [f"目标: {name}"], sections)


def _structured_market_overview_text(target: str, market_service: Any) -> str:
    name = _strip_target_value(target) or "A股市场"
    sections = [
        ("主要指数", "market_indexes", lambda: market_service.query_financial_data(f"{name} 主要指数行情 涨跌幅 成交额")),
        ("涨跌分布", "market_breadth", lambda: market_service.query_financial_data(f"{name} 涨跌分布 上涨家数 下跌家数")),
        ("行业板块", "market_sectors", lambda: market_service.query_financial_data(f"{name} 行业板块涨跌 资金流向")),
        ("估值与历史", "market_valuation", lambda: market_service.query_financial_data(f"{name} 估值 历史行情")),
    ]
    return _format_sections("结构化市场数据", [f"目标: {name}"], sections)


def _format_sections(
    heading: str,
    metadata: list[str],
    sections: list[tuple[str, str, Any]],
) -> str:
    lines = [f"## {heading}", *metadata, "数据来源: backend market_service -> mx_data"]
    for title, data_type, loader in sections:
        lines.append("")
        lines.append(f"### {title}")
        try:
            result = loader()
        except Exception as exc:
            lines.append(f"未获取 {title}: {exc}")
            continue
        lines.extend(_format_service_result(result, data_type, title))
    return "\n".join(lines)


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
        quota = "，额度降级" if meta.get("quota_exhausted") else ""
        lines.append(f"数据状态: {cache_state}{quota}")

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

    fields = [str(field) for field in fieldnames[:8]]
    if not fields and isinstance(rows[0], dict):
        fields = [str(field) for field in list(rows[0].keys())[:8]]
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
