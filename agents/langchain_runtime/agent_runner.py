"""Shared LangChain agent execution helpers."""

from __future__ import annotations

from typing import Iterator

from langchain.agents import create_agent

from .event_adapter import final_text_from_result, stream_to_events
from .llm_factory import create_chat_model
from .middleware import handle_tool_errors


def run_agent_text(
    *,
    system_prompt: str,
    task: str,
    tools: list | None = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
) -> str:
    model = create_chat_model(
        temperature=temperature,
        max_tokens=max_tokens,
        streaming=False,
    )
    agent = create_agent(
        model=model,
        tools=tools or [],
        system_prompt=system_prompt,
        middleware=[handle_tool_errors],
    )
    result = agent.invoke({"messages": [{"role": "user", "content": task}]})
    return final_text_from_result(result).strip()


def stream_agent_events(
    *,
    system_prompt: str,
    task: str,
    tools: list | None = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
) -> Iterator[dict]:
    model = create_chat_model(
        temperature=temperature,
        max_tokens=max_tokens,
        streaming=True,
    )
    agent = create_agent(
        model=model,
        tools=tools or [],
        system_prompt=system_prompt,
        middleware=[handle_tool_errors],
    )
    try:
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
    yield from stream_to_events(chunks)

