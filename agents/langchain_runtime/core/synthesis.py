"""Synthesis helpers for Agent Core Runtime."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from agents.langchain_runtime.core.state import AgentState


def synthesize_with_adapter(
    state: AgentState,
    adapter,
    on_error: Callable[[Exception], None] | None = None,
) -> Iterator[str]:
    """Stream non-empty synthesis chunks from adapter with a bounded fallback."""
    emitted = False
    try:
        for chunk in adapter.synthesize(state):
            if not isinstance(chunk, str) or not chunk.strip():
                continue
            emitted = True
            yield chunk
    except Exception as exc:
        if on_error is not None:
            on_error(exc)
        if emitted:
            # 已经流出正文后再贴"未返回有效内容"会自相矛盾，只追加降级说明
            yield "\n\n> 回答在生成中断开，以上为已获取部分。"
            return
        yield fallback_answer(state)
        return

    if not emitted:
        yield fallback_answer(state)


def fallback_answer(state: AgentState) -> str:
    summaries = [item.summary for item in state.evidence.items[:5] if item.summary.strip()]
    if summaries:
        return "当前模型未返回有效内容。以下是已获取证据摘要：\n" + "\n".join(
            f"- {summary}" for summary in summaries
        )
    return "模型本次没有返回有效内容，请稍后重试，或换一种更具体的问法。"
