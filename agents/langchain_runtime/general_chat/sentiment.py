"""Evidence-based sentiment reasoning for the general chat pipeline."""

from __future__ import annotations

from agents.langchain_runtime.event_adapter import final_text_from_result
from agents.langchain_runtime.llm_factory import create_chat_model, resolve_llm_settings

from .prompts import SENTIMENT_EVIDENCE_PROMPT


def run_sentiment_on_evidence(query: str, max_answer_chars: int = 1600) -> str:
    """Analyze sentiment from already collected evidence without invoking search tools."""
    query = (query or "").strip()
    if not query:
        return "舆情分析信息不足：未提供可分析的 evidence。"
    try:
        settings = resolve_llm_settings(temperature=0.25, max_tokens=max_answer_chars)
        model = create_chat_model(streaming=False, settings=settings, extra_body={"enable_thinking": False})
        result = model.invoke(
            [
                {"role": "system", "content": SENTIMENT_EVIDENCE_PROMPT},
                {"role": "user", "content": query},
            ]
        )
        text = final_text_from_result(result).strip()
        return text or "舆情分析未返回有效内容。"
    except Exception as exc:
        return f"[舆情分析失败: {exc}]"
