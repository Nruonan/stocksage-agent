"""DashScope-first LangChain model factory."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


DASHSCOPE_COMPATIBLE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    model: str
    api_key: str
    base_url: Optional[str]
    timeout: int
    temperature: float
    max_tokens: int


def resolve_llm_settings(
    *,
    temperature: float = 0.3,
    max_tokens: int = 4096,
) -> LLMSettings:
    """Resolve model settings with DashScope taking precedence."""
    dashscope_key = (os.getenv("DASHSCOPE_API_KEY") or "").strip()
    dashscope_model = (os.getenv("DASHSCOPE_MODEL") or "").strip()
    llm_model = (os.getenv("LLM_MODEL_ID") or "qwen-plus").strip()
    timeout = _int_env("LLM_TIMEOUT", 180)

    if dashscope_key:
        return LLMSettings(
            provider="dashscope",
            model=dashscope_model or llm_model or "qwen-plus",
            api_key=dashscope_key,
            base_url=None,
            timeout=max(timeout, 180),
            temperature=temperature,
            max_tokens=max_tokens,
        )

    provider = (os.getenv("LLM_PROVIDER") or "openai-compatible").strip().lower()
    api_key = (os.getenv("LLM_API_KEY") or "").strip()
    base_url = (os.getenv("LLM_BASE_URL") or DASHSCOPE_COMPATIBLE_BASE_URL).strip()

    if not api_key:
        raise RuntimeError("DASHSCOPE_API_KEY 或 LLM_API_KEY 未配置")

    return LLMSettings(
        provider=provider or "openai-compatible",
        model=llm_model or "qwen-plus",
        api_key=api_key,
        base_url=base_url,
        timeout=max(timeout, 180),
        temperature=temperature,
        max_tokens=max_tokens,
    )


def create_chat_model(
    *,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    streaming: bool = True,
):
    """Create a LangChain chat model for DashScope or OpenAI-compatible APIs."""
    settings = resolve_llm_settings(temperature=temperature, max_tokens=max_tokens)

    if settings.provider == "dashscope":
        from langchain_community.chat_models.tongyi import ChatTongyi
        from pydantic import SecretStr

        return ChatTongyi(
            model=settings.model,
            api_key=SecretStr(settings.api_key),
            streaming=streaming,
            model_kwargs={
                "temperature": settings.temperature,
                "max_tokens": settings.max_tokens,
            },
        )

    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.model,
        api_key=settings.api_key,
        base_url=settings.base_url,
        timeout=settings.timeout,
        temperature=settings.temperature,
        max_tokens=settings.max_tokens,
        streaming=streaming,
    )


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default

