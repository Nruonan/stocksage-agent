import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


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


def test_mx_data_query_requires_query():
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


def test_chat_stream_loads_database_context_and_saves_chat(monkeypatch):
    from app.services import chat_service, history_service, record_service
    import agents.agent_system as agent_system

    captured = {}
    saved = []
    record_calls = []

    async def fake_context(**kwargs):
        captured["context_kwargs"] = kwargs
        return [{"role": "system", "content": "历史上下文: 最近保存的分析"}]

    async def fake_save(**kwargs):
        saved.append(kwargs)
        return {"success": True, "id": 101}

    async def fake_session(**kwargs):
        record_calls.append(("session", kwargs))
        return {
            "success": True,
            "session": {
                "id": 202,
                "title": kwargs["title_seed"],
                "stock_code": kwargs["stock_code"],
                "stock_name": kwargs["stock_name"],
            },
        }

    async def fake_conversation_context(**kwargs):
        captured["conversation_context_kwargs"] = kwargs
        return [{"role": "assistant", "content": "上一轮助手回答"}]

    async def fake_message(**kwargs):
        record_calls.append(("message", kwargs))
        return {"success": True, "message": {"id": len(record_calls)}}

    class FakeAgentSystem:
        def chat_stream(self, text, history):
            captured["text"] = text
            captured["history"] = history
            yield {"type": "thinking", "content": "thinking"}
            yield {"type": "delta", "content": "助手回答"}
            yield {"type": "summary", "content": "补充总结"}
            yield {"type": "done"}

    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_context, raising=False)
    monkeypatch.setattr(history_service, "save_analysis", fake_save)
    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_conversation_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_message)
    monkeypatch.setattr(agent_system, "get_agent_system", lambda: FakeAgentSystem())

    events = list(
        chat_service.iter_chat_stream_events(
            "用户问题",
            stock_code="600519",
            stock_name="贵州茅台",
            history=[{"role": "user", "content": "前端历史"}],
        )
    )

    assert events[-1] == {"type": "done"}
    assert events[0] == {
        "type": "meta",
        "session_id": 202,
        "stock_code": "600519",
        "stock_name": "贵州茅台",
    }
    assert captured["text"] == "[股票: 贵州茅台(600519)] 用户问题"
    assert captured["history"] == [
        {"role": "user", "content": "前端历史"},
        {"role": "assistant", "content": "上一轮助手回答"},
        {"role": "system", "content": "历史上下文: 最近保存的分析"},
    ]
    assert captured["conversation_context_kwargs"] == {"user_id": "default", "session_id": 202}
    assert captured["context_kwargs"]["stock_code"] == "600519"
    assert record_calls == [
        (
            "session",
            {
                "user_id": "default",
                "stock_code": "600519",
                "stock_name": "贵州茅台",
                "title_seed": "用户问题",
                "session_id": None,
            },
        ),
        (
            "message",
            {
                "session_id": 202,
                "user_id": "default",
                "role": "user",
                "content": "用户问题",
                "stock_code": "600519",
                "stock_name": "贵州茅台",
            },
        ),
        (
            "message",
            {
                "session_id": 202,
                "user_id": "default",
                "role": "assistant",
                "content": "助手回答",
                "stock_code": "600519",
                "stock_name": "贵州茅台",
            },
        ),
    ]
    assert saved == [
        {
            "analysis_type": "chat",
            "content": "## 用户问题\n用户问题\n\n## 助手回答\n助手回答\n\n**总结**: 补充总结",
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "title": "贵州茅台 AI 对话",
        }
    ]


def test_buffett_stream_saves_report_to_history(monkeypatch):
    from app.services import buffett_service, history_service, record_service
    import agents.advisor_agent as advisor_agent

    saved = []
    record_calls = []

    async def fake_save(**kwargs):
        saved.append(kwargs)
        return {"success": True, "id": 202}

    async def fake_run(**kwargs):
        record_calls.append(("run", kwargs))
        return {"success": True, "run": {"id": 303}}

    async def fake_event(**kwargs):
        record_calls.append(("event", kwargs))
        return {"success": True, "event": {"id": len(record_calls)}}

    async def fake_artifact(**kwargs):
        record_calls.append(("artifact", kwargs))
        return {"success": True, "artifact": {"id": 404}}

    async def fake_finish(**kwargs):
        record_calls.append(("finish", kwargs))
        return {"success": True, "run": {"id": kwargs["run_id"], "status": kwargs["status"]}}

    def fake_stream(stock_code="", stock_name=""):
        yield {"type": "delta", "content": "巴菲特报告正文"}

    monkeypatch.setattr(
        buffett_service,
        "prepare_buffett_ai_messages",
        lambda stock_code, stock_name="": {"ok": True, "name": stock_name or stock_code},
    )
    monkeypatch.setattr(advisor_agent, "evaluate_buffett_stream", fake_stream)
    monkeypatch.setattr(history_service, "save_analysis", fake_save)
    monkeypatch.setattr(record_service, "create_analysis_run", fake_run)
    monkeypatch.setattr(record_service, "save_analysis_event", fake_event)
    monkeypatch.setattr(record_service, "save_analysis_artifact", fake_artifact)
    monkeypatch.setattr(record_service, "finish_analysis_run", fake_finish)

    events = list(buffett_service.iter_buffett_ai_report_events("600519", "贵州茅台"))

    assert events[-1] == {"type": "done"}
    assert events[0] == {
        "type": "meta",
        "run_id": 303,
        "analysis_type": "buffett",
        "stock_code": "600519",
        "stock_name": "贵州茅台",
    }
    assert [name for name, _ in record_calls] == ["run", "event", "artifact", "event", "finish"]
    assert record_calls[0][1]["analysis_type"] == "buffett"
    assert record_calls[1][1]["event"]["type"] == "meta"
    assert record_calls[2][1] == {
        "run_id": 303,
        "title": "贵州茅台 巴菲特评估",
        "content": "巴菲特报告正文",
    }
    assert record_calls[3][1]["event"]["type"] == "done"
    assert record_calls[-1][1] == {"run_id": 303, "status": "succeeded", "error_message": None}
    assert saved == [
        {
            "analysis_type": "buffett",
            "content": "巴菲特报告正文",
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "title": "贵州茅台 巴菲特评估",
        }
    ]


def test_buffett_sync_report_uses_langchain_chat_model(monkeypatch):
    from app.services import buffett_service

    captured = {}

    class FakeMessage:
        content = "同步巴菲特报告正文"

    class FakeChatModel:
        def invoke(self, messages):
            captured["messages"] = messages
            return FakeMessage()

    monkeypatch.setattr(
        buffett_service,
        "prepare_buffett_ai_messages",
        lambda stock_code, stock_name="": {
            "ok": True,
            "messages": [{"role": "user", "content": f"{stock_name}:{stock_code}"}],
            "name": stock_name or stock_code,
        },
    )
    monkeypatch.setattr(
        buffett_service,
        "create_chat_model",
        lambda **kwargs: captured.update({"kwargs": kwargs}) or FakeChatModel(),
        raising=False,
    )

    result = buffett_service.generate_buffett_ai_report("600519", "贵州茅台")

    assert result == {"success": True, "report_markdown": "同步巴菲特报告正文", "error": None}
    assert captured["messages"] == [{"role": "user", "content": "贵州茅台:600519"}]
    assert captured["kwargs"] == {"streaming": False, "temperature": 0.35, "max_tokens": 6144}


def test_agent_history_save_failure_is_logged(monkeypatch, caplog):
    from app.api import agent_api
    from app.services import history_service

    async def fake_save(**kwargs):
        return {"success": False, "error": "db failed"}

    monkeypatch.setattr(history_service, "save_analysis", fake_save)

    agent_api._save_to_history("sentiment", "正文", "600519", "贵州茅台", "标题")

    assert "保存分析历史失败" in caplog.text
    assert "db failed" in caplog.text


def test_agent_stream_skips_delta_events_when_persisting(monkeypatch):
    from app.api import agent_api
    from app.services import history_service, record_service
    import agents.agent_system as agent_system

    record_calls = []
    saved_history = []

    async def fake_run(**kwargs):
        record_calls.append(("run", kwargs))
        return {"success": True, "run": {"id": 505}}

    async def fake_event(**kwargs):
        record_calls.append(("event", kwargs))
        return {"success": True, "event": {"id": len(record_calls)}}

    async def fake_artifact(**kwargs):
        record_calls.append(("artifact", kwargs))
        return {"success": True, "artifact": {"id": 606}}

    async def fake_finish(**kwargs):
        record_calls.append(("finish", kwargs))
        return {"success": True, "run": {"id": kwargs["run_id"], "status": kwargs["status"]}}

    async def fake_save_history(**kwargs):
        saved_history.append(kwargs)
        return {"success": True, "id": 707}

    class FakeAgentSystem:
        def analyze_sentiment_stream(self, stock_code, stock_name):
            yield {"type": "status", "content": "开始舆情分析"}
            yield {"type": "delta", "content": "正文片段一"}
            yield {"type": "delta", "content": "正文片段二"}
            yield {"type": "summary", "content": "摘要"}

    monkeypatch.setattr(agent_system, "get_agent_system", lambda: FakeAgentSystem())
    monkeypatch.setattr(record_service, "create_analysis_run", fake_run)
    monkeypatch.setattr(record_service, "save_analysis_event", fake_event)
    monkeypatch.setattr(record_service, "save_analysis_artifact", fake_artifact)
    monkeypatch.setattr(record_service, "finish_analysis_run", fake_finish)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_history)

    lines = list(agent_api.iter_sentiment_analysis_ndjson("600519", "贵州茅台"))

    assert lines
    assert [name for name, _ in record_calls] == ["run", "event", "event", "event", "artifact", "finish"]
    assert [call[1]["event"]["type"] for call in record_calls if call[0] == "event"] == [
        "meta",
        "status",
        "summary",
    ]
    assert record_calls[-2][1]["content"] == "正文片段一正文片段二"
    assert saved_history[0]["content"] == "正文片段一正文片段二"


def test_record_service_persists_only_key_analysis_events():
    from app.services import record_service

    assert record_service.should_persist_analysis_event({"type": "meta"})
    assert record_service.should_persist_analysis_event({"type": "status"})
    assert record_service.should_persist_analysis_event({"type": "thinking"})
    assert record_service.should_persist_analysis_event({"type": "summary"})
    assert record_service.should_persist_analysis_event({"type": "error"})
    assert record_service.should_persist_analysis_event({"type": "done"})
    assert not record_service.should_persist_analysis_event({"type": "delta", "content": "正文片段"})
    assert not record_service.should_persist_analysis_event({"type": "message", "content": "普通消息"})
    assert not record_service.should_persist_analysis_event("普通消息")


def test_record_service_uses_database_clock_for_updated_timestamps(monkeypatch):
    from app.services import record_service

    sentinel = object()
    fake_session_row = _FakeConversationSession()
    fake_run = _FakeAnalysisRun()

    class FakeFunc:
        @staticmethod
        def now():
            return sentinel

    class FakeDb:
        def add(self, value):
            self.added = value

        async def get(self, model, key):
            if model.__name__ == "ConversationSession":
                return fake_session_row
            if model.__name__ == "AnalysisRun":
                return fake_run
            return None

        async def commit(self):
            return None

        async def refresh(self, value):
            if value is fake_run:
                value.id = 1
            return None

    monkeypatch.setattr(record_service, "func", FakeFunc, raising=False)
    monkeypatch.setattr(record_service, "async_session_factory", lambda: _AsyncContext(FakeDb()))

    import asyncio

    asyncio.run(
        record_service.save_conversation_message(
            session_id=1,
            user_id="default",
            role="user",
            content="hello",
        )
    )
    asyncio.run(record_service.finish_analysis_run(run_id=1, status="succeeded"))

    assert fake_session_row.updated_at is sentinel
    assert fake_run.finished_at is sentinel


class _Token:
    def __init__(self, text):
        self.text = text
        self.content = text


class _ToolMessage:
    def __init__(self, content):
        self.content = content
        self.content_blocks = [{"type": "text", "text": content}]


class _AsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeConversationSession:
    updated_at = None


class _FakeAnalysisRun:
    id = 1
    status = None
    error_message = None
    finished_at = None

    def to_dict(self):
        return {
            "id": self.id,
            "status": self.status,
            "error_message": self.error_message,
            "finished_at": self.finished_at,
        }
