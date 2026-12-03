"""
智能股票分析助手 — 智能体系统

LangChain 版统一入口。后端 API 和前端 NDJSON 事件协议保持不变，
内部优先使用 DashScope（Qwen），也支持 OpenAI-compatible 配置兜底。
"""

from __future__ import annotations

import threading
from typing import Optional


_agent_lock = threading.Lock()
_agent_system_instance: Optional["AgentSystem"] = None


class AgentSystem:
    """统一管理 LangChain 股票分析智能体。"""

    def evaluate_buffett_stream(self, stock_code: str, stock_name: str = ""):
        from agents.langchain_runtime.buffett import evaluate_buffett_stream

        yield from evaluate_buffett_stream(stock_code=stock_code, stock_name=stock_name)

    def run_sentiment(
        self,
        stock_code: str,
        stock_name: str = "",
        *,
        max_answer_chars: Optional[int] = None,
    ) -> str:
        from agents.langchain_runtime.sentiment import run_sentiment

        return run_sentiment(stock_code, stock_name, max_answer_chars=max_answer_chars)

    def analyze_sentiment_stream(self, stock_code: str, stock_name: str = ""):
        from agents.langchain_runtime.sentiment import analyze_sentiment_stream

        yield from analyze_sentiment_stream(stock_code=stock_code, stock_name=stock_name)

    def run_data_analysis(
        self,
        stock_code: str,
        stock_name: str = "",
        *,
        max_answer_chars: Optional[int] = None,
    ) -> str:
        from agents.langchain_runtime.data_analysis import run_data_analysis

        return run_data_analysis(stock_code, stock_name, max_answer_chars=max_answer_chars)

    def analyze_data_stream(self, stock_code: str, stock_name: str = ""):
        from agents.langchain_runtime.data_analysis import analyze_data_stream

        yield from analyze_data_stream(stock_code=stock_code, stock_name=stock_name)

    def run_advisor(
        self,
        task: str,
        *,
        max_answer_chars: Optional[int] = None,
    ) -> str:
        from agents.langchain_runtime.advisor import run_advisor

        return run_advisor(task, max_answer_chars=max_answer_chars)

    def chat_stream(self, user_message: str, history: list = None):
        from agents.langchain_runtime.coordinator import coordinator_chat_stream

        yield from coordinator_chat_stream(
            user_message=user_message,
            history=history or [],
            agent_system=self,
        )

    def general_chat_stream(
        self,
        user_message: str,
        history: list = None,
        selected_tools: list[str] | None = None,
        session_entity=None,
    ):
        from agents.langchain_runtime.coordinator import coordinator_general_chat_stream

        yield from coordinator_general_chat_stream(
            user_message=user_message,
            history=history or [],
            selected_tools=selected_tools or [],
            session_entity=session_entity,
        )

    def deep_research_stream(self, *, code: str, question: str, user_id: str = "default", horizon: str = "mid", style: str = "稳健", deadline_seconds: int = 180):
        from agents.langchain_runtime.deep_research.orchestrator import deep_research_stream

        yield from deep_research_stream(
            code=code,
            question=question,
            user_id=user_id,
            horizon=horizon,
            style=style,
            deadline_seconds=deadline_seconds,
        )
    def is_ready(self) -> bool:
        try:
            from agents.langchain_runtime.llm_factory import resolve_llm_settings

            resolve_llm_settings()
            return True
        except Exception:
            return False


def get_agent_system() -> AgentSystem:
    """获取 AgentSystem 全局单例。"""
    global _agent_system_instance
    if _agent_system_instance is None:
        with _agent_lock:
            if _agent_system_instance is None:
                _agent_system_instance = AgentSystem()
    return _agent_system_instance
