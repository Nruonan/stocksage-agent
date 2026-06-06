"""Compatibility wrapper for the LangChain data analysis agent."""

from __future__ import annotations

from typing import Iterator

from agents.langchain_runtime.data_analysis import (
    analyze_data_stream as _analyze_data_stream,
    run_data_analysis,
)


def create_data_analysis_agent(*args, **kwargs):
    """LangChain runtime creates agents per run; kept for old imports."""
    return None


def analyze_data_stream(agent=None, stock_code: str = "", stock_name: str = "") -> Iterator[dict]:
    yield from _analyze_data_stream(stock_code=stock_code, stock_name=stock_name)
