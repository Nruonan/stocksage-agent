"""Redis 二级缓存（L2）。

设计约束：
- ``CACHE_BACKEND=memory`` 时不启用，所有方法返回空结果，调用方行为与纯进程内缓存一致；
- Redis 任何异常（连不上、超时、反序列化失败）都只记 warning 并降级，**不向上抛**——
  缓存故障必须比缓存失效更轻，不能把请求拖垮；
- socket 超时取 0.2s，宁可放弃缓存也不让请求等 Redis；
- 值用 JSON 序列化（现有数据均为 ``list[dict]``），超过阈值时 zlib 压缩，key 加 ``:z`` 后缀。
"""

from __future__ import annotations

import json
import logging
import threading
import zlib
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

_COMPRESS_SUFFIX = ":z"


class RedisCache:
    """键值缓存，只暴露取/存/删/抢锁四个动作。"""

    def __init__(self) -> None:
        self._client = None
        self._lock = threading.Lock()
        self._broken = False

    def _conn(self):
        """惰性建连；首次失败后标记 broken，避免每次请求都重试建连。"""
        if self._broken:
            return None
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is not None or self._broken:
                return self._client
            try:
                import redis

                self._client = redis.Redis(
                    host=settings.REDIS_HOST,
                    port=settings.REDIS_PORT,
                    db=settings.REDIS_DB,
                    password=settings.REDIS_PASSWORD or None,
                    socket_timeout=0.2,
                    socket_connect_timeout=0.2,
                    decode_responses=False,
                )
                self._client.ping()
                logger.info(
                    "Redis L2 缓存已启用：%s:%s/%s",
                    settings.REDIS_HOST,
                    settings.REDIS_PORT,
                    settings.REDIS_DB,
                )
            except Exception as exc:
                logger.warning("Redis 不可用，缓存降级为仅进程内：%s", exc)
                self._client = None
                self._broken = True
            return self._client

    def _key(self, key: str) -> str:
        return f"{settings.CACHE_KEY_PREFIX}:{key}"

    def get(self, key: str) -> Optional[Any]:
        client = self._conn()
        if client is None:
            return None
        try:
            raw = client.get(self._key(key))
            if raw is None:
                return None
            if raw[:1] == b"\x78":  # zlib 头，与 _encode 的压缩分支对应
                raw = zlib.decompress(raw)
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            logger.warning("Redis 读取失败（%s）：%s", key, exc)
            return None

    def set(self, key: str, payload: Any, ttl: float) -> None:
        if ttl <= 0:
            return
        client = self._conn()
        if client is None:
            return
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(data) >= settings.CACHE_COMPRESS_THRESHOLD:
                data = zlib.compress(data)
            client.setex(self._key(key), int(ttl), data)
        except Exception as exc:
            logger.warning("Redis 写入失败（%s）：%s", key, exc)

    def delete(self, key: str) -> None:
        client = self._conn()
        if client is None:
            return
        try:
            client.delete(self._key(key))
        except Exception as exc:
            logger.warning("Redis 删除失败（%s）：%s", key, exc)

    def try_lock(self, key: str, ttl: float) -> bool:
        """SET NX EX：抢到返回 True。用于多进程部署时避免缓存击穿。"""
        client = self._conn()
        if client is None:
            return False
        try:
            return bool(client.set(self._key(f"lock:{key}"), b"1", nx=True, ex=int(ttl)))
        except Exception as exc:
            logger.warning("Redis 抢锁失败（%s）：%s", key, exc)
            return False

    def release_lock(self, key: str) -> None:
        self.delete(f"lock:{key}")


_singleton: Optional[RedisCache] = None


def get_redis_cache() -> Optional[RedisCache]:
    """``CACHE_BACKEND`` 非 redis 时返回 None，调用方据此跳过 L2。"""
    global _singleton
    if settings.CACHE_BACKEND != "redis":
        return None
    if _singleton is None:
        _singleton = RedisCache()
    return _singleton
