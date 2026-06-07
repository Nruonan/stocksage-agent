"""LangChain adapter for Buffett-style value investing evaluation."""

from __future__ import annotations

import re

from langchain.tools import tool

from agents.text_truncation import truncate_at_natural_boundary


def buffett_query(query: str) -> str:
    """Run Buffett-style value investing evaluation for a concrete A-share code."""
    query = (query or "").strip()
    if not query:
        return "错误：请输入包含股票代码的巴菲特评估请求。"

    code_match = re.search(r"(?:^|[^\d])([603]\d{5})(?:$|[^\d])", query)
    if not code_match:
        return "错误：巴菲特评估需要明确的 6 位 A 股股票代码。"

    stock_code = code_match.group(1)
    stock_name = _extract_stock_name(query, stock_code)
    try:
        from agents.langchain_runtime.buffett import evaluate_buffett_stream

        parts: list[str] = []
        errors: list[str] = []
        for event in evaluate_buffett_stream(stock_code=stock_code, stock_name=stock_name):
            if not isinstance(event, dict):
                continue
            if event.get("type") == "delta":
                parts.append(event.get("content") or event.get("text") or "")
            elif event.get("type") == "error":
                errors.append(event.get("content") or event.get("message") or "巴菲特评估失败")
        if errors and not parts:
            return "\n".join(errors)
        text = "".join(parts).strip()
        if not text:
            return "巴菲特评估未返回有效内容。"
        return truncate_at_natural_boundary(text, 5000, "\n\n…（巴菲特评估结果已截断）")
    except Exception as exc:
        return f"巴菲特评估异常: {exc}"


@tool("buffett")
def buffett_tool(query: str) -> str:
    """巴菲特价值投资评估工具，输入必须包含 6 位 A 股股票代码。"""
    return buffett_query(query)


def _extract_stock_name(query: str, stock_code: str) -> str:
    patterns = [
        rf"([\u4e00-\u9fa5A-Za-z0-9]+)[（(]{stock_code}[）)]",
        rf"{stock_code}[）)]?([\u4e00-\u9fa5A-Za-z0-9]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, query)
        if match:
            return match.group(1).strip()
    return ""
