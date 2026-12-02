"""AI 对话助手 WebSocket 端点 — 双向流式对话。

协议见 docs/WebSocket流式对话设计.md：
- 首帧 auth（JWT）→ session.ready
- chat.send → chat.delta/chat.trace/... → chat.done
- chat.cancel 中断当前生成
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.models.database import async_session_factory
from app.services import auth_service, chat_service, chat_ws_hub

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AI对话助手 WS"])

_AUTH_TIMEOUT_SECONDS = 5.0

# NDJSON 事件 type → WS 协议 type 映射；未列出的原样透传
_EVENT_TYPE_MAP = {
    "delta": "chat.delta",
    "trace": "chat.trace",
    "telemetry": "chat.trace",
    "done": "chat.done",
    "error": "error",
}


def _to_ws_event(event: dict, msg_id: str) -> dict | None:
    """把 chat_service 的 NDJSON 事件映射为 WS 协议事件。"""
    event_type = event.get("type", "")
    if event_type == "meta":
        return None  # session_id 由 meta 单独处理
    ws_type = _EVENT_TYPE_MAP.get(event_type)
    if ws_type is None:
        # thinking / emotional / status / summary 等原样透传为 chat.{type}
        ws_type = f"chat.{event_type}"
    return {**event, "type": ws_type, "id": msg_id}


def _next_or_none(gen):
    """取下一个事件；生成器耗尽返回 None（避免 StopIteration 跨线程传播）。"""
    try:
        return next(gen)
    except StopIteration:
        return None


async def _next_event(gen, cancel_flag: asyncio.Event) -> dict | None:
    """在线程中从同步生成器取下一个事件；支持取消。"""
    if cancel_flag.is_set():
        return None
    return await asyncio.to_thread(_next_or_none, gen)


def _close_gen(gen) -> None:
    """尽力关闭生成器，释放底层资源。"""
    close = getattr(gen, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


async def _run_generation(
    ws: WebSocket,
    *,
    msg_id: str,
    payload: dict,
    user_id: str,
    cancel_flag: asyncio.Event,
) -> None:
    """执行一轮生成：消费 chat_service 事件流并逐帧推送。"""
    cancelled = False
    gen = None
    try:
        mode = payload.get("mode") or "general"
        kwargs = dict(
            message=payload["content"],
            history=payload.get("history") or [],
            selected_tools=payload.get("selected_tools") or [],
            user_id=user_id,
            session_id=payload.get("session_id"),
            stock_code=payload.get("stock_code") or "",
            stock_name=payload.get("stock_name") or "",
        )
        if mode == "analysis":
            gen = iter(chat_service.iter_chat_stream_events(**kwargs))
        else:
            gen = iter(chat_service.iter_general_chat_stream_events(**kwargs))

        while True:
            if cancel_flag.is_set():
                cancelled = True
                break
            event = await _next_event(gen, cancel_flag)
            if event is None:
                break
            if not isinstance(event, dict):
                continue
            if event.get("type") == "meta":
                session_id = event.get("session_id")
                if session_id:
                    await ws.send_json({
                        "type": "session.ready",
                        "id": msg_id,
                        "session_id": session_id,
                    })
                continue
            ws_event = _to_ws_event(event, msg_id)
            if ws_event is None:
                continue
            if ws_event["type"] == "chat.done":
                continue  # 统一在 finally 中下发 done
            await ws.send_json(ws_event)

        if cancel_flag.is_set():
            cancelled = True
    except WebSocketDisconnect:
        raise
    except Exception as exc:
        logger.warning("WS 生成失败: user=%s msg=%s error=%s", user_id, msg_id, exc)
        try:
            await ws.send_json({
                "type": "error",
                "id": msg_id,
                "code": "agent_error",
                "message": f"对话服务错误: {exc}",
            })
        except Exception:
            pass
    finally:
        if gen is not None:
            await asyncio.to_thread(_close_gen, gen)
        chat_ws_hub.finish_task(user_id, msg_id)
        try:
            await ws.send_json({"type": "chat.done", "id": msg_id, "cancelled": cancelled})
        except Exception:
            pass


async def _send_error(ws: WebSocket, code: str, message: str, msg_id: str | None = None) -> None:
    event: dict[str, Any] = {"type": "error", "code": code, "message": message}
    if msg_id:
        event["id"] = msg_id
    try:
        await ws.send_json(event)
    except Exception:
        pass


async def _authenticate(token: str) -> str | None:
    """校验 JWT 并确认账号仍有效；失败返回 None。

    与 HTTP 路径保持一致（dependencies/auth.py）：停用或已删除的账号即使 token 未过期也不能建立会话。
    """
    user_id = auth_service.decode_user_id_from_token(token)
    if user_id is None:
        return None
    async with async_session_factory() as db:
        user = await auth_service.get_user_by_id(db, user_id)
    if user is None or not user.is_active:
        return None
    return str(user.id)


@router.websocket("/ws")
async def chat_ws(websocket: WebSocket):
    await websocket.accept()

    # 首帧认证：5 秒内必须收到合法 auth 帧
    user_id: str | None = None
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=_AUTH_TIMEOUT_SECONDS)
        frame = json.loads(raw)
        if not isinstance(frame, dict) or frame.get("type") != "auth":
            await _send_error(websocket, "bad_request", "首帧必须为 auth")
            await websocket.close(code=4400)
            return
        user_id = await _authenticate(str(frame.get("token") or ""))
        if user_id is None:
            await _send_error(websocket, "auth_failed", "token 无效或已过期")
            await websocket.close(code=4401)
            return
    except asyncio.TimeoutError:
        await websocket.close(code=4400)
        return
    except (json.JSONDecodeError, WebSocketDisconnect):
        await websocket.close(code=4400)
        return

    chat_ws_hub.add_connection(user_id, websocket)
    await websocket.send_json({"type": "session.ready", "user_id": user_id})

    running_msg_id: str | None = None
    running_task: asyncio.Task | None = None

    def _on_generation_done(task: asyncio.Task) -> None:
        nonlocal running_msg_id, running_task
        if task is not running_task:
            return
        running_msg_id = None
        running_task = None
        try:
            task.result()
        except (asyncio.CancelledError, WebSocketDisconnect):
            pass
        except Exception as exc:
            logger.warning("WS 生成任务异常退出: user=%s error=%s", user_id, exc)

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                await _send_error(websocket, "bad_request", "帧格式非法，必须为 JSON")
                continue
            if not isinstance(frame, dict):
                await _send_error(websocket, "bad_request", "帧必须为 JSON 对象")
                continue

            frame_type = frame.get("type")

            if frame_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if frame_type == "chat.send":
                content = str(frame.get("content") or "").strip()
                msg_id = str(frame.get("id") or uuid.uuid4().hex)
                if not content:
                    await _send_error(websocket, "bad_request", "content 不能为空", msg_id)
                    continue
                if running_task is not None and not running_task.done():
                    await _send_error(
                        websocket,
                        "rate_limited",
                        "当前有生成进行中，请先取消或等待完成",
                        msg_id,
                    )
                    continue
                running_msg_id = msg_id
                cancel_flag = chat_ws_hub.register_task(user_id, msg_id, websocket)
                # 生成放后台任务，接收循环保持可读，chat.cancel / ping 才能及时处理
                running_task = asyncio.create_task(
                    _run_generation(
                        websocket,
                        msg_id=msg_id,
                        payload=frame,
                        user_id=user_id,
                        cancel_flag=cancel_flag,
                    )
                )
                running_task.add_done_callback(_on_generation_done)
                continue

            if frame_type == "chat.cancel":
                target = str(frame.get("id") or "")
                if not target or not chat_ws_hub.cancel_task(user_id, target, websocket):
                    await _send_error(websocket, "bad_request", "无进行中的生成任务", target or None)
                continue

            await _send_error(websocket, "bad_request", f"未知帧类型: {frame_type}")
    except WebSocketDisconnect:
        pass
    finally:
        if running_msg_id is not None:
            chat_ws_hub.cancel_task(user_id, running_msg_id, websocket)
        task = running_task
        if task is not None and not task.done():
            # 断连时给生成器收尾（落库 + 关闭）留出时间，避免丢掉已有回答
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=3)
            except asyncio.TimeoutError:
                logger.warning("WS 生成任务收尾超时: user=%s msg=%s", user_id, running_msg_id)
            except Exception as exc:
                logger.debug("WS 生成任务收尾异常: user=%s error=%s", user_id, exc)
        chat_ws_hub.remove_connection(user_id, websocket)
