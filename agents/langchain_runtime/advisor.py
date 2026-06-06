"""LangChain investment advisor agent."""

from __future__ import annotations

from typing import Optional

from agents.text_truncation import truncate_at_natural_boundary

from .agent_runner import run_agent_text


ADVISOR_PROMPT = """你是一位谨慎、客观的A股投资分析顾问。

你必须：
1. 基于用户提供的数据和舆情摘要给出分析，不编造数据。
2. 输出核心观点、关键依据、风险提示和可观察条件。
3. 不给出确定性收益承诺。
4. 文末必须标注“以上分析仅供参考，不构成投资建议”。
"""


def run_advisor(task: str, max_answer_chars: Optional[int] = None) -> str:
    if max_answer_chars:
        task = task + f"\n\n硬性要求：最终答案不超过约 {max_answer_chars} 个汉字，简洁分条。"
    try:
        text = run_agent_text(
            system_prompt=ADVISOR_PROMPT,
            task=task,
            tools=[],
            temperature=0.3,
            max_tokens=3072,
            operation="advisor.invoke",
        )
        if max_answer_chars and len(text) > max_answer_chars:
            return truncate_at_natural_boundary(text, max_answer_chars, "\n\n…（已达字数上限）")
        return text
    except Exception as exc:
        return f"[投资分析失败: {exc}]"
