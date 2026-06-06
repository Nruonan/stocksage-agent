"""LangChain adapter for the mx-search skill."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from langchain.tools import tool

from agents.text_truncation import truncate_at_natural_boundary


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SKILL_PATH = PROJECT_ROOT / "skills" / "资讯搜索" / "mx-search"
if str(SKILL_PATH) not in sys.path:
    sys.path.insert(0, str(SKILL_PATH))


def mx_search_query(query: str) -> str:
    """Search A-share news, reports, announcements and market information."""
    query = (query or "").strip()
    if not query:
        return "错误：搜索内容不能为空"

    api_key = (os.getenv("MX_APIKEY") or "").strip()
    if not api_key:
        return "错误：MX_APIKEY 未配置，无法搜索资讯。"

    try:
        import mx_search as mx

        search_client = mx.MXSearch(api_key=api_key)
        return _format_search_result(search_client.search(query), query)
    except Exception as exc:
        return f"资讯搜索异常: {exc}"


@tool("mx_search")
def mx_search_tool(query: str) -> str:
    """东方财富金融资讯搜索工具，输入自然语言搜索语句。"""
    return mx_search_query(query)


def _format_search_result(result: dict, query: str) -> str:
    if result.get("status") != 0:
        return f"## 资讯搜索结果\n查询: {query}\n错误: 状态码 {result.get('status')} - {result.get('message', '')}"

    data = result.get("data", {})
    inner_data = data.get("data", {})
    search_response = inner_data.get("llmSearchResponse", {})
    items = search_response.get("data", [])
    if not items:
        return f"未找到与'{query}'相关的最新金融资讯"

    type_map = {"REPORT": "研报", "NEWS": "新闻", "ANNOUNCEMENT": "公告"}
    lines = [f"## 资讯搜索结果", f"查询: {query}", f"共找到 {len(items)} 条相关资讯\n"]
    for idx, item in enumerate(items[:15]):
        title = item.get("title", "无标题")
        info_type = type_map.get(item.get("informationType", ""), item.get("informationType", "") or "资讯")
        meta = []
        if item.get("entityFullName"):
            meta.append(f"证券: {item.get('entityFullName')}")
        if item.get("insName"):
            meta.append(f"机构: {item.get('insName')}")
        if item.get("date"):
            meta.append(f"日期: {str(item.get('date')).split()[0]}")
        lines.append(f"### {idx + 1}. {title}")
        lines.append(f"类型: {info_type} | {' | '.join(meta)}")
        if item.get("rating"):
            lines.append(f"评级: {item.get('rating')}")
        content = item.get("content", "")
        if content:
            lines.append("")
            lines.append(truncate_at_natural_boundary(content, 2500, "..."))
        lines.append("")
    if len(items) > 15:
        lines.append(f"*(仅显示前15条，共{len(items)}条)*")
    return "\n".join(lines)
