"""Lightweight tool registry for LangChain runtime agents."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable

from .schemas import ToolCapability
from .tools.buffett import buffett_query, buffett_tool
from .tools.current_time import current_time_query, current_time_tool
from .tools.mx_data import mx_data_query, mx_data_tool
from .tools.mx_search import mx_search_query, mx_search_tool
from .tools.structured_stock_data import structured_market_data_query, structured_market_data_tool
from .tools.tavily_search import tavily_search_query, tavily_search_tool


@dataclass(frozen=True)
class ToolDescriptor:
    name: str
    category: str
    capabilities: tuple[ToolCapability, ...]
    freshness: str
    best_for: str
    fallback: str
    langchain_tool: object
    query_func: Callable[[str], str]
    requires_env: tuple[str, ...] = ()

    def is_available(self) -> bool:
        return not self.missing_requirements()

    def missing_requirements(self) -> list[str]:
        return [name for name in self.requires_env if not (os.getenv(name) or "").strip()]

    def context_line(self) -> str:
        requirements = "可用" if self.is_available() else f"缺少 {', '.join(self.missing_requirements())}"
        return (
            f"- {self.name}: {self.category}; capability={','.join(self.capabilities)}; "
            f"freshness={self.freshness}; status={requirements}; best_for={self.best_for}; "
            f"fallback={self.fallback}"
        )


_REGISTRY: dict[str, ToolDescriptor] = {
    "current_time": ToolDescriptor(
        name="current_time",
        category="time",
        capabilities=("time",),
        freshness="real_time",
        best_for="确认当前日期和时区，尤其适合最新行情、新闻和政策问题",
        fallback="没有外部依赖，失败时说明无法确认当前时间",
        langchain_tool=current_time_tool,
        query_func=current_time_query,
    ),
    "tavily_search": ToolDescriptor(
        name="tavily_search",
        category="web_search",
        capabilities=("web_search",),
        freshness="web_recent",
        best_for="宏观、政策、行业、海外市场和跨市场信息",
        fallback="联网失败时尝试使用 A 股资讯搜索，仍不足则标注信息缺口",
        langchain_tool=tavily_search_tool,
        query_func=tavily_search_query,
        requires_env=("TAVILY_API_KEY",),
    ),
    "mx_search": ToolDescriptor(
        name="mx_search",
        category="a_share_search",
        capabilities=("a_share_search",),
        freshness="market_recent",
        best_for="A 股新闻、公告、研报和市场资讯",
        fallback="不可用时说明 MX_APIKEY 缺失或资讯源不可用",
        langchain_tool=mx_search_tool,
        query_func=mx_search_query,
        requires_env=("MX_APIKEY",),
    ),
    "mx_data": ToolDescriptor(
        name="mx_data",
        category="a_share_data",
        capabilities=("a_share_data",),
        freshness="near_real_time",
        best_for="A 股行情、财务、估值、公司资料和股东数据",
        fallback="不可用时说明 MX_APIKEY 缺失，不能编造行情和财务数据",
        langchain_tool=mx_data_tool,
        query_func=mx_data_query,
        requires_env=("MX_APIKEY",),
    ),
    "structured_market_data": ToolDescriptor(
        name="structured_market_data",
        category="a_share_structured_stock_data",
        capabilities=("a_share_data",),
        freshness="near_real_time",
        best_for="稳定查询个股、板块、指数、基金和市场的结构化行情、财务、成分、持仓和历史对比数据",
        fallback="不可用时标注结构化行情数据缺口，不编造行情和财务数据",
        langchain_tool=structured_market_data_tool,
        query_func=structured_market_data_query,
        requires_env=("MX_APIKEY",),
    ),
    "buffett": ToolDescriptor(
        name="buffett",
        category="value_investing",
        capabilities=("value_investing",),
        freshness="derived_from_current_stock_context",
        best_for="明确股票代码后，按能力圈、护城河、管理层、财务健康、估值安全边际和长期前景做价值投资评估",
        fallback="股票代码缺失时先澄清；评估失败时返回错误和信息缺口，不编造结论",
        langchain_tool=buffett_tool,
        query_func=buffett_query,
    ),
}


def all_tool_descriptors() -> list[ToolDescriptor]:
    return list(_REGISTRY.values())


def tools_for_capabilities(capabilities: list[ToolCapability]) -> list[object]:
    selected = descriptors_for_capabilities(capabilities)
    return [item.langchain_tool for item in selected]


def descriptors_for_capabilities(capabilities: list[ToolCapability]) -> list[ToolDescriptor]:
    wanted = set(capabilities)
    return [item for item in _REGISTRY.values() if wanted.intersection(item.capabilities)]


def general_chat_tools() -> list[object]:
    return [
        _REGISTRY["current_time"].langchain_tool,
        _REGISTRY["tavily_search"].langchain_tool,
        _REGISTRY["mx_search"].langchain_tool,
        _REGISTRY["structured_market_data"].langchain_tool,
    ]


def general_chat_tool_context() -> str:
    names = ["current_time", "tavily_search", "mx_search", "structured_market_data"]
    return "## 可用工具注册表\n" + "\n".join(_REGISTRY[name].context_line() for name in names)


def optional_tools_by_name(names: list[str] | None) -> list[object]:
    selected = []
    seen = set()
    for name in names or []:
        normalized = (name or "").strip()
        descriptor = _REGISTRY.get(normalized)
        if descriptor is None or normalized in seen:
            continue
        seen.add(normalized)
        selected.append(descriptor.langchain_tool)
    return selected


def optional_tool_context(names: list[str] | None) -> str:
    descriptors = [_REGISTRY[name] for name in names or [] if name in _REGISTRY]
    if not descriptors:
        return ""
    return "## 用户显式启用的工具\n" + "\n".join(item.context_line() for item in descriptors)


def tool_registry_context(capabilities: list[ToolCapability] | None = None) -> str:
    descriptors = descriptors_for_capabilities(capabilities) if capabilities else all_tool_descriptors()
    return "## 可用工具注册表\n" + "\n".join(item.context_line() for item in descriptors)


def query_registered_tool(name: str, query: str = "") -> str:
    descriptor = _REGISTRY.get(name)
    if descriptor is None:
        return f"错误：未知工具 {name}"
    if not descriptor.is_available():
        missing = ", ".join(descriptor.missing_requirements())
        return f"错误：{descriptor.name} 缺少配置 {missing}。{descriptor.fallback}"
    return descriptor.query_func(query)
