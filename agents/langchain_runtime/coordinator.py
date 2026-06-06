"""LangChain coordinator for chat routing and aggregation."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Iterator

from agents.text_truncation import truncate_at_natural_boundary

from .advisor import run_advisor
from .context import compact_history
from .data_analysis import run_data_analysis
from .event_adapter import final_text_from_result
from .llm_factory import create_chat_model, resolve_llm_settings
from .observability import llm_done_event, llm_error_event, llm_start_event, start_timer
from .schemas import RouteDecision
from .sentiment import run_sentiment


COORD_DATA_MAX_CHARS = 2200
COORD_SENTIMENT_MAX_CHARS = 2200
COORD_ADVISOR_MAX_CHARS = 1600
COORD_MERGE_SECTION_MAX_CHARS = 2600
COORD_MERGE_OUTPUT_CHARS_HINT = 1000
AGENT_RESULT_CACHE_TTL_SECONDS = 600
_AGENT_RESULT_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}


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
        yield {"type": "thinking", "content": "请提供具体的股票代码或名称，我可以为您做更精准的分析。"}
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
            _build_advisor_input(agent_results, code, name),
            max_answer_chars=COORD_ADVISOR_MAX_CHARS,
        )
        yield {"type": "status", "content": "投资分析完成\n"}

    yield {"type": "status", "content": "\n---\n"}
    yield from _stream_aggregated_response(user_message, agent_results, agents_to_call, code, name)
    if len(agent_results) > 1:
        yield {"type": "summary", "content": "以上为各分析引擎输出的整合结果，仅供参考，不构成投资建议。"}
    elif agent_results:
        yield {"type": "summary", "content": "分析已完成，仅供参考，不构成投资建议。"}
    yield {"type": "done"}


def _select_agents(message: str, history: list) -> list[str]:
    keyword_agents = _keyword_route(message)
    if keyword_agents:
        return keyword_agents

    try:
        model = create_chat_model(temperature=0, max_tokens=256, streaming=False)
        compact = compact_history(history, max_messages=6, max_chars=3000)
        messages = [{"role": "system", "content": ROUTER_PROMPT}]
        messages.extend(compact)
        messages.append({"role": "user", "content": message})
        result = model.invoke(messages)
        parsed = _parse_route_text(getattr(result, "content", "") or str(result))
        if parsed is not None:
            return parsed
    except Exception:
        pass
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


def _build_advisor_input(agent_results: dict, code: str, name: str) -> str:
    parts = [f"请对股票 {name}({code}) 进行综合投资分析，以下是参考数据（可能已截断）：\n"]
    if "data" in agent_results:
        parts.append(f"## 数据分析结果\n{agent_results['data'][:COORD_MERGE_SECTION_MAX_CHARS]}\n")
    if "sentiment" in agent_results:
        parts.append(f"## 舆情分析结果\n{agent_results['sentiment'][:COORD_MERGE_SECTION_MAX_CHARS]}\n")
    parts.append("请根据以上数据给出投资参考：核心观点、简要逻辑、风险提示；表述简练。")
    return "\n".join(parts)


def _stream_aggregated_response(message: str, agent_results: dict, agents_to_call: list[str], code: str, name: str) -> Iterator[dict]:
    if len(agents_to_call) == 1 and len(agent_results) == 1:
        result_text = next(iter(agent_results.values()))
        yield {"type": "delta", "content": result_text}
        return

    prompt = f"用户问题: {message}\n\n以下是各分析智能体针对 {name}({code}) 的输出，请整合为约 {COORD_MERGE_OUTPUT_CHARS_HINT} 字以内的结构化回答。\n"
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


def _handle_general(message: str, history: list, stock_info: dict) -> Iterator[dict]:
    code = stock_info.get("code", "")
    name = stock_info.get("name", "")
    if code or name:
        stock_label = f"{name}({code})" if name else code
        yield {"type": "emotional", "content": f"我看到您提到了 {stock_label}。\n\n"}
    try:
        settings = resolve_llm_settings(temperature=0.3, max_tokens=1024)
        yield llm_start_event("chat.general", settings)
        started_at = start_timer()
        model = create_chat_model(streaming=True, settings=settings)
        messages = [{"role": "system", "content": "你是一个友好的AI股票分析助手。请用简洁专业的语言回复用户。"}]
        messages.extend(compact_history(history, max_messages=6, max_chars=3000))
        messages.append({"role": "user", "content": message})
        last_chunk = None
        for chunk in model.stream(messages):
            last_chunk = chunk
            content = getattr(chunk, "content", "") or getattr(chunk, "text", "")
            if content:
                yield {"type": "delta", "content": content}
        yield llm_done_event("chat.general", settings, started_at, last_chunk)
    except Exception as exc:
        yield llm_error_event("chat.general", locals().get("settings"), exc, locals().get("started_at"))
        yield {"type": "delta", "content": "您可以问我：分析某只股票、查看市场舆情、获取投资参考等。请提供具体的股票代码。"}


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
    info = {"code": "", "name": ""}
    code_match = re.search(r"(?:^|[^\d])([603]\d{5})(?:$|[^\d])", message)
    if code_match:
        info["code"] = code_match.group(1)
    name_patterns = [r"分析一下(\S+)", r"(贵州茅台|比亚迪|宁德时代|招商银行|中国平安|五粮液)"]
    for pattern in name_patterns:
        name_match = re.search(pattern, message)
        if name_match:
            info["name"] = name_match.group(1)
            break
    return info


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
