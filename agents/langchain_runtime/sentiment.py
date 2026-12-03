"""LangChain sentiment analysis agent."""

from __future__ import annotations

from typing import Iterator, Optional

from agents.text_truncation import truncate_at_natural_boundary

from .agent_runner import run_agent_text, stream_agent_events
from .tools.mx_search import mx_search_tool


SENTIMENT_PROMPT = """你是一位专业的金融舆情分析师，精通A股市场、公告、研报和新闻分析。

职责：
1. 搜索目标股票/行业的最新金融资讯。
2. 识别正面、负面、中性事件和潜在影响。
3. 区分短期情绪和长期趋势。
4. 输出舆情总览、核心事件、情感趋势、风险提示、综合研判。
5. 文末必须标注“以上分析仅供参考，不构成投资建议”。
"""


def build_sentiment_task(stock_code: str, stock_name: str = "", cap_hint: Optional[int] = None) -> str:
    stock_label = f"{stock_name}({stock_code})" if stock_name else stock_code
    task = f"请搜索并分析股票 {stock_label} 的最新金融资讯、研究报告和公告，判断市场舆情趋势。"
    quality_context = _quality_context(stock_code)
    if quality_context:
        task += f"\n\n{quality_context}"
    if cap_hint:
        task += f"\n\n硬性要求：最终答案不超过约 {cap_hint} 个汉字，简洁分条。"
    return task


def run_sentiment(stock_code: str, stock_name: str = "", max_answer_chars: Optional[int] = None) -> str:
    try:
        text = run_agent_text(
            system_prompt=SENTIMENT_PROMPT,
            task=build_sentiment_task(stock_code, stock_name, max_answer_chars),
            tools=[mx_search_tool],
            temperature=0.3,
            max_tokens=12800,
            operation="sentiment.invoke",
        )
        return _cap(text, max_answer_chars)
    except Exception as exc:
        return f"[舆情分析失败: {exc}]"


def analyze_sentiment_stream(stock_code: str, stock_name: str = "") -> Iterator[dict]:
    stock_label = f"{stock_name}({stock_code})" if stock_name else stock_code
    yield {"type": "meta", "stock_code": stock_code, "stock_name": stock_name}
    yield {"type": "status", "content": f"正在搜索 {stock_label} 的相关资讯..."}
    try:
        failed = False
        for event in stream_agent_events(
            system_prompt=SENTIMENT_PROMPT,
            task=build_sentiment_task(stock_code, stock_name),
            tools=[mx_search_tool],
            temperature=0.3,
            max_tokens=12800,
            operation="sentiment.stream",
        ):
            failed = failed or event.get("type") == "error"
            yield event
        if not failed:
            yield {"type": "done"}
    except Exception as exc:
        yield {"type": "error", "code": "agent_error", "content": f"舆情分析出错: {exc}", "message": f"舆情分析出错: {exc}"}


def _cap(text: str, max_chars: Optional[int]) -> str:
    if not max_chars or max_chars <= 0 or len(text or "") <= max_chars:
        return text or ""
    return truncate_at_natural_boundary(text, max_chars, "\n\n…（已达字数上限）")


def _quality_context(stock_code: str) -> str:
    try:
        from app.services.quality_record_service import build_quality_prompt_context

        return build_quality_prompt_context(stock_code)
    except Exception:
        return ""
