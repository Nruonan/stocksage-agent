import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def test_dashscope_native_settings(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "dashscope-native")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-key")
    monkeypatch.setenv("DASHSCOPE_MODEL", "qwen-plus")
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    from agents.langchain_runtime.llm_factory import resolve_llm_settings

    settings = resolve_llm_settings()

    assert settings.provider == "dashscope-native"
    assert settings.model == "qwen-plus"
    assert settings.api_key == "dashscope-key"


def test_dashscope_compatible_settings(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "dashscope-compatible")
    monkeypatch.setenv("LLM_MODEL_ID", "qwen-plus")
    monkeypatch.setenv("LLM_API_KEY", "compat-key")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    from agents.langchain_runtime.llm_factory import resolve_llm_settings

    settings = resolve_llm_settings()

    assert settings.provider == "dashscope-compatible"
    assert settings.model == "qwen-plus"
    assert settings.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"


def test_openai_compatible_settings(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("LLM_MODEL_ID", "qwen-plus")
    monkeypatch.setenv("LLM_API_KEY", "compat-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")

    from agents.langchain_runtime.llm_factory import resolve_llm_settings

    settings = resolve_llm_settings()

    assert settings.provider == "openai-compatible"
    assert settings.base_url == "https://example.test/v1"


def test_event_adapter_maps_model_and_tool_events():
    from agents.langchain_runtime.event_adapter import chunk_to_events

    events = []
    events.extend(chunk_to_events({"type": "messages", "data": [_Token("模型输出"), {}]}))
    events.extend(
        chunk_to_events(
            {
                "type": "updates",
                "data": {
                    "tools": {"messages": [_ToolMessage("工具结果")]},
                },
            }
        )
    )

    assert events[0] == {"type": "delta", "content": "模型输出"}
    assert events[1]["type"] == "status"
    assert "工具" in events[1]["content"]


def test_mx_data_tool_requires_query():
    from agents.langchain_runtime.tools.mx_data import mx_data_query

    assert "不能为空" in mx_data_query("")


def test_coordinator_merge_falls_back_when_stream_is_empty(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.2,
        max_tokens=1400,
    )
    calls = []

    class StreamingModel:
        def stream(self, messages):
            yield _Token("")
            yield _Token("")

    class InvokeModel:
        def invoke(self, messages):
            return _Token("fallback answer")

    def fake_create_chat_model(*, streaming=True, settings=None, **kwargs):
        calls.append(streaming)
        return StreamingModel() if streaming else InvokeModel()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", fake_create_chat_model)

    events = list(
        coordinator._stream_aggregated_response(
            "请整合",
            {"data": "data text", "sentiment": "sentiment text"},
            ["data", "sentiment"],
            "600519",
            "贵州茅台",
        )
    )

    assert calls == [True, False]
    assert {"type": "delta", "content": "fallback answer"} in events


def test_coordinator_merge_uses_agent_results_when_model_returns_no_text(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.2,
        max_tokens=1400,
    )

    class EmptyStreamingModel:
        def stream(self, messages):
            yield _Token("")

    class EmptyInvokeModel:
        def invoke(self, messages):
            return _Token("")

    def fake_create_chat_model(*, streaming=True, settings=None, **kwargs):
        return EmptyStreamingModel() if streaming else EmptyInvokeModel()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", fake_create_chat_model)

    events = list(
        coordinator._stream_aggregated_response(
            "请整合",
            {
                "data": "data text",
                "sentiment": "sentiment text",
                "advisor": "advisor text",
            },
            ["data", "sentiment", "advisor"],
            "600519",
            "贵州茅台",
        )
    )
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")

    assert "data text" in text
    assert "sentiment text" in text
    assert "advisor text" in text


class _Token:
    def __init__(self, text):
        self.text = text
        self.content = text


class _ToolMessage:
    def __init__(self, content):
        self.content = content
        self.content_blocks = [{"type": "text", "text": content}]
