"""
数据质量 API。
"""

import asyncio

from fastapi import APIRouter, Query

from app.services import quality_service
from app.services.quality_record_service import (
    get_quality_summary_async,
    get_stock_quality_trend_async,
    list_quality_alerts_async,
    list_quality_issues_async,
)
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/quality", tags=["数据质量"])


@router.get("/stock/{code}")
async def get_stock_quality(code: str):
    """获取某股票文件缓存的数据质量快照。"""
    clean = (code or "").strip().upper()
    if len(clean) < 4:
        return error_response(code=400, message="请输入有效的股票代码")
    snapshot = await asyncio.to_thread(quality_service.get_stock_quality_snapshot, clean)
    return success_response(data=snapshot)


@router.get("/issues")
async def get_quality_issues(
    stock_code: str | None = Query(default=None, description="股票代码"),
    data_type: str | None = Query(default=None, description="数据类型"),
    source: str | None = Query(default=None, description="数据源"),
    status: str | None = Query(default=None, description="usable/degraded/unusable"),
    level: str | None = Query(default=None, description="high/medium/low"),
    days: int = Query(default=7, ge=1, le=30, description="查询最近 N 天（最多 30 天）"),
    limit: int = Query(default=50, ge=1, le=200, description="最大返回条数"),
):
    """获取近期数据质量问题列表。"""
    result = await list_quality_issues_async(
        stock_code=stock_code,
        data_type=data_type,
        source=source,
        status=status,
        level=level,
        days=days,
        limit=limit,
    )
    if not result.get("success"):
        return error_response(code=500, message=result.get("error") or "查询质量问题失败")
    return success_response(
        data={
            "items": result.get("items", []),
            "total": result.get("total", 0),
            "days": result.get("days", days),
        }
    )


@router.get("/trends/{code}")
async def get_quality_trends(
    code: str,
    days: int = Query(default=30, ge=1, le=365, description="查询最近 N 天"),
):
    """获取某股票按日期和数据类型聚合的数据质量趋势。"""
    clean = (code or "").strip().upper()
    if len(clean) < 4:
        return error_response(code=400, message="请输入有效的股票代码")
    result = await get_stock_quality_trend_async(clean, days=days)
    if not result.get("success"):
        return error_response(code=500, message=result.get("error") or "查询质量趋势失败")
    return success_response(data=result)


@router.get("/summary")
async def get_quality_summary_api(
    days: int = Query(default=1, ge=1, le=365, description="查询最近 N 天"),
):
    """获取全局数据质量摘要。"""
    result = await get_quality_summary_async(days=days)
    if not result.get("success"):
        return error_response(code=500, message=result.get("error") or "查询质量摘要失败")
    return success_response(data=result)


@router.get("/alerts")
async def get_quality_alerts(
    stock_codes: str | None = Query(default=None, description="逗号分隔股票代码"),
    days: int = Query(default=7, ge=1, le=365, description="查询最近 N 天"),
    limit: int = Query(default=100, ge=1, le=500, description="最大返回条数"),
):
    """获取派生式数据质量告警。"""
    codes = [item.strip().upper() for item in (stock_codes or "").split(",") if item.strip()]
    result = await list_quality_alerts_async(stock_codes=codes or None, days=days, limit=limit)
    if not result.get("success"):
        return error_response(code=500, message=result.get("error") or "查询质量告警失败")
    return success_response(
        data={
            "items": result.get("items", []),
            "total": result.get("total", 0),
            "days": result.get("days", days),
        }
    )
