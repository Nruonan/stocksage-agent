"""AI 数据分析流式 API — 实现方案约定路径"""

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.dependencies.auth import current_user_id, get_current_user
from app.api.agent_api import AnalysisRequest, iter_data_analysis_ndjson
from app.models.user import User

router = APIRouter(prefix="/data-analysis", tags=["AI数据分析"])


@router.post("/analyze/stream")
async def data_analysis_analyze_stream(body: AnalysisRequest, current_user: User = Depends(get_current_user)):
    """POST /api/v1/data-analysis/analyze/stream"""
    return StreamingResponse(
        iter_data_analysis_ndjson(
            body.stock_code,
            body.stock_name,
            user_id=current_user_id(current_user),
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
