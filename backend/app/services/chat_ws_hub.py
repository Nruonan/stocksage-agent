"""WebSocket 聊天连接中心 — 任务注册、取消与主动推送。

设计见 docs/WebSocket流式对话设计.md。
单进程内存实现：每连接同时只允许一条进行中的生成任务。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

# (user_id, msg_id) -> 进行中的生成任务句柄（cancel 标志 + 所属 WebSocket）
# 用用户维度做键，避免不同客户端撞同一个 msg_id 时互相覆盖或互相取消
_running_tasks: dict[tuple[str, str], dict[str, Any]] = {}
# user_id -> 活跃连接集合（服务端主动推送用）
_user_connections: dict[str, set[WebSocket]] = {}


def register_task(user_id: str, msg_id: str, ws: WebSocket) -> asyncio.Event:
    """注册一条进行中的生成任务，返回取消标志。"""
    cancel_flag = asyncio.Event()
    _running_tasks[(user_id, msg_id)] = {"ws": ws, "cancel": cancel_flag}
    return cancel_flag


def cancel_task(user_id: str, msg_id: str, ws: WebSocket | None = None) -> bool:
    """请求取消生成任务；任务不存在或不属于该连接时返回 False。"""
    task = _running_tasks.get((user_id, msg_id))
    if not task:
        return False
    if ws is not None and task["ws"] is not ws:
        return False
    task["cancel"].set()
    return True


def finish_task(user_id: str, msg_id: str) -> None:
    """生成结束（正常/异常/取消）后注销。"""
    _running_tasks.pop((user_id, msg_id), None)


def is_running(user_id: str, msg_id: str) -> bool:
    return (user_id, msg_id) in _running_tasks


def add_connection(user_id: str, ws: WebSocket) -> None:
    _user_connections.setdefault(user_id, set()).add(ws)


def remove_connection(user_id: str, ws: WebSocket) -> None:
    conns = _user_connections.get(user_id)
    if conns is None:
        return
    conns.discard(ws)
    if not conns:
        _user_connections.pop(user_id, None)


async def push_to_user(user_id: str, event: dict) -> int:
    """向用户所有活跃连接推送事件，返回送达连接数。"""
    conns = _user_connections.get(user_id) or set()
    delivered = 0
    for ws in list(conns):
        try:
            await ws.send_json(event)
            delivered += 1
        except Exception as exc:
            logger.debug("主动推送失败: user=%s error=%s", user_id, exc)
            remove_connection(user_id, ws)
    return delivered
