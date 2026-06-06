"""Shared LangChain agent execution helpers."""

from __future__ import annotations

from typing import Iterator

from langchain.agents import create_agent

from .event_adapter import final_text_from_result, stream_to_events
from .llm_factory import create_chat_model, resolve_llm_settings
from .middleware import handle_tool_errors
from .observability import llm_done_event, llm_error_event, llm_start_event, start_timer


def run_agent_text(
    *,
    system_prompt: str,
    task: str,
    tools: list | None = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    operation: str = "agent.invoke",
) -> str:
    settings = resolve_llm_settings(temperature=temperature, max_tokens=max_tokens)
    started_at = start_timer()
    model = create_chat_model(streaming=False, settings=settings)
    agent = create_agent(
        model=model,
        tools=tools or [],
        system_prompt=system_prompt,
        middleware=[handle_tool_errors],
    )
    try:
        result = agent.invoke({"messages": [{"role": "user", "content": task}]})
        print(llm_done_event(operation, settings, started_at, result))
        return final_text_from_result(result).strip()
    except Exception as exc:
        event = llm_error_event(operation, settings, exc, started_at)
        print(event)
        raise RuntimeError(event["content"]) from exc


def stream_agent_events(
    *,
    system_prompt: str,
    task: str,
    tools: list | None = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    operation: str = "agent.stream",
) -> Iterator[dict]:
    settings = None
    started_at = None
    try:
        settings = resolve_llm_settings(temperature=temperature, max_tokens=max_tokens)
        yield llm_start_event(operation, settings)
        started_at = start_timer()
        model = create_chat_model(streaming=True, settings=settings)
        agent = create_agent(
            model=model,
            tools=tools or [],
            system_prompt=system_prompt,
            middleware=[handle_tool_errors],
        )
        chunks = agent.stream(
            {"messages": [{"role": "user", "content": task}]},
            stream_mode=["messages", "updates"],
            version="v2",
        )
    except TypeError:
        chunks = agent.stream(
            {"messages": [{"role": "user", "content": task}]},
            stream_mode=["messages", "updates"],
        )
    except Exception as exc:
        yield llm_error_event(operation, settings, exc, started_at)
        return

    try:
        yield from stream_to_events(chunks)
        yield llm_done_event(operation, settings, started_at)
    except Exception as exc:
        yield llm_error_event(operation, settings, exc, started_at)
