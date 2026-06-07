"""
统一搜索 API。
"""

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import search_service
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/search", tags=["全文检索"])


@router.get("")
async def search_all(
    q: str = Query(..., min_length=1, max_length=80, description="搜索关键词"),
    stock_code: str | None = Query(None, description="股票代码过滤"),
    type: str | None = Query(None, description="分析类型或缓存类型过滤"),
    date_from: str | None = Query(None, description="开始日期，YYYY-MM-DD 或 ISO 时间"),
    date_to: str | None = Query(None, description="结束日期，YYYY-MM-DD 或 ISO 时间"),
    source: str = Query("all", description="all/history/conversation/session/chat/artifact/cache"),
    limit: int = Query(50, ge=1, le=50, description="最大命中数"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
):
    result = await search_service.search_all(
        q,
        user_id=current_user_id(current_user),
        stock_code=(stock_code or "").strip() or None,
        analysis_type=(type or "").strip() or None,
        source=source,
        limit=limit,
        page=page,
        page_size=page_size,
        date_from=date_from,
        date_to=date_to,
    )
    if not result.get("success"):
        return error_response(code=400, message=result.get("error", "搜索失败"))
    return success_response(data=result)


@router.get("/session/{session_id}")
async def get_conversation_session_detail(
    session_id: int,
    current_user: User = Depends(get_current_user),
):
    result = await search_service.get_conversation_session_detail(
        session_id,
        user_id=current_user_id(current_user),
    )
    if not result.get("success"):
        return error_response(code=404, message=result.get("error", "会话不存在"))
    return success_response(data=result)
