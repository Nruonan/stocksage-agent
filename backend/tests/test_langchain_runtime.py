import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def test_dashscope_settings_prefer_dashscope_env(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-key")
    monkeypatch.setenv("DASHSCOPE_MODEL", "qwen-plus")
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    from agents.langchain_runtime.llm_factory import resolve_llm_settings

    settings = resolve_llm_settings()

    assert settings.provider == "dashscope"
    assert settings.model == "qwen-plus"
    assert settings.api_key == "dashscope-key"


def test_dashscope_settings_fall_back_to_openai_compatible(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("LLM_MODEL_ID", "qwen-plus")
    monkeypatch.setenv("LLM_API_KEY", "compat-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")

    from agents.langchain_runtime.llm_factory import resolve_llm_settings

    settings = resolve_llm_settings()

    assert settings.provider == "openai-compatible"
    assert settings.model == "qwen-plus"
    assert settings.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"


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


class _Token:
    def __init__(self, text):
        self.text = text
        self.content = text


class _ToolMessage:
    def __init__(self, content):
        self.content = content
        self.content_blocks = [{"type": "text", "text": content}]
