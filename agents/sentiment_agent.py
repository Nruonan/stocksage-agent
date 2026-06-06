"""Compatibility wrapper for the LangChain sentiment agent."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.sentiment import (
    analyze_sentiment_stream as _analyze_sentiment_stream,
    run_sentiment,
)


def create_sentiment_agent(*args, **kwargs):
    """LangChain runtime creates agents per run; kept for old imports."""
    return None


def analyze_sentiment_stream(agent=None, stock_code: str = "", stock_name: str = "") -> Iterator[dict]:
    yield from _analyze_sentiment_stream(stock_code=stock_code, stock_name=stock_name)
