"""自选股服务层 — 本地数据库存储（替代妙想 mx_zixuan 云端自选）。

列表读取时用 akShare 全市场快照补齐现价/涨跌幅/换手率/量比；
快照不可用时仍返回代码与名称，并把原因写入 error 之外的字段，避免整块失败。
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

from sqlalchemy import delete, select

from app.models.database import async_session_factory
from app.models.watchlist import WatchlistItem
from app.services import akshare_service


def _normalize_user(user_id: str | None) -> str:
    return (user_id or "default").strip() or "default"


def _fetch_quote_map(codes: list[str]) -> dict[str, dict]:
    """从全市场快照里挑出需要的股票（快照本身有 120s 缓存）。"""
    if not codes:
        return {}
    try:
        rows = akshare_service.stock_spot_all()
    except akshare_service.AkshareError:
        return {}
    wanted = {code.upper() for code in codes}
    return {
        str(row.get("代码") or "").upper(): row
        for row in rows
        if str(row.get("代码") or "").upper() in wanted
    }


def _resolve_stock(stock_input: str) -> tuple[str, str]:
    """把股票代码或名称解析成 (code, name)。"""
    text = (stock_input or "").strip()
    if not text:
        raise akshare_service.AkshareError(
            "请输入股票代码或名称", kind="not_found", source="watchlist"
        )

    match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    target_code = match.group(1) if match else ""

    rows = akshare_service.stock_code_list()
    if target_code:
        for row in rows:
            if str(row.get("code") or "").strip() == target_code:
                return target_code, str(row.get("name") or "").strip()
        return target_code, ""

    for row in rows:
        name = str(row.get("name") or "").strip()
        if name and (name == text or (len(text) >= 2 and text in name)):
            return str(row.get("code") or "").strip(), name

    raise akshare_service.AkshareError(
        f"未找到股票：{text}", kind="not_found", source="watchlist"
    )


async def get_watchlist(user_id: str = "default") -> dict:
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
            items = [{"code": r.code, "name": r.name, "note": r.note or ""} for r in rows]
    except Exception as exc:
        result["error"] = f"查询自选股失败：{exc}"
        return result

    quotes = await asyncio.to_thread(_fetch_quote_map, [it["code"] for it in items])

    stocks = []
    for item in items:
        quote = quotes.get(item["code"].upper(), {})
        stocks.append(
            {
                "code": item["code"],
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


async def add_to_watchlist(stock_input: str, user_id: str = "default") -> dict:
    """添加股票到自选股（代码或名称均可）。"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    try:
        code, name = await asyncio.to_thread(_resolve_stock, stock_input)
    except akshare_service.AkshareError as exc:
        result["error"] = str(exc)
        return result

    try:
        async with async_session_factory() as session:
            existing = (
                await session.execute(
                    select(WatchlistItem).where(
                        WatchlistItem.user_id == uid, WatchlistItem.code == code
                    )
                )
            ).scalars().first()
            if existing is not None:
                result["success"] = True
                result["message"] = f"{existing.name or code} 已在自选股中"
                return result

            session.add(WatchlistItem(user_id=uid, code=code, name=name))
            await session.commit()
    except Exception as exc:
        result["error"] = f"写入自选股失败：{exc}"
        return result

    result["success"] = True
    result["message"] = f"已将 {name or code} 加入自选"
    return result


async def delete_from_watchlist(stock_input: str, user_id: str = "default") -> dict:
    """从自选股删除（代码或名称均可）。"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    text = (stock_input or "").strip()
    if not text:
        result["error"] = "请输入股票代码或名称"
        return result

    match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    try:
        async with async_session_factory() as session:
            if match:
                condition = WatchlistItem.code == match.group(1)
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
