"""LangChain coordinator for chat routing and aggregation."""

from __future__ import annotations

import logging
import re
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Iterator

from langchain.agents import create_agent

from agents.text_truncation import truncate_at_natural_boundary

from .advisor import run_advisor
from .context import compact_history
from .data_analysis import run_data_analysis
from .disclaimer import disclaimer_delta, has_disclaimer
from .event_adapter import final_text_from_result, stream_to_events
from .llm_factory import create_chat_model, resolve_llm_settings
from .middleware import handle_tool_errors
from .observability import llm_done_event, llm_error_event, llm_start_event, start_timer
from .schemas import AgentReport, EvidenceItem, RouteDecision
from .sentiment import run_sentiment
from .tool_registry import (
    general_chat_tool_context,
    general_chat_tools,
    optional_tool_context,
    optional_tools_by_name,
    query_registered_tool,
)

logger = logging.getLogger(__name__)


COORD_DATA_MAX_CHARS = 2200
COORD_SENTIMENT_MAX_CHARS = 2200
COORD_ADVISOR_MAX_CHARS = 1600
COORD_MERGE_SECTION_MAX_CHARS = 2600
COORD_MERGE_OUTPUT_CHARS_HINT = 1000
GENERAL_CHAT_EXTRA_BODY = {"enable_thinking": False}
GENERAL_CHAT_TOOLS = general_chat_tools()
GENERAL_RESEARCH_MAX_CHARS = 4500
AGENT_RESULT_CACHE_TTL_SECONDS = 600
_AGENT_RESULT_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}


GENERAL_CHAT_PROMPT = (
    "你是通用金融聊天助手，必须直接给出可见回答，不输出思考过程。"
    "你可以使用工具获取最新信息："
    "current_time 用于确认当前日期和世界时间；"
    "tavily_search 用于联网搜索宏观、政策、行业、海外市场和跨市场信息；"
    "mx_search 用于搜索 A 股个股新闻、公告、研报（akShare 定向接口），板块级资讯走妙想兜底；"
    "structured_market_data 用于查询 A 股个股、板块、指数、基金和市场的结构化行情、财务、估值和公司数据"
    "（数据源为 akShare，无需 API Key）。"
    "当用户显式启用 buffett 工具且问题包含 6 位 A 股股票代码时，"
    "buffett 用于生成巴菲特价值投资框架评估。"
    "涉及最新行情、新闻、政策、行业景气、估值、财务数据、是否适合买入/配置时，"
    "必须先确认当前日期，且必须优先基于工具返回的信息回答；工具不可用或结果不足时，要明确说明信息缺口，不能编造数据。"
    "如果工具结果标注“可能滞后”或发布时间明显早于当前日期，不能把它当作最新结论。"
    "当上下文中包含“工具预检上下文”时，最终回答不要复述工具调用过程或工具原文，"
    "应优先按“结论、关键依据、风险点、信息缺口、观察条件”分层输出。"
    "如历史消息中包含用户投资偏好，必须结合风险承受度、投资风格、投资期限、"
    "目标收益、最大仓位、最大回撤和偏好/排除行业来判断。"
    "遇到“适合买吗/能不能买/值不值得关注”这类问题，先给明确结论，"
    "再按“匹配度、主要理由、风险点、仓位或观察条件”简要展开。"
    "不要承诺收益；所有内容仅供参考，不构成投资建议。"
)


ROUTER_PROMPT = """你是金融分析系统的路由调度器。只判断是否需要调用后台分析智能体。

可调用模块：
- data：行情、财务、估值、基本面数据
- sentiment：新闻、舆情、公告、研报、市场情绪
- advisor：投资参考、买卖参考、仓位建议、综合建议

请输出 JSON，格式为 {"agents": ["data"], "reason": "简短原因"}。
若无需调用，输出 {"agents": [], "reason": "无需调用"}。
"""


def coordinator_chat_stream(user_message: str, history: list | None, agent_system) -> Iterator[dict]:
    yield {"type": "thinking", "content": "正在分析您的问题...\n"}
    stock_info = _extract_stock_info(user_message, history or [])

    yield {"type": "status", "content": "路由决策：正在判断是否调用分析引擎...\n"}
    agents_to_call = _select_agents(user_message, history or [])
    yield {"type": "status", "content": f"路由结果: {_agents_label(agents_to_call)}\n"}

    if not agents_to_call:
        yield from _handle_general(user_message, history or [], stock_info)
        yield {"type": "done"}
        return

    code = stock_info.get("code", "")
    name = stock_info.get("name", "")
    if not code:
        yield _build_clarification_event(user_message, history or [], agents_to_call, stock_info)
        yield {"type": "done"}
        return

    agent_results = {}
    yield {"type": "status", "content": "正在调用分析引擎（带输出篇幅限制）...\n"}

    parallel_agents = [agent for agent in ("data", "sentiment") if agent in agents_to_call]
    if parallel_agents:
        yield {"type": "thinking", "content": "> 正在并行调用数据与舆情分析...\n"}
        for agent_name, result_text in _run_base_agents_parallel(parallel_agents, code, name):
            agent_results[agent_name] = result_text
            yield {"type": "status", "content": f"{_agents_label([agent_name])}完成\n"}

    if "advisor" in agents_to_call:
        yield {"type": "thinking", "content": "> 正在整合数据与舆情，生成投资参考...\n"}
        agent_results["advisor"] = run_advisor(
            _build_advisor_input(agent_results, code, name, _build_agent_reports(agent_results)),
            max_answer_chars=COORD_ADVISOR_MAX_CHARS,
        )
        yield {"type": "status", "content": "投资分析完成\n"}

    yield {"type": "status", "content": "\n---\n"}
    answer_parts: list[str] = []
    for event in _stream_aggregated_response(user_message, agent_results, agents_to_call, code, name):
        if event.get("type") == "delta":
            answer_parts.append(event.get("content") or event.get("text") or "")
        yield event
    # #30：多 Agent 合并结果同样在出口补齐免责
    if not has_disclaimer("".join(answer_parts)):
        yield {"type": "delta", "content": disclaimer_delta()}
    if len(agent_results) > 1:
        yield {"type": "summary", "content": "以上为各分析引擎输出的整合结果，仅供参考，不构成投资建议。"}
    elif agent_results:
        yield {"type": "summary", "content": "分析已完成，仅供参考，不构成投资建议。"}
    yield {"type": "done"}


def coordinator_general_chat_stream(
    user_message: str,
    history: list | None = None,
    selected_tools: list[str] | None = None,
    session_entity=None,
) -> Iterator[dict]:
    """通用金融聊天：不进入股票 Agent 路由。

    阶段 7 起 core 模式（`GENERAL_CHAT_PIPELINE=core`）已下线：该分支不经过
    `general_chat/pipeline.py`，无法享受意图路由与惰性调度，保留只会造成两条链路行为不一致。
    """
    yield {"type": "thinking", "content": "正在准备通用金融回答...\n"}
    pipeline_mode = (os.getenv("GENERAL_CHAT_PIPELINE") or "v2").strip().lower()

    if pipeline_mode != "v1":
        from agents.langchain_runtime.general_chat.pipeline import general_chat_stream

        yield from general_chat_stream(
            user_message=user_message,
            history=history or [],
            selected_tools=selected_tools or [],
            session_entity=session_entity,
        )
        yield {"type": "done"}
        return

    if selected_tools:
        yield from _handle_general(user_message, history or [], {}, selected_tools=selected_tools or [])
    else:
        yield from _handle_general(user_message, history or [], {})
    yield {"type": "done"}


def _select_agents(message: str, history: list) -> list[str]:
    keyword_agents = _keyword_route(message)
    if keyword_agents:
        return keyword_agents

    try:
        model = create_chat_model(temperature=0, max_tokens=256, streaming=False)
        compact = compact_history(history, profile="standard")
        messages = [{"role": "system", "content": ROUTER_PROMPT}]
        messages.extend(compact)
        messages.append({"role": "user", "content": message})
        result = model.invoke(messages)
        parsed = _parse_route_text(getattr(result, "content", "") or str(result))
        if parsed is not None:
            return parsed
    except Exception as exc:
        logger.warning("路由 LLM 调用失败，降级为关键词路由: error=%s", exc)
    return _keyword_route(message)


def _parse_route_text(raw: str) -> list[str] | None:
    if not raw:
        return None
    import json

    text = raw.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        parsed = RouteDecision.model_validate(json.loads(text))
    except Exception:
        return None
    order = ("data", "sentiment", "advisor")
    seen = set()
    return [name for name in order if name in parsed.agents and not (name in seen or seen.add(name))]


def _keyword_route(message: str) -> list[str]:
    agents: list[str] = []
    if any(kw in message for kw in ["新闻", "舆情", "情绪", "资讯", "公告", "研报"]):
        agents.append("sentiment")
    if any(kw in message for kw in ["财务", "营收", "利润", "ROE", "PE", "估值", "行情", "价格", "涨跌"]):
        agents.append("data")
    if any(kw in message for kw in ["建议", "推荐", "买卖", "买入", "卖出", "投资建议", "投资价值"]):
        agents.append("advisor")
    order = ("data", "sentiment", "advisor")
    return [agent for agent in order if agent in agents]


def _build_clarification_event(message: str, history: list, agents_to_call: list[str], stock_info: dict) -> dict:
    missing = []
    questions = []
    if not stock_info.get("code"):
        missing.append("stock_code")
        questions.append("请补充 6 位 A 股股票代码，例如 600519。")
    if "advisor" in agents_to_call and not _has_preference_context(history):
        questions.append("如果需要投资参考，也可以补充投资期限、风险承受度或仓位约束。")
    content = "为了给出更准确的分析，需要先澄清：\n" + "\n".join(f"- {item}" for item in questions)
    return {
        "type": "delta",
        "stage": "clarification_needed",
        "content": content,
        "questions": questions,
        "missing": missing,
        "original_message": message,
        "agents": agents_to_call,
    }


def _has_preference_context(history: list) -> bool:
    for item in history or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "")
        if "用户投资偏好" in content or "风险承受" in content or "最大回撤" in content:
            return True
    return False


def _build_agent_reports(agent_results: dict) -> list[AgentReport]:
    reports = []
    for agent_name in ("data", "sentiment", "advisor"):
        text = (agent_results.get(agent_name) or "").strip()
        if not text:
            continue
        reports.append(_text_to_agent_report(agent_name, text))
    return reports


def _text_to_agent_report(agent_name: str, text: str) -> AgentReport:
    summary = _first_meaningful_line(text)
    risks = _extract_lines_by_keywords(text, ["风险", "不确定", "压力", "回撤", "下行"])
    gaps = _extract_lines_by_keywords(text, ["缺口", "不足", "未返回", "无法", "未配置", "失败", "暂无"])
    confidence = 0.45 if gaps or "失败" in text else 0.72
    evidence = [
        EvidenceItem(
            type=agent_name,
            claim=truncate_at_natural_boundary(summary or text, 180, "..."),
            source=agent_name,
            confidence=confidence,
        )
    ]
    return AgentReport(
        agent=agent_name,
        summary=truncate_at_natural_boundary(summary or text, 260, "..."),
        evidence=evidence,
        risks=risks[:5],
        data_gaps=gaps[:5],
        confidence=confidence,
    )


def _first_meaningful_line(text: str) -> str:
    for raw in (text or "").splitlines():
        line = raw.strip().strip("#*-:： ")
        if line and not line.startswith("以上分析仅供参考"):
            return line
    return ""


def _extract_lines_by_keywords(text: str, keywords: list[str]) -> list[str]:
    lines = []
    seen = set()
    for raw in (text or "").splitlines():
        line = raw.strip().strip("*- ")
        if not line or len(line) < 4:
            continue
        if any(keyword in line for keyword in keywords) and line not in seen:
            seen.add(line)
            lines.append(truncate_at_natural_boundary(line, 160, "..."))
    return lines


def _build_advisor_input(agent_results: dict, code: str, name: str, reports: list[AgentReport]) -> str:
    parts = [f"请对股票 {name}({code}) 进行综合投资分析，以下是参考数据（可能已截断）：\n"]
    if reports:
        parts.append("## Supervisor 结构化上下文")
        for report in reports:
            parts.append(report.model_dump_json())
        parts.append("")
    if "data" in agent_results:
        parts.append(f"## 数据分析结果\n{agent_results['data'][:COORD_MERGE_SECTION_MAX_CHARS]}\n")
    if "sentiment" in agent_results:
        parts.append(f"## 舆情分析结果\n{agent_results['sentiment'][:COORD_MERGE_SECTION_MAX_CHARS]}\n")
    parts.append("请根据以上数据给出投资参考：核心观点、关键证据、风险提示、信息缺口和可观察条件；表述简练。")
    return "\n".join(parts)


def _stream_aggregated_response(message: str, agent_results: dict, agents_to_call: list[str], code: str, name: str) -> Iterator[dict]:
    if len(agents_to_call) == 1 and len(agent_results) == 1:
        result_text = next(iter(agent_results.values()))
        yield {"type": "delta", "content": result_text}
        return

    reports = _build_agent_reports(agent_results)
    prompt = (
        f"用户问题: {message}\n\n"
        f"以下是 Supervisor 对 {name}({code}) 的结构化证据和各分析智能体输出，"
        f"请整合为约 {COORD_MERGE_OUTPUT_CHARS_HINT} 字以内的结构化回答。"
        "必须包含：结论、关键依据、风险点、信息缺口、观察条件。\n"
    )
    if reports:
        prompt += "\n## Supervisor 结构化上下文\n"
        for report in reports:
            prompt += report.model_dump_json() + "\n"
    for agent_type, text in agent_results.items():
        prompt += f"\n## {agent_type}\n{truncate_at_natural_boundary(text or '', COORD_MERGE_SECTION_MAX_CHARS, '...')}\n"
    try:
        settings = resolve_llm_settings(temperature=0.2, max_tokens=1400)
        yield llm_start_event("coordinator.merge", settings)
        started_at = start_timer()
        messages = [
            {"role": "system", "content": "你是金融分析总结助手。输出务必简练，避免复述原文大段。"},
            {"role": "user", "content": prompt},
        ]
        model = create_chat_model(streaming=True, settings=settings)
        last_chunk = None
        emitted_delta = False
        for chunk in model.stream(messages):
            last_chunk = chunk
            content = final_text_from_result(chunk)
            if content:
                emitted_delta = True
                yield {"type": "delta", "content": content}

        if not emitted_delta:
            fallback_model = create_chat_model(streaming=False, settings=settings)
            fallback_result = fallback_model.invoke(messages)
            content = final_text_from_result(fallback_result).strip()
            if content:
                last_chunk = fallback_result
                emitted_delta = True
                yield {"type": "delta", "content": content}

        if not emitted_delta:
            content = _fallback_agent_results_text(agent_results, agents_to_call)
            if content:
                yield {"type": "delta", "content": content}

        yield llm_done_event("coordinator.merge", settings, started_at, last_chunk)
    except Exception as exc:
        yield llm_error_event("coordinator.merge", locals().get("settings"), exc, locals().get("started_at"))
        for agent_type, text in agent_results.items():
            yield {"type": "delta", "content": f"\n## {agent_type}\n{text}\n"}


def _handle_general(
    message: str,
    history: list,
    stock_info: dict,
    selected_tools: list[str] | None = None,
) -> Iterator[dict]:
    code = stock_info.get("code", "")
    name = stock_info.get("name", "")
    if code or name:
        stock_label = f"{name}({code})" if name else code
        yield {"type": "emotional", "content": f"我看到您提到了 {stock_label}。\n\n"}
    try:
        selected_tools = _sanitize_selected_tools(selected_tools or [])
        tools = GENERAL_CHAT_TOOLS + optional_tools_by_name(selected_tools)
        settings = resolve_llm_settings(temperature=0.3, max_tokens=100000)
        yield llm_start_event("chat.general", settings)
        started_at = start_timer()
        model = create_chat_model(streaming=True, settings=settings, extra_body=GENERAL_CHAT_EXTRA_BODY)
        agent = create_agent(
            model=model,
            tools=tools,
            system_prompt=GENERAL_CHAT_PROMPT,
            middleware=[handle_tool_errors],
        )
        messages = []
        messages.extend(compact_history(history, profile="standard"))
        selected_context = optional_tool_context(selected_tools)
        if selected_context:
            messages.append(
                {
                    "role": "system",
                    "content": selected_context
                    + "\n用户已显式启用以上工具；当问题需要对应能力且输入满足要求时，应优先调用。",
                }
            )
        research_context = ""
        if _needs_general_research(message):
            yield {"type": "status", "content": "正在调用金融工具获取最新上下文...\n"}
            research_context = _build_general_research_context(message)
        if research_context:
            messages.append({"role": "system", "content": research_context})
        messages.append({"role": "user", "content": message})
        last_chunk = None
        emitted_delta = False
        answer_parts: list[str] = []

        for event in stream_to_events(_stream_agent_chunks(agent, messages)):
            if event.get("type") == "delta" and (event.get("content") or event.get("text")):
                emitted_delta = True
                answer_parts.append(event.get("content") or event.get("text") or "")
            yield event
            last_chunk = event

        if not emitted_delta:
            fallback_model = create_chat_model(streaming=False, settings=settings, extra_body=GENERAL_CHAT_EXTRA_BODY)
            fallback_agent = create_agent(
                model=fallback_model,
                tools=tools,
                system_prompt=GENERAL_CHAT_PROMPT,
                middleware=[handle_tool_errors],
            )
            fallback_result = fallback_agent.invoke({"messages": messages})
            content = final_text_from_result(fallback_result).strip()
            if content:
                last_chunk = fallback_result
                emitted_delta = True
                answer_parts.append(content)
                yield {"type": "delta", "content": content}

        if not emitted_delta:
            yield {
                "type": "delta",
                "content": "模型本次没有返回有效内容，请稍后重试，或换一种更具体的问法。",
            }
        if not has_disclaimer("".join(answer_parts)):
            yield {"type": "delta", "content": disclaimer_delta()}

        yield llm_done_event("chat.general", settings, started_at, last_chunk)
    except Exception as exc:
        yield llm_error_event("chat.general", locals().get("settings"), exc, locals().get("started_at"))
        yield {"type": "delta", "content": "您可以问我：分析某只股票、查看市场舆情、获取投资参考等。请提供具体的股票代码。"}


def _stream_agent_chunks(agent, messages: list[dict]):
    try:
        return agent.stream(
            {"messages": messages},
            stream_mode=["messages", "updates"],
            version="v2",
        )
    except TypeError:
        return agent.stream(
            {"messages": messages},
            stream_mode=["messages", "updates"],
        )


def _sanitize_selected_tools(selected_tools: list[str]) -> list[str]:
    allowed = {"buffett"}
    sanitized = []
    seen = set()
    for name in selected_tools or []:
        normalized = (name or "").strip()
        if normalized in allowed and normalized not in seen:
            sanitized.append(normalized)
            seen.add(normalized)
    return sanitized


def current_time_query() -> str:
    return query_registered_tool("current_time")


def tavily_search_query(query: str) -> str:
    return query_registered_tool("tavily_search", query)


def mx_search_query(query: str) -> str:
    return query_registered_tool("mx_search", query)


def mx_data_query(query: str) -> str:
    return query_registered_tool("mx_data", query)


def structured_market_data_query(query: str) -> str:
    return query_registered_tool("structured_market_data", query)


def _build_general_research_context(message: str) -> str:
    if not _needs_general_research(message):
        return ""

    time_context = current_time_query()
    query = _general_research_query(message)
    tool_results = _run_general_research_queries(query, include_data=_needs_general_data_query(message), message=message)
    parts = [
        "## 工具预检上下文",
        "以下内容来自外部工具的并行预检结果，仅供模型内部生成回答使用；不足之处请明确说明。",
        general_chat_tool_context(),
        time_context,
        _build_general_research_summary(tool_results, include_data=_needs_general_data_query(message)),
    ]
    parts.append("\n### Tavily 联网搜索")
    parts.append(tool_results.get("tavily_search", "Tavily 联网搜索未返回结果"))
    parts.append("\n### 东方财富资讯搜索")
    parts.append(tool_results.get("mx_search", "东方财富资讯搜索未返回结果"))

    if _needs_general_data_query(message):
        parts.append("\n### 结构化行情数据")
        parts.append(tool_results.get("structured_market_data", "结构化行情数据未返回结果"))

    return truncate_at_natural_boundary("\n".join(parts), GENERAL_RESEARCH_MAX_CHARS, "\n\n…（工具上下文已截断）")


def _build_general_research_summary(tool_results: dict[str, str], include_data: bool) -> str:
    labels = {
        "tavily_search": "宏观/行业/联网信息",
        "mx_search": "A股资讯/公告/研报",
        "structured_market_data": "结构化行情/估值/财务数据",
    }
    expected = ["tavily_search", "mx_search"]
    if include_data:
        expected.append("structured_market_data")

    evidence = []
    gaps = []
    for name in expected:
        text = (tool_results.get(name) or "").strip()
        label = labels.get(name, name)
        if not text or _looks_like_tool_gap(text):
            gaps.append(f"- {label}: {truncate_at_natural_boundary(text or '未返回结果', 120, '...')}")
            continue
        evidence.append(f"- {label}: {truncate_at_natural_boundary(_first_meaningful_line(text) or text, 180, '...')}")

    if not evidence:
        evidence.append("- 暂无稳定可用的外部证据。")
    if not gaps:
        gaps.append("- 暂未识别到明确工具缺口；仍需注意数据时效性。")

    return "\n".join(
        [
            "\n## 工具结构化摘要",
            "### 可用证据",
            *evidence,
            "### 信息缺口",
            *gaps,
        ]
    )


def _looks_like_tool_gap(text: str) -> bool:
    return any(keyword in (text or "") for keyword in ["错误", "异常", "未配置", "未返回", "查询失败", "未找到"])


def _run_general_research_queries(query: str, include_data: bool, message: str = "") -> dict[str, str]:
    jobs = {
        "tavily_search": tavily_search_query,
        "mx_search": mx_search_query,
    }
    if include_data:
        structured_query = _structured_market_prefetch_query(message)
        jobs["structured_market_data"] = lambda _query: structured_market_data_query(structured_query)

    results: dict[str, str] = {}
    max_workers = max(1, min(len(jobs), 3))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(func, query): name for name, func in jobs.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                results[name] = future.result()
            except Exception as exc:
                results[name] = f"{name} 查询失败: {exc}"
    return results


def _structured_market_prefetch_query(message: str) -> str:
    try:
        from agents.langchain_runtime.general_chat.planner import strong_signal_decision

        decision = strong_signal_decision(message, selected_tools=[])
        target_type = decision.target_type if decision.target_type != "general_chat" else "market"
        target_parts = [*decision.targets, *decision.stock_mentions, *decision.stock_codes]
        target = next((item for item in target_parts if item), "")
        if not target and target_type == "market":
            target = "A股市场"
        if not target:
            code_match = re.search(r"(?:^|[^\d])([603]\d{5})(?:$|[^\d])", message or "")
            target = code_match.group(1) if code_match else "A股市场"
            target_type = "single_stock" if code_match else "market"
        return f"target_type={target_type}; target={target}; question={message}"
    except Exception:
        code_match = re.search(r"(?:^|[^\d])([603]\d{5})(?:$|[^\d])", message or "")
        if code_match:
            return f"target_type=single_stock; target={code_match.group(1)}; question={message}"
        return f"target_type=market; target=A股市场; question={message}"


def _needs_general_research(message: str) -> bool:
    text = (message or "").strip()
    if not text:
        return False
    keywords = [
        "今天",
        "最近",
        "最新",
        "当前",
        "现在",
        "今年",
        "政策",
        "新闻",
        "资讯",
        "研报",
        "公告",
        "行业",
        "景气",
        "趋势",
        "行情",
        "估值",
        "财报",
        "业绩",
        "适合",
        "买吗",
        "买入",
        "配置",
        "关注",
        "半导体",
        "光模块",
        "通信",
        "AI",
        "算力",
    ]
    return any(keyword in text for keyword in keywords)


def _needs_general_data_query(message: str) -> bool:
    text = (message or "").strip()
    data_keywords = ["行情", "价格", "涨跌", "估值", "PE", "PB", "财务", "财报", "营收", "利润", "ROE"]
    return bool(re.search(r"(?:^|[^\d])([603]\d{5})(?:$|[^\d])", text)) or any(
        keyword in text for keyword in data_keywords
    )


def _general_research_query(message: str) -> str:
    text = (message or "").strip()
    if len(text) <= 80:
        return f"{text} 最新 金融 市场 行业"
    return text[:120]


def _fallback_agent_results_text(agent_results: dict, agents_to_call: list[str]) -> str:
    parts = ["以下为各分析引擎结果："]
    for agent_type in agents_to_call:
        text = (agent_results.get(agent_type) or "").strip()
        if not text:
            continue
        label = _agents_label([agent_type])
        capped = truncate_at_natural_boundary(text, COORD_MERGE_SECTION_MAX_CHARS, "\n\n…（内容已截断）")
        parts.append(f"## {label}\n{capped}")
    return "\n\n".join(parts).strip() if len(parts) > 1 else ""


def _extract_stock_info(message: str, history: list) -> dict:
    """从当前消息抽标的，缺失时回填历史最近一次提到的代码。

    与快通道共用 entities 的代码识别与历史回填，避免两条通道对
    "它财务怎么样"这类追问给出不同行为。
    """
    from agents.langchain_runtime.general_chat.entities import (
        detect_known_stock_mentions,
        find_stock_code,
        find_stock_code_in_history,
        split_stock_prefix,
    )

    # 前缀是页面上下文而非用户输入：先剥离，用户本句提到的新标的优先
    body, page_entity = split_stock_prefix(message)
    code = find_stock_code(body)
    name = ""
    known = detect_known_stock_mentions(body)
    if known:
        name = known[0]
        if not code:
            candidate = _lookup_candidate(name)
            code = candidate.code if candidate else ""
    elif not code:
        match = re.search(r"分析一下([\u4e00-\u9fa5A-Za-z0-9]{2,10})", body)
        if match:
            candidate = _lookup_candidate(match.group(1))
            if candidate:
                code, name = candidate.code, candidate.name

    # 本句没有新标的时才回填：页面标的优先，其次历史最近一条
    if not code and not name and page_entity is not None:
        code, name = page_entity.code, page_entity.name
    if not code and not name:
        code = find_stock_code_in_history(history)
    if code and not name:
        candidate = _lookup_candidate_by_code(code)
        name = candidate.name if candidate else ""
    return {"code": code, "name": name}


def _lookup_candidate(mention: str):
    """名称/简称 → 候选标的；解析器不可用或置信度不足返回 None。"""
    try:
        from agents.langchain_runtime.general_chat.stock_resolver import lookup_stock_candidates
    except Exception:
        return None
    candidates = lookup_stock_candidates(mention)
    if candidates and candidates[0].confidence >= 0.8:
        return candidates[0]
    return None


def _lookup_candidate_by_code(code: str):
    try:
        from agents.langchain_runtime.general_chat.stock_resolver import candidate_for_code
    except Exception:
        return None
    return candidate_for_code(code)


def _agents_label(agents: list[str]) -> str:
    labels = {"data": "数据分析", "sentiment": "舆情分析", "advisor": "投资顾问"}
    return " + ".join(labels.get(a, a) for a in agents) if agents else "无需调用Agent"


def _run_base_agents_parallel(agent_names: list[str], code: str, name: str):
    max_workers = max(1, min(len(agent_names), 2))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {}
        for agent_name in agent_names:
            futures[pool.submit(_run_cached_base_agent, agent_name, code, name)] = agent_name
        for future in as_completed(futures):
            agent_name = futures[future]
            try:
                yield agent_name, future.result()
            except Exception as exc:
                yield agent_name, f"[{_agents_label([agent_name])}失败: {exc}]"


def _run_cached_base_agent(agent_name: str, code: str, name: str) -> str:
    cache_key = (agent_name, code, name)
    now = time.time()
    cached = _AGENT_RESULT_CACHE.get(cache_key)
    if cached and now - cached[0] <= AGENT_RESULT_CACHE_TTL_SECONDS:
        return cached[1]

    if agent_name == "data":
        result = run_data_analysis(code, name, max_answer_chars=COORD_DATA_MAX_CHARS)
    elif agent_name == "sentiment":
        result = run_sentiment(code, name, max_answer_chars=COORD_SENTIMENT_MAX_CHARS)
    else:
        raise ValueError(f"未知基础 Agent: {agent_name}")

    _AGENT_RESULT_CACHE[cache_key] = (now, result)
    return result
