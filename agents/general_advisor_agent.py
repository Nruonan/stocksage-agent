"""Compatibility wrapper for the LangChain general advisor agent."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.advisor import run_advisor


def create_general_advisor_agent(*args, **kwargs):
    """LangChain runtime creates agents per run; kept for old imports."""
    return None


def advise_stream(agent=None, task: str = "") -> Iterator[dict]:
    result = run_advisor(task)
    yield {"type": "delta", "content": result}
    yield {"type": "done"}
