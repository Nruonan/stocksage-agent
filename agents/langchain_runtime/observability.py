"""Observability helpers for LangChain model calls."""

from __future__ import annotations

import time
from typing import Any

from .llm_factory import LLMSettings


def start_timer() -> float:
    return time.perf_counter()


def llm_start_event(operation: str, settings: LLMSettings) -> dict:
    return {
        "type": "telemetry",
        "stage": "llm_start",
        "operation": operation,
        "provider": settings.provider,
        "model": settings.model,
        "base_url": settings.base_url,
    }


def llm_done_event(operation: str, settings: LLMSettings, started_at: float, result: Any = None) -> dict:
    metadata = _response_metadata(result)
    event = {
        "type": "telemetry",
        "stage": "llm_done",
        "operation": operation,
        "provider": settings.provider,
        "model": settings.model,
        "duration_ms": int((time.perf_counter() - started_at) * 1000),
    }
    finish_reason = metadata.get("finish_reason")
    if finish_reason:
        event["finish_reason"] = finish_reason
    usage = metadata.get("token_usage") or metadata.get("usage")
    if usage:
        event["usage"] = usage
    return event


def llm_error_event(operation: str, settings: LLMSettings | None, exc: Exception, started_at: float | None = None) -> dict:
    detail = classify_llm_error(exc)
    event = {
        "type": "error",
        # 软失败：调用方通常会紧跟一条降级正文，前端不应提前终结本轮
        "code": "llm_failed",
        "category": detail["category"],
        "content": detail["message"],
        "message": detail["message"],
        "raw_error": str(exc),
        "operation": operation,
    }
    if settings is not None:
        event["provider"] = settings.provider
        event["model"] = settings.model
    if started_at is not None:
        event["duration_ms"] = int((time.perf_counter() - started_at) * 1000)
    return event


def classify_llm_error(exc: Exception) -> dict:
    text = str(exc)
    lowered = text.lower()
    if "401" in text or "invalidapikey" in lowered or "invalid api-key" in lowered:
        return {
            "category": "llm_auth",
            "message": "大模型鉴权失败：请检查 LLM_PROVIDER、模型、base_url 与 API key 是否属于同一平台。",
        }
    if "429" in text or "rate limit" in lowered or "quota" in lowered:
        return {
            "category": "llm_rate_limit",
            "message": "大模型调用触发限流或额度不足，请稍后重试或更换可用额度。",
        }
    if "timeout" in lowered or "timed out" in lowered:
        return {
            "category": "llm_timeout",
            "message": "大模型调用超时，请稍后重试或调大 LLM_TIMEOUT。",
        }
    return {
        "category": "llm_error",
        "message": f"大模型调用失败: {text}",
    }


def _response_metadata(result: Any) -> dict:
    if result is None:
        return {}
    metadata = getattr(result, "response_metadata", None)
    if isinstance(metadata, dict):
        return metadata
    if isinstance(result, dict):
        messages = result.get("messages") or []
        if messages:
            return _response_metadata(messages[-1])
    return {}
