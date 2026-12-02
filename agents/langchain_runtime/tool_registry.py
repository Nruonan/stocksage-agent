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
    not_for: str = ""
    required_inputs: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    fallback_tools: tuple[str, ...] = ()
    risk_notes: str = ""

    def is_available(self) -> bool:
        return not self.missing_requirements()

    def missing_requirements(self) -> list[str]:
        return [name for name in self.requires_env if not (os.getenv(name) or "").strip()]

    def context_line(self) -> str:
        requirements = "可用" if self.is_available() else f"缺少 {', '.join(self.missing_requirements())}"
        parts = [
            f"- {self.name}: {self.category}; capability={','.join(self.capabilities)}; "
            f"freshness={self.freshness}; status={requirements}; best_for={self.best_for}; "
            f"fallback={self.fallback}",
        ]
        if self.not_for:
            parts.append(f"not_for={self.not_for}")
        if self.required_inputs:
            parts.append(f"required_inputs={','.join(self.required_inputs)}")
        if self.examples:
            parts.append(f"examples={' | '.join(self.examples)}")
        parts.append(f"fallback_tools={','.join(self.fallback_tools) if self.fallback_tools else 'none'}")
        if self.risk_notes:
            parts.append(f"risk_notes={self.risk_notes}")
        return "; ".join(parts)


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
        not_for="不用于回答不依赖当前日期或时区的通用知识问题",
        required_inputs=(),
        examples=("今天 A 股市场怎么样", "现在北京时间"),
        risk_notes="依赖本机时区配置",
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
        not_for="不用于已有结构化行情数据即可回答的纯个股行情、财务或估值问题",
        required_inputs=("query",),
        examples=("美联储最新政策影响", "海外 AI 芯片限制 最新消息", "不要用于 300750 当前 PE 和 ROE"),
        fallback_tools=("mx_search",),
        risk_notes="依赖 TAVILY_API_KEY；网页结果可能滞后或缺少发布时间",
    ),
    "mx_search": ToolDescriptor(
        name="mx_search",
        category="a_share_search",
        capabilities=("a_share_search",),
        freshness="market_recent",
        best_for="A 股个股新闻/公告/研报（akShare 定向接口：stock_news_em / stock_individual_notice_report / stock_research_report_em）",
        fallback="不可用时说明资讯源受限；板块级资讯需配置 MX_APIKEY 兜底",
        langchain_tool=mx_search_tool,
        query_func=mx_search_query,
        requires_env=(),
        not_for="不用于获取结构化行情、估值、财务表格或普通知识解释",
        required_inputs=("query",),
        examples=("300750 最新 利空 公告 研报", "半导体板块 最新 资讯", "不要用于 什么是分散投资"),
        risk_notes="数据来自 akshare（东财），受东财接口限流影响；板块资讯与语义搜索需 MX_APIKEY 兜底",
    ),
    "mx_data": ToolDescriptor(
        name="mx_data",
        category="a_share_data",
        capabilities=("a_share_data",),
        freshness="near_real_time",
        best_for="A 股行情、财务、估值、公司资料和股东数据",
        fallback="主数据源已切 akShare；mx_data 仅在显式调用或排查时使用，不可编造行情和财务数据",
        langchain_tool=mx_data_tool,
        query_func=mx_data_query,
        requires_env=("MX_APIKEY",),
        fallback_tools=("structured_market_data",),
        not_for="通用聊天主链路优先使用 structured_market_data，不直接扩大 mx_data 触发面",
        required_inputs=("query",),
        examples=("600519 最新财务指标", "沪深300 指数估值"),
        risk_notes="保留的妙想自然语言查询通道；行情/财务/概况/股东/指数/板块的主链路已切 akshare",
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
        requires_env=(),
        not_for="用于无法确认目标类型或目标名称的问题",
        required_inputs=("target_type", "target"),
        examples=("300750 当前 PE 和 ROE", "target_type=sector; target=半导体", "target_type=market; target=A股市场"),
        risk_notes="数据来自 akshare；行情/指数受东财 push2 限流影响，限流时回退过期快照或妙想兜底",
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
        not_for="不用于短线交易、技术择时、未显式启用 buffett 的普通投资建议",
        required_inputs=("stock_code",),
        examples=("用巴菲特工具分析 600519", "按巴菲特框架看 300750"),
        risk_notes="必须由用户显式启用；输出为价值投资框架下的模型推理",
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
