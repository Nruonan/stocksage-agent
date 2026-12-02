"""
智能股票分析助手 — 行情数据API路由

提供个股行情、指数行情、板块行情查询接口。
"""

import asyncio

from fastapi import APIRouter, Query
from app.services import market_service
from app.utils.mx_http import mx_result_to_http
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/market", tags=["行情数据"])


@router.get("/search")
async def search_stock(
    q: str = Query(..., description="股票代码或名称，如 600519 / 贵州茅台 / AAPL"),
    market: str = Query(default="auto", description="市场过滤: auto/cn/hk/us"),
    limit: int = Query(default=10, ge=1, le=20, description="返回条数上限"),
):
    """按代码或名称搜索标的

    - A股：支持代码与名称（走 24h 缓存的代码表）
    - 港股 / 美股：仅支持代码（名称列表需东财全市场快照，代价过高）
    """
    result = await asyncio.to_thread(market_service.search_stocks, q, market, limit)
    if not result["success"]:
        return error_response(code=400, message=result.get("error", "搜索失败"))
    return success_response(data=result, message=f"共 {len(result['items'])} 条匹配")

@router.get("/quote/{code}")
async def get_stock_quote(code: str):
    """获取个股实时行情

    - **code**: 6位股票代码，如 600519（贵州茅台）、000001（平安银行）
    """
    if not code or len(code) < 4:
        return error_response(code=400, message="请输入有效的股票代码")

    result = await asyncio.to_thread(market_service.get_stock_quote, code)
    return mx_result_to_http(result)


@router.get("/index")
async def get_index_quote(name: str = Query(default="沪深300", description="指数名称")):
    """获取指数行情

    - **name**: 指数名称，如 沪深300、上证指数、创业板指
    """
    result = await asyncio.to_thread(market_service.get_index_quote, name)
    return mx_result_to_http(result)


@router.get("/sector/{name}")
async def get_sector_quote(name: str):
    """获取板块行情

    - **name**: 板块名称，如 白酒、新能源、半导体
    """
    if not name:
        return error_response(code=400, message="请输入板块名称")

    result = await asyncio.to_thread(market_service.get_sector_quote, name)
    return mx_result_to_http(result)


@router.get("/history/{code}")
async def get_stock_history(
    code: str,
    days: int = Query(default=30, ge=1, le=30, description="回溯交易日数（默认 30，最多 30 天）"),
    adjust: str = Query(default="qfq", description="复权: 空=不复权 / qfq=前复权 / hfq=后复权"),
):
    """获取个股历史日线（默认前复权，最多 30 个交易日）"""
    if not code or len(code) < 4:
        return error_response(code=400, message="请输入有效的股票代码")

    result = await asyncio.to_thread(market_service.get_stock_history, code, days, adjust)
    return mx_result_to_http(result)


@router.get("/minute/{code}")
async def get_stock_minute(
    code: str,
    period: str = Query(default="1", description="周期: 1/5/15/30/60 分钟"),
    days: int = Query(default=1, ge=1, le=5, description="回溯天数（默认当日，最多 5 天）"),
):
    """获取个股分钟线（分时图 / 分钟 K 线）"""
    if not code or len(code) < 4:
        return error_response(code=400, message="请输入有效的股票代码")
    if period not in ("1", "5", "15", "30", "60"):
        return error_response(code=400, message="周期只支持 1/5/15/30/60")
    if days < 1 or days > 5:
        return error_response(code=400, message="回溯天数需在 1~5 之间")

    result = await asyncio.to_thread(market_service.get_stock_minute, code, period, days)
    return mx_result_to_http(result)


@router.get("/index/history")
async def get_index_history(
    name: str = Query(..., description="指数名称：上证指数/深证成指/创业板指/沪深300"),
    days: int = Query(default=30, ge=1, le=120, description="回溯交易日数（默认 30）"),
):
    """首页行情图：指数日线（只开放顶部四个指数）"""
    if not name or not name.strip():
        return error_response(code=400, message="请提供指数名称")
    result = await asyncio.to_thread(market_service.get_index_history, name.strip(), days)
    return mx_result_to_http(result)


@router.get("/index/minute")
async def get_index_minute(
    name: str = Query(..., description="指数名称：上证指数/深证成指/创业板指/沪深300"),
    period: str = Query(default="1", description="周期: 1/5/15/30/60 分钟"),
    days: int = Query(default=1, ge=1, le=5, description="回溯交易日数（默认当日）"),
):
    """首页行情图：指数分钟线（只开放顶部四个指数）"""
    if not name or not name.strip():
        return error_response(code=400, message="请提供指数名称")
    if period not in ("1", "5", "15", "30", "60"):
        return error_response(code=400, message="周期只支持 1/5/15/30/60")
    result = await asyncio.to_thread(
        market_service.get_index_minute, name.strip(), period, days
    )
    return mx_result_to_http(result)


@router.get("/indices")
async def get_index_quotes(
    names: str = Query(
        default="沪深300,上证指数,深证成指,创业板指",
        description="逗号分隔的指数名称",
    ),
):
    """批量获取多个指数行情（一次取数，供仪表盘首屏使用）"""
    labels = [item.strip() for item in names.split(",") if item.strip()]
    if not labels:
        return error_response(code=400, message="请提供指数名称")
    if len(labels) > 12:
        return error_response(code=400, message="一次最多查询 12 个指数")

    result = await asyncio.to_thread(market_service.get_index_quotes, labels)
    return mx_result_to_http(result)


@router.get("/indicators/{code}")
async def get_stock_indicators(
    code: str,
    days: int = Query(default=60, ge=10, le=120, description="返回的K线根数（10~120）"),
):
    """获取个股技术指标（MACD/KDJ/RSI/MA/BOLL），与 K 线逐根对齐"""
    if not code or len(code) < 4:
        return error_response(code=400, message="请输入有效的股票代码")

    result = await asyncio.to_thread(market_service.get_stock_indicators, code, days)
    return mx_result_to_http(result)
