"""Budget guards for deep research (#21).

deadline 180s / 单用户日配额 10 次 / 并发 3。token 预算按字符近似估算
（分析师采集层为确定性代码，token 几乎只消耗在 Synthesizer 一次 LLM）。
超限行为：deadline 到点用已有证据出结论；配额耗尽直接拒绝。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from datetime import date

MAX_DEADLINE_SECONDS = 300
DEFAULT_DEADLINE_SECONDS = 180
MAX_CONCURRENCY = 3
DAILY_QUOTA_PER_USER = 10

_quota_lock = threading.Lock()
_daily_usage: dict[str, dict[str, int]] = defaultdict(dict)


def normalize_deadline(seconds: int | None) -> int:
    try:
        value = int(seconds or DEFAULT_DEADLINE_SECONDS)
    except (TypeError, ValueError):
        value = DEFAULT_DEADLINE_SECONDS
    return max(30, min(value, MAX_DEADLINE_SECONDS))


def check_quota(user_id: str) -> tuple[bool, int]:
    """返回 (allowed, remaining)。当日第 DAILY_QUOTA_PER_USER+1 次请求拒绝。"""
    today = date.today().isoformat()
    with _quota_lock:
        used = _daily_usage.get(user_id, {})
        count = used.get(today, 0)
        return count < DAILY_QUOTA_PER_USER, max(0, DAILY_QUOTA_PER_USER - count)


def record_usage(user_id: str) -> None:
    today = date.today().isoformat()
    with _quota_lock:
        usage = _daily_usage[user_id]
        usage[today] = usage.get(today, 0) + 1
        # 只保留当天计数，避免无限增长
        for key in [k for k in usage if k != today]:
            usage.pop(key, None)


class Deadline:
    """采集阶段硬时限：到点后 is_expired() 为真，编排层立即进入综合阶段。"""

    def __init__(self, seconds: int) -> None:
        self.seconds = normalize_deadline(seconds)
        self._start = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self._start

    def is_expired(self) -> bool:
        return self.elapsed() >= self.seconds

    def remaining(self) -> float:
        return max(0.0, self.seconds - self.elapsed())
