"""
会话洞察 API。
"""

from fastapi import APIRouter, Depends

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import session_insight_service
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/insights", tags=["会话洞察"])


@router.get("/me")
async def get_my_insights(current_user: User = Depends(get_current_user)):
    result = await session_insight_service.get_user_insights(current_user_id(current_user))
    return success_response(data=result)


@router.post("/rebuild")
async def rebuild_my_insights(current_user: User = Depends(get_current_user)):
    result = await session_insight_service.rebuild_user_insights(current_user_id(current_user))
    if not result.get("success"):
        return error_response(code=500, message=result.get("error", "重建洞察失败"))
    return success_response(data=result)


@router.delete("/me")
async def clear_my_insights(current_user: User = Depends(get_current_user)):
    result = await session_insight_service.clear_user_insights(current_user_id(current_user))
    return success_response(data=result)
