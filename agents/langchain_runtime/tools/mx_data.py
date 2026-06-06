"""LangChain adapter for the mx-data skill."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from langchain.tools import tool


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SKILL_PATH = PROJECT_ROOT / "skills" / "金融数据" / "mx-data"
if str(SKILL_PATH) not in sys.path:
    sys.path.insert(0, str(SKILL_PATH))


def mx_data_query(query: str) -> str:
    """Query A-share market, financial, profile and shareholder data."""
    query = (query or "").strip()
    if not query:
        return "错误：查询内容不能为空"

    api_key = (os.getenv("MX_APIKEY") or "").strip()
    if not api_key:
        return "错误：MX_APIKEY 未配置，无法查询金融数据。"

    try:
        import mx_data as mx

        data_querier = mx.MXData(api_key=api_key)
        result = data_querier.query(query)
        tables, condition_parts, total_rows, error = mx.MXData.parse_result(result)
        if error:
            return f"查询出错: {error}"
        if not tables:
            return "查询未返回任何数据"
        return _format_tables(tables, condition_parts, total_rows)
    except Exception as exc:
        return f"金融数据查询异常: {exc}"


@tool("mx_data")
def mx_data_tool(query: str) -> str:
    """东方财富金融数据查询工具，输入自然语言查询语句。"""
    return mx_data_query(query)


def _format_tables(tables: list, condition_parts: list, total_rows: int) -> str:
    lines = []
    if condition_parts:
        lines.append("## 查询条件")
        lines.extend(str(part) for part in condition_parts)
        lines.append("")
    lines.append(f"## 查询结果（{len(tables)}个表，共{total_rows}行数据）")
    for idx, table in enumerate(tables):
        sheet_name = table.get("sheet_name", f"表{idx + 1}")
        rows = table.get("rows", [])
        fieldnames = table.get("fieldnames", [])
        lines.append(f"\n### {sheet_name}")
        if not rows:
            lines.append("(无数据)")
            continue
        visible_fields = fieldnames[:10]
        lines.append("| " + " | ".join(visible_fields) + " |")
        lines.append("|" + "|".join(["---"] * len(visible_fields)) + "|")
        for row in rows[:30]:
            lines.append("| " + " | ".join(str(row.get(col, "")) for col in visible_fields) + " |")
        if len(rows) > 30:
            lines.append(f"\n*(仅显示前30行，共{len(rows)}行)*")
    return "\n".join(lines)

