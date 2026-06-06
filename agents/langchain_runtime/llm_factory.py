"""LangChain model factory with explicit provider selection."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


DASHSCOPE_COMPATIBLE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
SUPPORTED_PROVIDERS = {"dashscope-native", "dashscope-compatible", "openai-compatible"}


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
    """Resolve model settings from explicit provider configuration."""
    provider = (os.getenv("LLM_PROVIDER") or "dashscope-compatible").strip().lower()
    if provider == "dashscope":
        provider = "dashscope-native"
    if provider not in SUPPORTED_PROVIDERS:
        raise RuntimeError(
            f"LLM_PROVIDER={provider!r} 不支持，可选: {', '.join(sorted(SUPPORTED_PROVIDERS))}"
        )

    dashscope_key = (os.getenv("DASHSCOPE_API_KEY") or "").strip()
    dashscope_model = (os.getenv("DASHSCOPE_MODEL") or "").strip()
    llm_model = (os.getenv("LLM_MODEL_ID") or "").strip()
    timeout = _int_env("LLM_TIMEOUT", 180)

    if provider == "dashscope-native":
        if _is_missing_or_placeholder(dashscope_key):
            raise RuntimeError("LLM_PROVIDER=dashscope-native 需要配置有效的 DASHSCOPE_API_KEY")
        return LLMSettings(
            provider=provider,
            model=dashscope_model or llm_model or "qwen-plus",
            api_key=dashscope_key,
            base_url=None,
            timeout=max(timeout, 180),
            temperature=temperature,
            max_tokens=max_tokens,
        )

    api_key = (os.getenv("LLM_API_KEY") or "").strip()
    base_url = (os.getenv("LLM_BASE_URL") or "").strip()

    if provider == "dashscope-compatible":
        api_key = api_key or dashscope_key
        base_url = base_url or DASHSCOPE_COMPATIBLE_BASE_URL
        llm_model = llm_model or dashscope_model or "qwen-plus"

    if _is_missing_or_placeholder(api_key):
        key_name = "LLM_API_KEY 或 DASHSCOPE_API_KEY" if provider == "dashscope-compatible" else "LLM_API_KEY"
        raise RuntimeError(f"LLM_PROVIDER={provider} 需要配置有效的 {key_name}")
    if not base_url:
        raise RuntimeError(f"LLM_PROVIDER={provider} 需要配置 LLM_BASE_URL")

    return LLMSettings(
        provider=provider,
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
    settings: LLMSettings | None = None,
    extra_body: dict | None = None,
):
    """Create a LangChain chat model for DashScope or OpenAI-compatible APIs."""
    settings = settings or resolve_llm_settings(temperature=temperature, max_tokens=max_tokens)

    if settings.provider == "dashscope-native":
        from langchain_community.chat_models.tongyi import ChatTongyi
        from pydantic import SecretStr

        model_kwargs = {
            "temperature": settings.temperature,
            "max_tokens": settings.max_tokens,
        }
        if extra_body:
            model_kwargs.update(extra_body)

        return ChatTongyi(
            model=settings.model,
            api_key=SecretStr(settings.api_key),
            streaming=streaming,
            model_kwargs=model_kwargs,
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
        extra_body=extra_body,
    )


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _is_missing_or_placeholder(value: str) -> bool:
    raw = (value or "").strip()
    if not raw:
        return True
    lowered = raw.lower()
    return lowered.startswith("your-") or lowered.endswith("-here")
