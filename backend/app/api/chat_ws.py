"""AI 对话助手 WebSocket 端点 — 双向流式对话。

协议见 docs/WebSocket流式对话设计.md：
- 首帧 auth（JWT）→ session.ready
- chat.send → chat.delta/chat.trace/chat.tool_start/chat.evidence/... → chat.done
- chat.cancel 中断当前生成
- session.resume 断线续接（按 seq 回放缓存事件后无缝接上实时流）
- 双向心跳：客户端 ping → pong；服务端空闲 ping，客户端 pong 保活

生成与连接已解耦：生成任务只往 chat_ws_hub 的流里 publish，连接只负责把订阅队列写到 socket，
因此断开重连后新连接能凭 session_id + last_seq 接着收。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.models.database import async_session_factory
from app.services import auth_service, chat_service, chat_ws_hub

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AI对话助手 WS"])

_AUTH_TIMEOUT_SECONDS = 5.0
# 生成器在线程池里跑（同步 Agent 会阻塞到下一次工具返回），独立小池避免拖住行情/质量等默认执行器
_GEN_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="chat-ws-gen")
# 服务端主动心跳间隔，以及允许的最长无入站帧时间（客户端需回 pong）
_PING_INTERVAL_SECONDS = 25.0
_INBOUND_TIMEOUT_SECONDS = 75.0

# NDJSON 事件 type → WS 协议 type 映射；未列出的原样透传
_EVENT_TYPE_MAP = {
    "delta": "chat.delta",
    "trace": "chat.trace",
    "telemetry": "chat.trace",
    "done": "chat.done",
    "error": "error",
    "evidence": "chat.evidence",
}
# 工具执行阶段事件（core/runtime.py 实时推送）映射为更细的协议事件
_TOOL_EVENT_TYPE_MAP = {
    "tool_call_started": "chat.tool_start",
    "tool_call_completed": "chat.tool_result",
    "tool_call_failed": "chat.tool_result",
    "tool_call_retried": "chat.tool_retry",
    "tool_call_fallback": "chat.tool_result",
}


class _ConnectionState:
    """单连接的可变状态：心跳水位与写锁（多协程写同一 socket 必须串行）。"""

    def __init__(self) -> None:
        self.send_lock = asyncio.Lock()
        self.last_inbound = time.monotonic()


def _to_ws_event(event: dict, msg_id: str) -> dict | None:
    """把 chat_service 的事件映射为 WS 协议事件。"""
    event_type = event.get("type", "")
    if event_type == "meta":
        return None  # session_id 由 session.ready 单独处理
    stage = event.get("stage") or ""
    if event_type == "trace" and stage in _TOOL_EVENT_TYPE_MAP:
        ws_type = _TOOL_EVENT_TYPE_MAP[stage]
    else:
        ws_type = _EVENT_TYPE_MAP.get(event_type) or f"chat.{event_type}"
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
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_GEN_EXECUTOR, _next_or_none, gen)


def _close_gen(gen) -> None:
    """尽力关闭生成器，释放底层资源。"""
    close = getattr(gen, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            logger.warning("关闭对话生成器失败: error=%s", exc)


async def _close_gen_async(gen) -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_GEN_EXECUTOR, _close_gen, gen)


async def _send(ws: WebSocket, state: _ConnectionState, payload: dict) -> None:
    async with state.send_lock:
        await ws.send_json(payload)


async def _forward(ws: WebSocket, state: _ConnectionState, queue: asyncio.Queue) -> None:
    """把订阅队列写到 socket，直到流结束或连接断开。"""
    while True:
        item = await queue.get()
        if item is chat_ws_hub.STREAM_DONE:
            return
        await _send(ws, state, item)


async def _heartbeat(ws: WebSocket, state: _ConnectionState) -> None:
    """空闲心跳：周期性下发 ping；长时间无入站帧即判定对端已死。"""
    try:
        while True:
            await asyncio.sleep(_PING_INTERVAL_SECONDS)
            if time.monotonic() - state.last_inbound > _INBOUND_TIMEOUT_SECONDS:
                logger.info("WS 心跳超时，主动关闭连接")
                await ws.close(code=4408)
                return
            await _send(ws, state, {"type": "ping", "ts": int(time.time())})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("WS 心跳发送失败: error=%s", exc)


async def _run_generation(
    stream: chat_ws_hub.GenerationStream,
    payload: dict,
    user_id: str,
) -> None:
    """执行一轮生成：只往流里 publish，不直接写 socket（便于断线续接）。"""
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
        if mode == "deep":
            # 深通道（多智能体深度研究）：显式触发，horizon/style/deadline 由前端下发
            gen = iter(
                chat_service.iter_deep_research_stream_events(
                    message=kwargs["message"],
                    stock_code=kwargs["stock_code"],
                    stock_name=kwargs["stock_name"],
                    user_id=user_id,
                    session_id=kwargs["session_id"],
                    horizon=payload.get("horizon") or "mid",
                    style=payload.get("style") or "稳健",
                    deadline_seconds=payload.get("deadline_seconds") or 180,
                )
            )
        elif mode == "analysis":
            gen = iter(chat_service.iter_chat_stream_events(**kwargs))
        else:
            gen = iter(chat_service.iter_general_chat_stream_events(**kwargs))

        while True:
            if stream.cancel.is_set():
                cancelled = True
                break
            event = await _next_event(gen, stream.cancel)
            if event is None:
                break
            if not isinstance(event, dict):
                continue
            if event.get("type") == "meta":
                session_id = event.get("session_id")
                if session_id and stream.session_id != session_id:
                    stream.session_id = session_id
                    chat_ws_hub.publish(
                        stream,
                        {"type": "session.ready", "id": stream.msg_id, "session_id": session_id},
                    )
                continue
            ws_event = _to_ws_event(event, stream.msg_id)
            if ws_event is None or ws_event["type"] == "chat.done":
                continue  # chat.done 统一在 finally 下发
            chat_ws_hub.publish(stream, ws_event)

        if stream.cancel.is_set():
            cancelled = True
    except Exception as exc:
        logger.warning("WS 生成失败: user=%s msg=%s error=%s", user_id, stream.msg_id, exc)
        chat_ws_hub.publish(
            stream,
            {
                "type": "error",
                "id": stream.msg_id,
                "code": "agent_error",
                "message": f"对话服务错误: {exc}",
            },
        )
    finally:
        if gen is not None:
            await _close_gen_async(gen)
        chat_ws_hub.publish(
            stream, {"type": "chat.done", "id": stream.msg_id, "cancelled": cancelled}
        )
        chat_ws_hub.finish_stream(stream)


async def _send_error(ws: WebSocket, state: _ConnectionState, code: str, message: str, msg_id: str | None = None) -> None:
    event: dict[str, Any] = {"type": "error", "code": code, "message": message}
    if msg_id:
        event["id"] = msg_id
    try:
        await _send(ws, state, event)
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
    state = _ConnectionState()

    # 首帧认证：5 秒内必须收到合法 auth 帧
    user_id: str | None = None
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=_AUTH_TIMEOUT_SECONDS)
        frame = json.loads(raw)
        if not isinstance(frame, dict) or frame.get("type") != "auth":
            await _send_error(websocket, state, "bad_request", "首帧必须为 auth")
            await websocket.close(code=4400)
            return
        user_id = await _authenticate(str(frame.get("token") or ""))
        if user_id is None:
            await _send_error(websocket, state, "auth_failed", "token 无效或已过期")
            await websocket.close(code=4401)
            return
    except asyncio.TimeoutError:
        await websocket.close(code=4400)
        return
    except (json.JSONDecodeError, WebSocketDisconnect):
        await websocket.close(code=4400)
        return

    state.last_inbound = time.monotonic()
    chat_ws_hub.add_connection(user_id, websocket)
    await _send(websocket, state, {"type": "session.ready", "user_id": user_id})

    running_task: asyncio.Task | None = None
    forward_task: asyncio.Task | None = None
    active_stream: chat_ws_hub.GenerationStream | None = None
    active_queue: asyncio.Queue | None = None

    async def _stop_forward() -> None:
        """停掉当前转发协程并从流上解绑，避免同一连接双写。"""
        nonlocal forward_task, active_stream, active_queue
        if forward_task is not None:
            if not forward_task.done():
                forward_task.cancel()
            try:
                await forward_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("WS 转发协程退出: error=%s", exc)
        if active_stream is not None:
            chat_ws_hub.detach(active_stream, active_queue)
        forward_task = None
        active_stream = None
        active_queue = None

    def _on_forward_done(task: asyncio.Task) -> None:
        """转发失败（半开连接写不出去）时解绑并关连接，否则队列会堆事件且宽限期永不启动。"""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        logger.info("WS 转发中断，关闭连接: user=%s error=%s", user_id, exc)
        if active_stream is not None:
            chat_ws_hub.detach(active_stream, active_queue)
        asyncio.create_task(websocket.close(code=1011))

    async def _start_forward(
        stream: chat_ws_hub.GenerationStream,
        from_seq: int = 0,
    ) -> None:
        nonlocal forward_task, active_stream, active_queue
        await _stop_forward()
        active_stream = stream
        active_queue = chat_ws_hub.attach(stream, from_seq=from_seq)
        forward_task = asyncio.create_task(_forward(websocket, state, active_queue))
        forward_task.add_done_callback(_on_forward_done)

    def _on_generation_done(task: asyncio.Task) -> None:
        nonlocal running_task
        if task is not running_task:
            return
        running_task = None
        try:
            task.result()
        except (asyncio.CancelledError, WebSocketDisconnect):
            pass
        except Exception as exc:
            logger.warning("WS 生成任务异常退出: user=%s error=%s", user_id, exc)

    heartbeat = asyncio.create_task(_heartbeat(websocket, state))
    try:
        while True:
            raw = await websocket.receive_text()
            state.last_inbound = time.monotonic()
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                await _send_error(websocket, state, "bad_request", "帧格式非法，必须为 JSON")
                continue
            if not isinstance(frame, dict):
                await _send_error(websocket, state, "bad_request", "帧必须为 JSON 对象")
                continue

            frame_type = frame.get("type")

            if frame_type == "ping":
                await _send(websocket, state, {"type": "pong"})
                continue

            if frame_type == "pong":
                continue

            if frame_type == "chat.send":
                content = str(frame.get("content") or "").strip()
                msg_id = str(frame.get("id") or uuid.uuid4().hex)
                if not content:
                    await _send_error(websocket, state, "bad_request", "content 不能为空", msg_id)
                    continue
                if running_task is not None and not running_task.done():
                    await _send_error(
                        websocket,
                        state,
                        "rate_limited",
                        "当前有生成进行中，请先取消或等待完成",
                        msg_id,
                    )
                    continue
                stream = chat_ws_hub.open_stream(user_id, msg_id, session_id=frame.get("session_id"))
                await _start_forward(stream)
                # 生成放后台任务，接收循环保持可读，chat.cancel / ping 才能及时处理
                running_task = asyncio.create_task(_run_generation(stream, frame, user_id))
                running_task.add_done_callback(_on_generation_done)
                continue

            if frame_type == "chat.cancel":
                target = str(frame.get("id") or "")
                if not target or not chat_ws_hub.cancel_task(user_id, target):
                    await _send_error(
                        websocket, state, "bad_request", "无进行中的生成任务", target or None
                    )
                continue

            if frame_type == "session.resume":
                msg_id = str(frame.get("id") or "") or None
                session_id = frame.get("session_id")
                raw_last_seq = frame.get("last_seq")
                try:
                    last_seq = int(raw_last_seq or 0)
                except (TypeError, ValueError):
                    last_seq = 0
                stream = chat_ws_hub.find_resumable(
                    user_id, session_id=session_id, msg_id=msg_id
                )
                if stream is None:
                    await _send_error(
                        websocket, state, "session_not_found", "会话无可续接的生成", msg_id
                    )
                    continue
                await _start_forward(stream, from_seq=last_seq)
                await _send(
                    websocket,
                    state,
                    {
                        "type": "session.resumed",
                        "id": stream.msg_id,
                        "session_id": stream.session_id,
                        "from_seq": last_seq,
                        "finished": stream.finished,
                    },
                )
                continue

            await _send_error(websocket, state, "bad_request", f"未知帧类型: {frame_type}")
    except WebSocketDisconnect:
        pass
    finally:
        heartbeat.cancel()
        # 断线不取消生成：等服务端宽限期（chat_ws_hub.DETACH_GRACE_SECONDS）内重连续接
        await _stop_forward()
        chat_ws_hub.remove_connection(user_id, websocket)
