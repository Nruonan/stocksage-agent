"""自选股服务层 — 本地数据库存储（替代妙想 mx_zixuan 云端自选）。

列表读取时用 akshare 按市场快照补齐现价/涨跌幅/换手率/量比；
快照不可用时仍返回代码与名称，避免整块失败。
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
_AGENTS_DIR = _PROJECT_ROOT / "agents"

for p in [_AGENTS_DIR, str(_PROJECT_ROOT)]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from sqlalchemy import and_, delete, select

from app.models.database import async_session_factory
from app.models.watchlist import WatchlistItem
from app.services import akshare_service, akshare_market_service, market_name_index
from app.services.market_code import parse_market_code


def _normalize_user(user_id: str) -> str:
    """user_id 必须由 API 层传入；缺失视为编程错误，不再回落到共享的 default 自选股。"""
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError("缺少 user_id：自选股必须按用户隔离")
    return uid


def _quote_for(market: str, code: str) -> dict:
    """单标的行情：cn 走 A 股快照，hk/us 走按标的取数（全量快照太慢）。"""
    try:
        if market == "hk":
            return akshare_market_service.hk_quote_row(code)
        if market == "us":
            return akshare_market_service.us_quote_row(code)
    except akshare_service.AkshareError:
        return {}

    try:
        target = (code or "").strip().upper()
        for row in akshare_service.stock_spot_all():
            if str(row.get("代码") or "").strip().upper() == target:
                return row
    except akshare_service.AkshareError:
        return {}
    return {}


def _fetch_quote_map(items: list[tuple[str, str]]) -> dict[str, dict]:
    """按标的逐个取行情（hk/us 不支持全市场快照的低成本查询）。"""
    out: dict[str, dict] = {}
    for market, code in items:
        row = _quote_for(market, code)
        if row:
            out[(code or "").upper()] = row
    return out


def _name_from_spot(market: str, code: str) -> str:
    """取股票名称：cn 查全市场快照，hk/us 查离线名称索引（不发起远端请求）。"""
    if market != "cn":
        return market_name_index.name_of(market, code)
    try:
        rows = akshare_service.stock_spot_all()
    except akshare_service.AkshareError:
        return ""
    target = (code or "").strip().upper()
    for row in rows:
        if str(row.get("代码") or "").strip().upper() == target:
            return str(row.get("名称") or "").strip()
    return ""


def _resolve_stock(stock_input: str) -> tuple[str, str, str]:
    """把股票代码或名称解析成 (market, code, name)。

    带市场前缀（hk00700 / usAAPL）或 6 位代码时只查对应市场快照；
    名称输入才需要 24h 缓存的 A 股代码表（首次拉取实测 ~11s，不能放在常用路径）。
    """
    text = (stock_input or "").strip()
    if not text:
        raise akshare_service.AkshareError(
            "请输入股票代码或名称", kind="not_found", source="watchlist"
        )

    mc = parse_market_code(text)
    is_explicit_code = mc.market in ("hk", "us") or bool(re.fullmatch(r"\d{6}", text))
    if is_explicit_code:
        code = mc.symbol
        market = mc.market
        name = _name_from_spot(market, code)
        if name:
            return market, code, name
        # cn 快照没覆盖（新股/停牌/快照过期）才退回代码表；hk/us 取不到名称也允许按代码入库
        if market == "cn":
            try:
                for row in akshare_service.stock_code_list():
                    if str(row.get("code") or "").strip() == code:
                        return "cn", code, str(row.get("name") or "").strip()
            except akshare_service.AkshareError:
                pass
        return market, code, ""

    for row in akshare_service.stock_code_list():
        name = str(row.get("name") or "").strip()
        if name and (name == text or (len(text) >= 2 and text in name)):
            return "cn", str(row.get("code") or "").strip(), name

    raise akshare_service.AkshareError(
        f"未找到股票：{text}", kind="not_found", source="watchlist"
    )


async def get_watchlist(user_id: str) -> dict:
    """查询自选股列表（本地库 + akShare 行情）。"""
    uid = _normalize_user(user_id)
    result = {"success": False, "stocks": [], "total": 0, "error": None}

    try:
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    select(WatchlistItem)
                    .where(WatchlistItem.user_id == uid)
                    .order_by(WatchlistItem.sort_order, WatchlistItem.id)
                )
            ).scalars().all()
            items = [
                {
                    "code": r.code,
                    "market": r.market or "cn",
                    "name": r.name,
                    "note": r.note or "",
                }
                for r in rows
            ]
    except Exception as exc:
        result["error"] = f"查询自选股失败：{exc}"
        return result

    quotes = await asyncio.to_thread(
        _fetch_quote_map, [(it["market"], it["code"]) for it in items]
    )

    stocks = []
    for item in items:
        quote = quotes.get(item["code"].upper(), {})
        stocks.append(
            {
                "code": item["code"],
                "market": item["market"],
                "name": item["name"] or str(quote.get("名称") or ""),
                "price": quote.get("最新价", ""),
                "change_pct": quote.get("涨跌幅", ""),
                "change_amount": quote.get("涨跌额", ""),
                "turnover_rate": quote.get("换手率", ""),
                "volume_ratio": quote.get("量比", ""),
                "note": item["note"],
            }
        )

    result["success"] = True
    result["stocks"] = stocks
    result["total"] = len(stocks)
    return result


async def add_to_watchlist(stock_input: str, user_id: str) -> dict:
    """添加股票到自选股（代码或名称均可）。"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    try:
        market, code, name = await asyncio.to_thread(_resolve_stock, stock_input)
    except akshare_service.AkshareError as exc:
        result["error"] = str(exc)
        return result

    try:
        async with async_session_factory() as session:
            existing = (
                await session.execute(
                    select(WatchlistItem).where(
                        WatchlistItem.user_id == uid,
                        WatchlistItem.market == market,
                        WatchlistItem.code == code,
                    )
                )
            ).scalars().first()
            if existing is not None:
                result["success"] = True
                result["message"] = f"{existing.name or code} 已在自选股中"
                return result

            session.add(WatchlistItem(user_id=uid, market=market, code=code, name=name))
            await session.commit()
    except Exception as exc:
        result["error"] = f"写入自选股失败：{exc}"
        return result

    result["success"] = True
    result["message"] = f"已将 {name or code} 加入自选"
    return result


async def delete_from_watchlist(stock_input: str, user_id: str) -> dict:
    """从自选股删除（代码或名称均可）。"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    text = (stock_input or "").strip()
    if not text:
        result["error"] = "请输入股票代码或名称"
        return result

    mc = parse_market_code(text)
    is_code = mc.market in ("hk", "us") or bool(re.fullmatch(r"\d{6}", text))
    try:
        async with async_session_factory() as session:
            if is_code:
                condition = and_(
                    WatchlistItem.market == mc.market,
                    WatchlistItem.code == mc.symbol,
                )
            else:
                condition = WatchlistItem.name == text
            rows = (
                await session.execute(
                    select(WatchlistItem).where(WatchlistItem.user_id == uid, condition)
                )
            ).scalars().all()
            if not rows:
                result["error"] = f"自选股中没有 {text}"
                return result

            removed = rows[0].name or rows[0].code
            await session.execute(
                delete(WatchlistItem).where(
                    WatchlistItem.user_id == uid, WatchlistItem.id == rows[0].id
                )
            )
            await session.commit()
    except Exception as exc:
        result["error"] = f"删除自选股失败：{exc}"
        return result

    result["success"] = True
    result["message"] = f"已将 {removed} 从自选中移除"
    return result
