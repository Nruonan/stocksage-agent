"""WebSocket 聊天连接中心 — 生成流缓冲、取消、断线续接与服务端主动推送。

设计见 docs/WebSocket流式对话设计.md 第五节：
- 每轮生成的事件按 `msg_id` 缓冲在内存，并带自增 `seq`，客户端重连后按 `last_seq` 续传；
- 生成与连接解耦：连接断开不立即取消生成，留出宽限期等客户端重连，超时才取消；
- 不引入 Redis，单进程内存足够，exe 打包场景同样可用。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from fastapi import WebSocket

logger = logging.getLogger(__name__)

# 生成结束后流的保留时长：客户端重连时仍可拿到尾部事件与 chat.done
STREAM_TTL_SECONDS = 300.0
# 断线后无订阅者的宽限期，超时直接取消生成，避免 LLM 空跑
DETACH_GRACE_SECONDS = 20.0
# 单条流的缓冲上限（防止长回答无限增长；超出后丢最早的事件）
MAX_BUFFERED_EVENTS = 4000
# 单用户保留的已结束流数量上限
MAX_FINISHED_STREAMS_PER_USER = 4

# 订阅者队列的统一结束哨兵
STREAM_DONE = object()


@dataclass
class GenerationStream:
    """一轮生成的输出流：事件缓冲 + 订阅者队列。"""

    user_id: str
    msg_id: str
    session_id: int | None = None
    buffer: list[dict] = field(default_factory=list)
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    seq: int = 0
    finished: bool = False
    finished_at: float = 0.0
    detach_handle: asyncio.TimerHandle | None = None


_streams: dict[tuple[str, str], GenerationStream] = {}
# user_id -> 活跃连接集合（服务端主动推送用）
_user_connections: dict[str, set[WebSocket]] = {}


def open_stream(user_id: str, msg_id: str, session_id: int | None = None) -> GenerationStream:
    """登记一条新的生成流。"""
    stream = GenerationStream(user_id=user_id, msg_id=msg_id, session_id=session_id)
    _streams[(user_id, msg_id)] = stream
    return stream


def publish(stream: GenerationStream, event: dict) -> None:
    """向流中追加事件并广播给所有订阅者（同一事件循环内原子执行）。"""
    stream.seq += 1
    payload = {**event, "seq": stream.seq}
    stream.buffer.append(payload)
    if len(stream.buffer) > MAX_BUFFERED_EVENTS:
        del stream.buffer[: len(stream.buffer) - MAX_BUFFERED_EVENTS]
    for queue in list(stream.subscribers):
        queue.put_nowait(payload)


def attach(stream: GenerationStream, from_seq: int = 0) -> asyncio.Queue:
    """订阅流：返回已装好 `seq > from_seq` 历史事件的队列。"""
    _cancel_detach(stream)
    queue: asyncio.Queue = asyncio.Queue()
    for event in stream.buffer:
        if event.get("seq", 0) > from_seq:
            queue.put_nowait(event)
    if stream.finished:
        queue.put_nowait(STREAM_DONE)
    else:
        stream.subscribers.append(queue)
    return queue


def detach(stream: GenerationStream, queue: asyncio.Queue | None = None) -> None:
    """取消订阅；无订阅者时启动宽限期计时。"""
    if queue is not None and queue in stream.subscribers:
        stream.subscribers.remove(queue)
    if stream.finished or stream.subscribers:
        return
    _cancel_detach(stream)
    loop = asyncio.get_running_loop()
    stream.detach_handle = loop.call_later(DETACH_GRACE_SECONDS, _cancel_after_detach, stream)


def _cancel_after_detach(stream: GenerationStream) -> None:
    stream.detach_handle = None
    if stream.finished or stream.subscribers:
        return
    logger.info("WS 流无订阅者超过宽限期，取消生成: user=%s msg=%s", stream.user_id, stream.msg_id)
    stream.cancel.set()


def _cancel_detach(stream: GenerationStream) -> None:
    if stream.detach_handle is not None:
        stream.detach_handle.cancel()
        stream.detach_handle = None


def finish_stream(stream: GenerationStream) -> None:
    """生成结束：通知订阅者收尾，并保留缓冲以便重连回放。"""
    if stream.finished:
        return
    stream.finished = True
    stream.finished_at = time.monotonic()
    _cancel_detach(stream)
    for queue in list(stream.subscribers):
        queue.put_nowait(STREAM_DONE)
    stream.subscribers.clear()
    _prune_finished(stream.user_id)


def cancel_task(user_id: str, msg_id: str) -> bool:
    """请求取消生成任务；任务不存在或已结束返回 False。"""
    stream = _streams.get((user_id, msg_id))
    if stream is None or stream.finished:
        return False
    stream.cancel.set()
    return True



def find_resumable(
    user_id: str,
    session_id: int | None = None,
    msg_id: str | None = None,
) -> GenerationStream | None:
    """查找可续接的流：优先指定 msg_id，否则取该会话最近一条。"""
    _prune_finished(user_id)
    if msg_id:
        stream = _streams.get((user_id, msg_id))
        if stream is not None and _is_resumable(stream):
            return stream
        return None
    if session_id is None:
        return None
    candidates = [
        stream
        for (owner, _), stream in _streams.items()
        if owner == user_id and stream.session_id == session_id and _is_resumable(stream)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (not item.finished, item.seq))


def _is_resumable(stream: GenerationStream) -> bool:
    if not stream.finished:
        return True
    return time.monotonic() - stream.finished_at <= STREAM_TTL_SECONDS


def _prune_finished(user_id: str) -> None:
    now = time.monotonic()
    finished = [
        (key, stream)
        for key, stream in _streams.items()
        if key[0] == user_id and stream.finished
    ]
    expired = [key for key, stream in finished if now - stream.finished_at > STREAM_TTL_SECONDS]
    for key in expired:
        _streams.pop(key, None)
    remaining = sorted(
        ((key, stream) for key, stream in finished if key not in expired),
        key=lambda item: item[1].finished_at,
    )
    for key, _stream in remaining[: max(0, len(remaining) - MAX_FINISHED_STREAMS_PER_USER)]:
        _streams.pop(key, None)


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
