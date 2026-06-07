"""
数据质量 API。
"""

from fastapi import APIRouter

from app.services import quality_service
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/quality", tags=["数据质量"])


@router.get("/stock/{code}")
async def get_stock_quality(code: str):
    """获取某股票文件缓存的数据质量快照。"""
    clean = (code or "").strip().upper()
    if len(clean) < 4:
        return error_response(code=400, message="请输入有效的股票代码")
    return success_response(data=quality_service.get_stock_quality_snapshot(clean))
