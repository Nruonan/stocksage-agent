"""Compatibility wrapper for the LangChain Buffett-style agent."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.buffett import evaluate_buffett_stream as _evaluate_buffett_stream


def create_advisor_agent(*args, **kwargs):
    """LangChain runtime creates agents per run; kept for old imports."""
    return None


def evaluate_buffett_stream(llm=None, stock_code: str = "", stock_name: str = "") -> Iterator[dict]:
    yield from _evaluate_buffett_stream(stock_code=stock_code, stock_name=stock_name)
