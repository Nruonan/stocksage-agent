"""Compatibility wrapper for the LangChain coordinator."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.coordinator import coordinator_chat_stream as _coordinator_chat_stream


def coordinator_chat_stream(llm=None, user_message: str = "", history: list | None = None, agent_system=None) -> Iterator[dict]:
    yield from _coordinator_chat_stream(
        user_message=user_message,
        history=history or [],
        agent_system=agent_system,
    )
