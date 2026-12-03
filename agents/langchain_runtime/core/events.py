"""Runtime event mapping for NDJSON streaming."""

from __future__ import annotations

from typing import Any


_TRACE_TITLES = {
    "planner.decision": "识别意图",
    "policy.gate": "策略检查",
    "tool.result": "工具结果",
    "reflection.gap_recovery": "缺口补查",
    "tool_call_started": "工具开始",
    "tool_call_completed": "工具完成",
    "tool_call_failed": "工具失败",
    "tool_call_retried": "工具重试",
    "tool_call_fallback": "工具降级",
}

# 前端按 code 分级：可恢复类只提示不中断，硬失败才终止本轮
SOFT_ERROR_CODES = frozenset(
    {"tool_failed", "gap_incomplete", "budget_exhausted", "deep_degraded"}
)
HARD_ERROR_CODE = "agent_error"


def error_event(
    code: str,
    message: str,
    *,
    stage: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一 error 载荷。

    前端判定依赖 code 与 message：缺任一字段会被当成硬失败并丢弃真实原因。
    业务文件一律走本工厂，不要手写 error 字典。
    """
    if not code:
        raise ValueError("error code is required")
    if not message:
        raise ValueError("error message is required")
    event: dict[str, Any] = {"type": "error", "code": code, "message": message, "content": message}
    if stage:
        event["stage"] = stage
    if payload:
        event["payload"] = payload
    return event


def runtime_event(
    name: str,
    *,
    stage: str = "",
    content: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not name:
        raise ValueError("event name is required")
    if payload is not None and not isinstance(payload, dict):
        raise TypeError("payload must be a dict or None")

    return {
        "name": name,
        "stage": stage,
        "content": content,
        "payload": payload or {},
    }


def to_ndjson_event(event: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise TypeError("event must be a dict")

    name = event.get("name", "")
    stage = event.get("stage", "")
    content = event.get("content", "")
    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        raise TypeError("event payload must be a dict")

    if name == "synthesis.delta":
        return {"type": "delta", "content": content}
    if name == "synthesis.completed":
        return {**payload, "type": "telemetry", "stage": stage or "synthesis_completed"}
    if name == "evidence.normalized":
        # 证据折叠块：前端按 items 展示来源与时点
        return {
            "type": "evidence",
            "stage": stage,
            "items": payload.get("items") or [],
            "gaps": payload.get("gaps") or [],
        }
    if name in _TRACE_TITLES:
        return {
            "type": "trace",
            "stage": stage,
            "title": _trace_title(name),
            "content": content,
            "payload": payload,
        }
    if name == "runtime.stage.failed":
        return error_event(
            payload.get("code") or HARD_ERROR_CODE,
            content or payload.get("message") or "运行时阶段失败",
            stage=stage,
            payload=payload,
        )

    return {"type": "status", "stage": stage, "content": content}


def _trace_title(name: str) -> str:
    return _TRACE_TITLES.get(name, name)
