"""LangChain adapter for Tavily web search."""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from langchain.tools import tool

from agents.text_truncation import truncate_at_natural_boundary


TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def tavily_search_query(
    query: str,
    current_date: date | None = None,
    time_range: str | None = None,
    max_results: int = 5,
) -> str:
    """Search recent public web information through Tavily."""
    query = (query or "").strip()
    if not query:
        return "错误：搜索内容不能为空"

    api_key = (os.getenv("TAVILY_API_KEY") or "").strip()
    if not api_key:
        return "错误：TAVILY_API_KEY 未配置，无法联网搜索。"

    try:
        current_date = current_date or _today_shanghai()
        resolved_time_range = time_range or _infer_time_range(query)
        search_query = _build_time_aware_query(query, current_date)
        bounded_max_results = min(5, max(3, int(max_results or 5)))
        response = httpx.post(
            TAVILY_SEARCH_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "query": search_query,
                "search_depth": "advanced",
                "max_results": bounded_max_results,
                "time_range": resolved_time_range,
                "include_answer": True,
                "include_raw_content": False,
            },
            timeout=20,
        )
        response.raise_for_status()
        return _format_tavily_result(
            response.json(),
            query,
            current_date=current_date,
            time_range=resolved_time_range,
            max_results=bounded_max_results,
        )
    except Exception as exc:
        return f"Tavily 联网搜索异常: {exc}"


@tool("tavily_search")
def tavily_search_tool(query: str) -> str:
    """联网搜索工具，适合查询最新宏观、政策、行业、海外市场和跨市场金融信息。"""
    return tavily_search_query(query)


def _format_tavily_result(
    result: dict[str, Any],
    query: str,
    *,
    current_date: date | None = None,
    time_range: str = "month",
    max_results: int = 5,
) -> str:
    current_date = current_date or _today_shanghai()
    answer = (result.get("answer") or "").strip()
    items = result.get("results") or []
    lines = [
        "## Tavily 联网搜索结果",
        f"当前日期: {current_date.isoformat()}",
        f"搜索时间范围: {time_range}",
        f"查询: {query}",
    ]
    if answer:
        lines.extend(["", f"摘要: {truncate_at_natural_boundary(answer, 800, '...')}"])
    if not items:
        lines.append("\n未找到相关联网搜索结果")
        return "\n".join(lines)

    lines.append("")
    for idx, item in enumerate(items[:max_results]):
        title = item.get("title") or "无标题"
        url = item.get("url") or ""
        content = item.get("content") or item.get("raw_content") or ""
        published_date = _parse_item_date(item)
        score = item.get("score")
        meta = f" | 相关度: {score}" if score is not None else ""
        lines.append(f"### {idx + 1}. {title}")
        if url:
            lines.append(f"来源: {url}{meta}")
        elif meta:
            lines.append(meta.strip(" |"))
        if published_date:
            stale_label = "（可能滞后）" if _is_stale(published_date, current_date) else ""
            lines.append(f"发布时间: {published_date.isoformat()}{stale_label}")
        else:
            lines.append("发布时间: 未提供（请谨慎判断时效性）")
        if content:
            lines.append(truncate_at_natural_boundary(str(content), 900, "..."))
        lines.append("")
    return "\n".join(lines).strip()


def _today_shanghai() -> date:
    return datetime.now(SHANGHAI_TZ).date()


def _infer_time_range(query: str) -> str:
    text = query or ""
    if any(keyword in text for keyword in ["今天", "今日", "现在", "实时"]):
        return "day"
    if any(keyword in text for keyword in ["本周", "这周", "近一周", "最近一周"]):
        return "week"
    if any(keyword in text for keyword in ["今年", "年内", "全年"]):
        return "year"
    return "month"


def _build_time_aware_query(query: str, current_date: date) -> str:
    year = str(current_date.year)
    current = current_date.isoformat()
    if year in query or current in query:
        return query
    return f"{query} {year} 最新 {current}"


def _parse_item_date(item: dict[str, Any]) -> date | None:
    raw = item.get("published_date") or item.get("date") or item.get("publishedDate")
    if raw:
        parsed = _parse_date_text(str(raw))
        if parsed:
            return parsed

    text = " ".join(str(item.get(key) or "") for key in ("title", "content", "raw_content"))
    return _parse_date_text(text)


def _parse_date_text(text: str) -> date | None:
    match = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = re.search(r"(20\d{2})\s*年", text)
    if match:
        return date(int(match.group(1)), 1, 1)
    return None


def _is_stale(published_date: date, current_date: date) -> bool:
    if published_date.year < current_date.year:
        return True
    return (current_date - published_date).days > 366
