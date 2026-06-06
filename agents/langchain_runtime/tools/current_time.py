"""LangChain adapter for current time context."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from langchain.tools import tool


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def current_time_query(_: str = "") -> str:
    """Return current date/time context for time-sensitive financial search."""
    shanghai_now = _now_shanghai()
    utc_now = shanghai_now.astimezone(UTC)
    return "\n".join(
        [
            "## 当前时间",
            f"当前日期: {shanghai_now.date().isoformat()}",
            f"Asia/Shanghai: {shanghai_now.strftime('%Y-%m-%d %H:%M:%S %Z%z')}",
            f"UTC: {utc_now.strftime('%Y-%m-%d %H:%M:%S %Z%z')}",
        ]
    )


@tool("current_time")
def current_time_tool(query: str = "") -> str:
    """获取当前世界时间，适合在搜索最新金融数据前确认当前日期。"""
    return current_time_query(query)


def _now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)
