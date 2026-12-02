"""模拟交易服务层 — 本地撮合（替代妙想 mockTrading 云端接口）。

撮合规则（简化撮合器，非逐笔撮合）：
- 市价单：按 akShare 最新价立即成交，行情不可用时直接报错，不落废单；
- 限价单：买入价 >= 最新价 或 卖出价 <= 最新价 时按委托价成交，否则挂 pending；
- 买单 pending 时冻结资金，卖单 pending 时冻结可卖数量，撤单时解冻。

金额为浮点，模拟场景不引入手续费与滑点。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
_AGENTS_DIR = _PROJECT_ROOT / "agents"

for p in [_AGENTS_DIR, str(_PROJECT_ROOT)]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from sqlalchemy import delete, select

from app.models.database import async_session_factory
from app.models.simulation import (
    SimulationAccount,
    SimulationOrder,
    SimulationPosition,
    SimulationTrade,
)
from app.services import akshare_service, akshare_market_service
from app.services.market_code import parse_market_code

_INITIAL_CASH = 1_000_000.0
_STATUS_TEXT = {
    "pending": "待成交",
    "done": "已成交",
    "cancelled": "已撤单",
    "rejected": "废单",
}


def _normalize_user(user_id: str) -> str:
    """user_id 必须由 API 层传入；缺失视为编程错误，不再回落到共享的 default 账户。"""
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError("缺少 user_id：模拟交易必须按用户隔离")
    return uid


def _num(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("%", "").strip()
    if not text or text in ("--", "-"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _new_order_id() -> str:
    return f"{datetime.now().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:6].upper()}"


def _fetch_quote(market: str, code: str) -> dict:
    """实时行情（失败返回空 dict，由调用方决定是否报错）。"""
    try:
        if market == "hk":
            return akshare_market_service.hk_quote_row(code)
        if market == "us":
            return akshare_market_service.us_quote_row(code)
        return akshare_service.stock_quote_row(code)
    except akshare_service.AkshareError:
        return {}


async def _get_or_create_account(session, uid: str) -> SimulationAccount:
    account = (
        await session.execute(
            select(SimulationAccount).where(SimulationAccount.user_id == uid)
        )
    ).scalars().first()
    if account is not None:
        return account

    account = SimulationAccount(user_id=uid, initial_cash=_INITIAL_CASH, cash=_INITIAL_CASH)
    session.add(account)
    await session.flush()
    return account


async def _load_positions(session, uid: str) -> list[SimulationPosition]:
    rows = (
        await session.execute(
            select(SimulationPosition)
            .where(SimulationPosition.user_id == uid, SimulationPosition.quantity > 0)
            .order_by(SimulationPosition.code)
        )
    ).scalars().all()
    return list(rows)


def _position_payload(position: SimulationPosition, quote: dict) -> dict:
    current_price = _num(quote.get("最新价")) or position.avg_cost
    market_value = round(current_price * position.quantity, 2)
    cost_value = position.avg_cost * position.quantity
    profit_loss = round(market_value - cost_value, 2)
    profit_loss_rate = round(profit_loss / cost_value * 100, 2) if cost_value else 0.0
    return {
        "stock_code": position.code,
        "market": position.market or "cn",
        "stock_name": position.name or str(quote.get("名称") or ""),
        "quantity": position.quantity,
        "available": position.available,
        "cost_price": round(position.avg_cost, 3),
        "current_price": round(current_price, 3),
        "profit_loss": profit_loss,
        "profit_loss_rate": profit_loss_rate,
        "market_value": market_value,
    }


async def get_positions(user_id: str) -> dict:
    """查询模拟持仓"""
    uid = _normalize_user(user_id)
    result = {"success": False, "positions": [], "total": 0, "error": None}

    try:
        async with async_session_factory() as session:
            positions = await _load_positions(session, uid)
            items = [(p.market or "cn", p.code) for p in positions]
    except Exception as exc:
        result["error"] = f"查询持仓失败：{exc}"
        return result

    quotes = await asyncio.to_thread(_quote_map, items)
    parsed = [_position_payload(p, quotes.get(p.code.upper(), {})) for p in positions]
    result["success"] = True
    result["positions"] = parsed
    result["total"] = len(parsed)
    return result


def _quote_map(items: list[tuple[str, str]]) -> dict[str, dict]:
    """按标的逐个取行情（hk/us 全市场快照代价过高，不走快照）。"""
    out: dict[str, dict] = {}
    for market, code in items:
        row = _fetch_quote(market, code)
        if row:
            out[(code or "").upper()] = row
    return out


async def get_balance(user_id: str) -> dict:
    """查询模拟账户资金"""
    uid = _normalize_user(user_id)
    result = {"success": False, "balance": {}, "error": None}

    try:
        async with async_session_factory() as session:
            account = await _get_or_create_account(session, uid)
            await session.commit()
            positions = await _load_positions(session, uid)
            items = [(p.market or "cn", p.code) for p in positions]
            cash = account.cash
            frozen = account.frozen_cash
            initial = account.initial_cash
    except Exception as exc:
        result["error"] = f"查询资金失败：{exc}"
        return result

    quotes = await asyncio.to_thread(_quote_map, items)
    market_value = 0.0
    for position in positions:
        quote = quotes.get(position.code.upper(), {})
        current_price = _num(quote.get("最新价")) or position.avg_cost
        market_value += current_price * position.quantity
    market_value = round(market_value, 2)

    total_assets = round(cash + frozen + market_value, 2)
    result["success"] = True
    result["balance"] = {
        "initial_cash": round(initial, 2),
        "total_assets": total_assets,
        "available_balance": round(cash, 2),
        "frozen_balance": round(frozen, 2),
        "market_value": market_value,
        "total_profit_loss": round(total_assets - initial, 2),
    }
    return result


async def get_orders(user_id: str) -> dict:
    """查询委托记录（新到旧）"""
    uid = _normalize_user(user_id)
    result = {"success": False, "orders": [], "total": 0, "error": None}

    try:
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    select(SimulationOrder)
                    .where(SimulationOrder.user_id == uid)
                    .order_by(SimulationOrder.created_at.desc(), SimulationOrder.id.desc())
                    .limit(200)
                )
            ).scalars().all()
    except Exception as exc:
        result["error"] = f"查询委托失败：{exc}"
        return result

    orders = []
    for row in rows:
        orders.append(
            {
                "order_id": row.order_id,
                "stock_code": row.code,
                "market": row.market or "cn",
                "stock_name": row.name,
                "trade_type": row.side,
                "price": round(row.filled_price or row.price, 3),
                "order_price": round(row.price, 3),
                "quantity": row.quantity,
                "filled_qty": row.filled_qty,
                "status": row.status,
                "status_text": _STATUS_TEXT.get(row.status, row.status),
                "message": row.message or "",
                "create_time": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
            }
        )

    result["success"] = True
    result["orders"] = orders
    result["total"] = len(orders)
    return result


async def place_order(
    trade_type: str,
    stock_code: str,
    quantity: int,
    *,
    user_id: str,
    price: Optional[float] = None,
) -> dict:
    """模拟下单：市价单立即成交，限价单可成交则成交否则挂单"""
    uid = _normalize_user(user_id)
    result = {"success": False, "order_id": "", "message": "", "error": None}

    try:
        mc = parse_market_code(stock_code)
    except ValueError as exc:
        result["error"] = str(exc)
        return result

    market = mc.market
    code = mc.symbol
    if not code:
        result["error"] = "股票代码不能为空"
        return result
    if quantity <= 0 or quantity % 100 != 0:
        result["error"] = "委托数量必须是 100 的整数倍"
        return result
    if trade_type not in ("buy", "sell"):
        result["error"] = "交易类型只能是 buy 或 sell"
        return result

    if price is not None and price <= 0:
        result["error"] = "委托价格必须大于 0"
        return result

    quote = await asyncio.to_thread(_fetch_quote, market, code)
    latest = _num(quote.get("最新价"))
    name = str(quote.get("名称") or "")

    limit_price = float(price) if price is not None else None
    if limit_price is None and latest is None:
        result["error"] = "行情暂不可用，无法按市价成交，请改用限价委托"
        return result

    # 判定是否可立即成交
    if limit_price is None:
        deal_price = latest
        filled = True
    else:
        if latest is None:
            filled = False
            deal_price = limit_price
        elif trade_type == "buy":
            filled = limit_price >= latest
            deal_price = limit_price
        else:
            filled = limit_price <= latest
            deal_price = limit_price

    order_price = limit_price if limit_price is not None else float(latest)
    amount = round(deal_price * quantity, 2) if filled else 0.0
    order_id = _new_order_id()

    try:
        async with async_session_factory() as session:
            account = await _get_or_create_account(session, uid)
            position = (
                await session.execute(
                    select(SimulationPosition).where(
                        SimulationPosition.user_id == uid,
                        SimulationPosition.market == market,
                        SimulationPosition.code == code,
                    )
                )
            ).scalars().first()

            if trade_type == "buy":
                need_cash = amount if filled else round(order_price * quantity, 2)
                if account.cash < need_cash:
                    result["error"] = (
                        f"可用资金不足：需要 {need_cash:.2f}，当前 {account.cash:.2f}"
                    )
                    return result
            else:
                if position is None or position.available < quantity:
                    available = position.available if position else 0
                    result["error"] = f"可卖数量不足：需要 {quantity}，可卖 {available}"
                    return result

            order = SimulationOrder(
                order_id=order_id,
                user_id=uid,
                market=market,
                code=code,
                name=name,
                side=trade_type,
                price=round(order_price, 3),
                quantity=quantity,
                status="pending",
            )

            if filled:
                order.status = "done"
                order.filled_price = round(deal_price, 3)
                order.filled_qty = quantity
                order.filled_at = datetime.now()
                order.message = "即时成交"

                if trade_type == "buy":
                    account.cash = round(account.cash - amount, 2)
                    if position is None:
                        position = SimulationPosition(
                            user_id=uid,
                            market=market,
                            code=code,
                            name=name,
                            quantity=quantity,
                            available=quantity,
                        )
                        session.add(position)
                        position.avg_cost = round(deal_price, 3)
                    else:
                        total_cost = position.avg_cost * position.quantity + amount
                        position.quantity += quantity
                        position.available += quantity
                        position.avg_cost = round(total_cost / position.quantity, 3)
                    if name and not position.name:
                        position.name = name
                else:
                    account.cash = round(account.cash + amount, 2)
                    position.quantity -= quantity
                    position.available -= quantity

                session.add(order)
                await session.flush()
                session.add(
                    SimulationTrade(
                        order_id=order_id,
                        user_id=uid,
                        market=market,
                        code=code,
                        side=trade_type,
                        price=round(deal_price, 3),
                        quantity=quantity,
                        amount=amount,
                    )
                )
            else:
                order.message = "已挂单，等待价格触及"
                if trade_type == "buy":
                    frozen = round(order_price * quantity, 2)
                    account.cash = round(account.cash - frozen, 2)
                    account.frozen_cash = round(account.frozen_cash + frozen, 2)
                else:
                    position.available -= quantity
                session.add(order)

            await session.commit()
    except Exception as exc:
        result["error"] = f"下单失败：{exc}"
        return result

    result["success"] = True
    result["order_id"] = order_id
    result["message"] = (
        f"{'买入' if trade_type == 'buy' else '卖出'} {name or code} {quantity} 股，"
        f"成交价 {deal_price:.3f}" if filled else f"已挂单：{name or code} {quantity} 股 @ {order_price:.3f}"
    )
    return result


async def cancel_order(order_id: str, *, stock_code: str = "", user_id: str) -> dict:
    """撤销未成交委托"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    try:
        async with async_session_factory() as session:
            order = (
                await session.execute(
                    select(SimulationOrder).where(
                        SimulationOrder.user_id == uid, SimulationOrder.order_id == order_id
                    )
                )
            ).scalars().first()
            if order is None:
                result["error"] = f"未找到委托 {order_id}"
                return result
            if order.status != "pending":
                result["error"] = f"该委托状态为{_STATUS_TEXT.get(order.status, order.status)}，不可撤单"
                return result

            account = await _get_or_create_account(session, uid)
            if order.side == "buy":
                frozen = round(order.price * order.quantity, 2)
                account.frozen_cash = round(max(0.0, account.frozen_cash - frozen), 2)
                account.cash = round(account.cash + frozen, 2)
            else:
                position = (
                    await session.execute(
                        select(SimulationPosition).where(
                            SimulationPosition.user_id == uid,
                            SimulationPosition.market == (order.market or "cn"),
                            SimulationPosition.code == order.code,
                        )
                    )
                ).scalars().first()
                if position is not None:
                    position.available += order.quantity

            order.status = "cancelled"
            order.message = "用户撤单"
            await session.commit()
    except Exception as exc:
        result["error"] = f"撤单失败：{exc}"
        return result

    result["success"] = True
    result["message"] = f"已撤销委托 {order_id}"
    return result


async def cancel_all_orders(user_id: str) -> dict:
    """一键撤销全部未成交委托"""
    uid = _normalize_user(user_id)
    result = {"success": False, "message": "", "error": None}

    try:
        async with async_session_factory() as session:
            orders = (
                await session.execute(
                    select(SimulationOrder).where(
                        SimulationOrder.user_id == uid, SimulationOrder.status == "pending"
                    )
                )
            ).scalars().all()
            if not orders:
                result["success"] = True
                result["message"] = "没有可撤销的委托"
                return result

            account = await _get_or_create_account(session, uid)
            for order in orders:
                if order.side == "buy":
                    frozen = round(order.price * order.quantity, 2)
                    account.frozen_cash = round(max(0.0, account.frozen_cash - frozen), 2)
                    account.cash = round(account.cash + frozen, 2)
                else:
                    position = (
                        await session.execute(
                            select(SimulationPosition).where(
                                SimulationPosition.user_id == uid,
                                SimulationPosition.market == (order.market or "cn"),
                                SimulationPosition.code == order.code,
                            )
                        )
                    ).scalars().first()
                    if position is not None:
                        position.available += order.quantity
                order.status = "cancelled"
                order.message = "一键撤单"

            await session.commit()
            count = len(orders)
    except Exception as exc:
        result["error"] = f"一键撤单失败：{exc}"
        return result

    result["success"] = True
    result["message"] = f"已撤销 {count} 笔委托"
    return result
