"""
AI对话助手 API — 协调者Agent流式对话接口
"""

import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import chat_service

router = APIRouter(prefix="/chat", tags=["AI对话助手"])


class ChatRequest(BaseModel):
    message: str = Field(..., description="用户消息", min_length=1)
    stock_code: str = Field("", description="关联股票代码（可选）")
    stock_name: str = Field("", description="关联股票名称（可选）")
    history: list = Field(default_factory=list, description="对话历史")
    selected_tools: list[str] = Field(default_factory=list, description="用户显式选择的工具")
    session_id: int | None = Field(None, description="会话ID（可选，不传则自动创建）")


def _make_chat_stream(
    message: str,
    stock_code: str,
    stock_name: str,
    history: list,
    selected_tools: list[str],
    user_id: str,
    session_id: int | None,
):
    """生成NDJSON流式响应"""
    try:
        for event in chat_service.iter_chat_stream_events(
            message,
            stock_code,
            stock_name,
            history,
            selected_tools=selected_tools,
            user_id=user_id,
            session_id=session_id,
        ):
            yield json.dumps(event, ensure_ascii=False) + "\n"
    except Exception as e:
        err = {"type": "error", "content": f"对话服务错误: {e}", "message": f"对话服务错误: {e}"}
        yield json.dumps(err, ensure_ascii=False) + "\n"


def _make_general_chat_stream(
    message: str,
    history: list,
    selected_tools: list[str],
    user_id: str,
    session_id: int | None,
    stock_code: str = "",
    stock_name: str = "",
):
    """生成通用金融聊天 NDJSON 流式响应（带着标的时按个股上下文回答）。"""
    try:
        for event in chat_service.iter_general_chat_stream_events(
            message=message,
            history=history,
            selected_tools=selected_tools,
            user_id=user_id,
            session_id=session_id,
            stock_code=stock_code,
            stock_name=stock_name,
        ):
            yield json.dumps(event, ensure_ascii=False) + "\n"
    except Exception as e:
        err = {"type": "error", "content": f"通用聊天服务错误: {e}", "message": f"通用聊天服务错误: {e}"}
        yield json.dumps(err, ensure_ascii=False) + "\n"


@router.post("/stream")
async def chat_stream(body: ChatRequest, current_user: User = Depends(get_current_user)):
    """AI对话助手流式接口

    用户通过对话形式提供需求，协调者Agent解析需求，
    自主调用子Agent并流式输出分析结果。
    """
    return StreamingResponse(
        _make_chat_stream(
            body.message,
            body.stock_code,
            body.stock_name,
            body.history,
            body.selected_tools,
            current_user_id(current_user),
            body.session_id,
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/general/stream")
async def general_chat_stream(body: ChatRequest, current_user: User = Depends(get_current_user)):
    """通用金融聊天流式接口。

    不执行股票 Agent 路由，不要求股票代码；用于侧边栏「通用聊天」页面。
    """
    return StreamingResponse(
        _make_general_chat_stream(
            body.message,
            body.history,
            body.selected_tools,
            current_user_id(current_user),
            body.session_id,
            body.stock_code,
            body.stock_name,
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
