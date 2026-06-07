"""
分析历史记录 API — 管理各类分析报告历史
"""

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import history_service
from app.utils.response import success_response, error_response

router = APIRouter(prefix="/history", tags=["分析历史"])


@router.get("/list")
async def list_history(
    type: str = Query(None, description="类型: sentiment/data_analysis/buffett/chat"),
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """获取历史记录列表"""
    result = await history_service.get_history_list(
        analysis_type=type,
        user_id=current_user_id(current_user),
        limit=limit,
    )
    if not result["success"]:
        return error_response(code=500, message=result.get("error", "查询失败"))
    return success_response(data={"items": result["items"], "total": result["total"]})


@router.get("/chat/sessions")
async def list_chat_sessions(
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """按会话聚合获取 AI 对话历史。"""
    result = await history_service.get_chat_session_list(
        user_id=current_user_id(current_user),
        limit=limit,
    )
    if not result["success"]:
        return error_response(code=500, message=result.get("error", "查询失败"))
    return success_response(data={"items": result["items"], "total": result["total"]})


@router.get("/{record_id}")
async def get_history(record_id: int, current_user: User = Depends(get_current_user)):
    """获取历史记录详情"""
    result = await history_service.get_history_detail(record_id, user_id=current_user_id(current_user))
    if not result["success"]:
        return error_response(code=404, message=result.get("error", "记录不存在"))
    return success_response(data=result["record"])


@router.delete("/{record_id}")
async def delete_history(record_id: int, current_user: User = Depends(get_current_user)):
    """删除单条历史记录"""
    result = await history_service.delete_history(record_id, user_id=current_user_id(current_user))
    if not result["success"]:
        return error_response(code=404, message=result.get("error", "删除失败"))
    return success_response(message=result["message"])


@router.post("/clear")
async def clear_history(
    type: str = Query(None, description="仅清除指定类型"),
    current_user: User = Depends(get_current_user),
):
    """清空今日历史"""
    result = await history_service.clear_today_history(
        analysis_type=type,
        user_id=current_user_id(current_user),
    )
    if not result["success"]:
        return error_response(code=500, message=result.get("error", "清除失败"))
    return success_response(message=f"已清除 {result['count']} 条记录")
