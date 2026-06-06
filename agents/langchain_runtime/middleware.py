"""Small middleware utilities used by LangChain agents."""

from __future__ import annotations

from collections.abc import Callable

from langchain.agents.middleware import wrap_tool_call
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest


@wrap_tool_call
def handle_tool_errors(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], ToolMessage],
) -> ToolMessage:
    """Convert tool exceptions into model-readable tool messages."""
    try:
        return handler(request)
    except Exception as exc:
        return ToolMessage(
            content=f"工具调用失败，请检查参数后重试。（{exc}）",
            tool_call_id=request.tool_call["id"],
        )

