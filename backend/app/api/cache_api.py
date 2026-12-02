"""
股票文件缓存 API — grep搜索、缓存管理、数据统计
"""

import asyncio

from fastapi import APIRouter, Depends, Query
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services.stock_file_cache import get_stock_file_cache
from app.services.quality_service import assess_cache_entry
from app.services.quality_record_service import record_quality_check_safe
from app.utils.response import success_response, error_response

router = APIRouter(prefix="/cache", tags=["文件缓存"])


@router.get("/search")
async def grep_search(
    keyword: str = Query(..., description="搜索关键词"),
    data_type: str = Query(None, description="限定数据类型: quote/financial/profile/holders/sentiment"),
):
    """grep 风格搜索缓存文件内容

    在所有已缓存的股票数据文件中搜索关键词，返回匹配结果。
    """
    if not keyword or not keyword.strip():
        return error_response(code=400, message="请输入搜索关键词")
    if len(keyword.strip()) > 80:
        return error_response(code=400, message="搜索关键词不能超过 80 个字符")
    fc = get_stock_file_cache()
    results = await asyncio.to_thread(fc.grep_search, keyword, data_type)
    return success_response(data={
        "keyword": keyword,
        "total_matches": len(results),
        "results": results,
    })


@router.get("/stock/{stock_code}")
async def get_stock_cache_info(stock_code: str):
    """查询某股票的缓存状态"""
    return await asyncio.to_thread(_get_stock_cache_info_sync, stock_code)


def _get_stock_cache_info_sync(stock_code: str):
    fc = get_stock_file_cache()
    data_types = fc.get_stock_data_types(stock_code)
    quality = []
    for data_type in data_types:
        entry = fc.get(stock_code, data_type, max_age_hours=24 * 365)
        item = assess_cache_entry(entry, stock_code=stock_code, data_type=data_type)
        record_quality_check_safe(item, stock_code=stock_code)
        quality.append(item)
    return success_response(data={
        "stock_code": stock_code,
        "cached_types": data_types,
        "has_quote": "quote" in data_types,
        "has_financial": "financial" in data_types,
        "has_profile": "profile" in data_types,
        "has_holders": "holders" in data_types,
        "has_sentiment": "sentiment" in data_types,
        "quality": quality,
    })


@router.get("/stats")
async def cache_stats():
    """获取缓存统计信息"""
    fc = get_stock_file_cache()
    data = await asyncio.to_thread(fc.get_stats)
    return success_response(data=data)


@router.delete("/clear")
async def clear_cache(
    stock_code: str = Query(None, description="指定股票代码，不传则清空全部"),
    current_user: User = Depends(get_current_user),
):
    """清除文件缓存"""
    fc = get_stock_file_cache()
    await asyncio.to_thread(fc.clear_stock_cache, stock_code)
    return success_response(message=f"缓存已清除{'(' + stock_code + ')' if stock_code else ''}")


@router.get("/list")
async def list_cached_stocks():
    """列出所有已缓存的股票代码"""
    fc = get_stock_file_cache()
    codes = await asyncio.to_thread(fc.get_stock_codes)
    result = []
    for code in codes:
        types = fc.get_stock_data_types(code)
        result.append({"code": code, "data_types": types})
    return success_response(data={"stocks": result, "total": len(result)})
