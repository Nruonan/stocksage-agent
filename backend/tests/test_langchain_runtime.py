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


def test_tavily_search_query_formats_results(monkeypatch):
    from datetime import date

    from agents.langchain_runtime.tools import tavily_search

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "answer": "AI算力需求仍然较强。",
                "results": [
                    {
                        "title": "光模块行业跟踪",
                        "url": "https://example.test/news/1",
                        "content": "800G光模块订单增长。",
                        "score": 0.91,
                    }
                ],
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(tavily_search.httpx, "post", fake_post)
    monkeypatch.setattr(tavily_search, "_today_shanghai", lambda: date(2026, 6, 6), raising=False)

    text = tavily_search.tavily_search_query("半导体 光模块 通信 最新景气度")

    assert captured["url"] == "https://api.tavily.com/search"
    assert captured["headers"]["Authorization"] == "Bearer tvly-test"
    assert "半导体 光模块 通信 最新景气度" in captured["json"]["query"]
    assert "2026" in captured["json"]["query"]
    assert captured["json"]["time_range"] == "month"
    assert captured["json"]["include_answer"] is True
    assert "当前日期: 2026-06-06" in text
    assert "AI算力需求仍然较强" in text
    assert "光模块行业跟踪" in text
    assert "https://example.test/news/1" in text


def test_tavily_search_query_marks_stale_results(monkeypatch):
    from datetime import date

    from agents.langchain_runtime.tools import tavily_search

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {
                        "title": "旧行业资料",
                        "url": "https://example.test/old",
                        "content": "2024 年行业回顾。",
                        "published_date": "2024-05-01",
                    },
                    {
                        "title": "近期行业资料",
                        "url": "https://example.test/new",
                        "content": "2026 年 6 月行业更新。",
                        "published_date": "2026-06-05",
                    },
                ],
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["json"] = json
        return FakeResponse()

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(tavily_search.httpx, "post", fake_post)

    text = tavily_search.tavily_search_query("今天光模块行业景气度", current_date=date(2026, 6, 6))

    assert captured["json"]["time_range"] == "day"
    assert "发布时间: 2024-05-01（可能滞后）" in text
    assert "发布时间: 2026-06-05" in text


def test_current_time_tool_returns_shanghai_context(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from agents.langchain_runtime.tools import current_time

    fixed = datetime(2026, 6, 6, 15, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(current_time, "_now_shanghai", lambda: fixed)

    text = current_time.current_time_query()

    assert "Asia/Shanghai: 2026-06-06 15:30:00 CST+0800" in text
    assert "UTC: 2026-06-06 07:30:00 UTC+0000" in text
    assert "当前日期: 2026-06-06" in text


def test_general_chat_planner_uses_semantic_json_for_synonyms(monkeypatch):
    import json

    from agents.langchain_runtime.general_chat import planner

    captured = {}

    class FakeModel:
        def invoke(self, messages):
            captured["messages"] = messages
            return _Token(
                json.dumps(
                    {
                        "needs_current_time": True,
                        "needs_web_search": True,
                        "needs_stock_resolution": True,
                        "needs_market_data": True,
                        "needs_financial_data": True,
                        "needs_sentiment": True,
                        "needs_advisor": True,
                        "needs_buffett": False,
                        "stock_mentions": ["贵州茅台"],
                        "stock_codes": [],
                        "topic_type": "stock_investment_judgement",
                        "missing_fields": ["stock_code"],
                        "confidence": 0.88,
                        "reason": "上车属于投资判断，需要补代码并获取证据。",
                    },
                    ensure_ascii=False,
                )
            )

    monkeypatch.setattr(planner, "resolve_llm_settings", lambda **kwargs: object())
    monkeypatch.setattr(planner, "create_chat_model", lambda **kwargs: FakeModel())

    decision = planner.plan_general_chat("贵州茅台还能上车吗", [], selected_tools=[])

    assert decision.needs_advisor is True
    assert decision.needs_stock_resolution is True
    assert decision.needs_market_data is True
    assert decision.stock_mentions == ["贵州茅台"]
    assert "上车" in captured["messages"][-1]["content"]


def test_general_chat_tool_plan_resolves_name_and_blocks_unselected_buffett():
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan

    decision = PlannerDecision(
        needs_current_time=True,
        needs_web_search=True,
        needs_stock_resolution=True,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=True,
        needs_advisor=True,
        needs_buffett=True,
        stock_mentions=["贵州茅台"],
        stock_codes=[],
        topic_type="stock_investment_judgement",
        confidence=0.9,
    )

    result = build_tool_plan(decision, selected_tools=[])
    tool_names = [step.tool for step in result.steps]

    assert result.entities[0].code == "600519"
    assert "stock_resolver" in tool_names
    assert "current_time" in tool_names
    assert "mx_data" in tool_names
    assert "mx_search" in tool_names
    assert "tavily_search" in tool_names
    assert "advisor" in tool_names
    assert "buffett" not in tool_names
    assert any("未显式启用" in gap for gap in result.gaps)


def test_general_chat_resolver_extracts_unique_stock_candidate():
    from agents.langchain_runtime.general_chat.entity_resolution import (
        CandidateStock,
        resolve_stock_candidates,
    )
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        needs_stock_resolution=True,
        needs_market_data=True,
        stock_mentions=["长电"],
        topic_type="stock_investment_judgement",
        confidence=0.8,
    )

    result = resolve_stock_candidates(
        "长电这个股票怎样",
        decision,
        candidate_lookup=lambda mention: [
            CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.92, source="fixture")
        ],
    )

    assert result.needs_clarification is False
    assert [(item.code, item.name) for item in result.entities] == [("600584", "长电科技")]


def test_general_chat_resolver_requires_clarification_for_ambiguous_candidates():
    from agents.langchain_runtime.general_chat.entity_resolution import (
        CandidateStock,
        resolve_stock_candidates,
    )
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        needs_stock_resolution=True,
        needs_market_data=True,
        stock_mentions=["长电"],
        topic_type="stock_investment_judgement",
        confidence=0.8,
    )

    result = resolve_stock_candidates(
        "长电这个股票怎样",
        decision,
        candidate_lookup=lambda mention: [
            CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.84, source="fixture"),
            CandidateStock(code="000000", name="长电相关候选", market="SZ", confidence=0.78, source="fixture"),
        ],
    )

    assert result.needs_clarification is True
    assert "请选择要分析的股票" in result.clarification
    assert "长电科技(600584)" in result.clarification


def test_general_chat_pipeline_builds_evidence_context_without_bound_agent_tools(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"advisor_inputs": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    decision = PlannerDecision(
        needs_current_time=True,
        needs_web_search=True,
        needs_stock_resolution=False,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=True,
        needs_advisor=True,
        stock_codes=["600519"],
        topic_type="stock_investment_judgement",
        confidence=0.91,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("综合回答")

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query: "Tavily: 白酒行业最新政策")
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 贵州茅台公告")
    monkeypatch.setattr(pipeline, "mx_data_query", lambda query: "MX数据: 600519 PE 25 ROE 30%")
    monkeypatch.setattr(
        pipeline,
        "run_advisor",
        lambda prompt, max_answer_chars=None: captured["advisor_inputs"].append(prompt) or "advisor: 稳健观察",
    )

    events = list(pipeline.general_chat_stream("600519 贵不贵，还能上车吗", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    system_context = "\n".join(item["content"] for item in captured["messages"] if item["role"] == "system")

    assert "综合回答" in text
    assert "## Evidence Context" in system_context
    assert "MX数据: 600519 PE 25 ROE 30%" in system_context
    assert "MX资讯: 贵州茅台公告" in system_context
    assert "advisor: 稳健观察" in system_context
    assert "MX数据: 600519 PE 25 ROE 30%" in captured["advisor_inputs"][0]


def test_general_chat_pipeline_requires_tavily_for_stock_analysis_and_shows_web_sources(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.entity_resolution import CandidateStock
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"tavily_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    decision = PlannerDecision(
        needs_current_time=True,
        needs_stock_resolution=True,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=True,
        needs_advisor=True,
        stock_mentions=["长电"],
        topic_type="stock_investment_judgement",
        confidence=0.91,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("综合回答")

    def fake_tavily(query, max_results=None, time_range=None):
        captured["tavily_queries"].append((query, max_results, time_range))
        return (
            "## Tavily 联网搜索结果\n"
            "### 1. 长电科技最新公告\n"
            "来源: https://example.com/news-1 | 相关度: 0.9\n"
            "发布时间: 2026-06-07\n"
            "公告摘要\n"
        )

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(
        pipeline,
        "lookup_stock_candidates",
        lambda mention: [CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.92, source="fixture")],
    )
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", fake_tavily)
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 长电科技公告")
    monkeypatch.setattr(pipeline, "mx_data_query", lambda query: "MX数据: 600584 PE 35 ROE 12%")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 结合偏好谨慎观察")

    events = list(pipeline.general_chat_stream("长电这个股票怎样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    system_context = "\n".join(item["content"] for item in captured["messages"] if item["role"] == "system")

    assert captured["tavily_queries"]
    assert captured["tavily_queries"][0][1] == 5
    assert "长电科技(600584)" in captured["tavily_queries"][0][0]
    assert "https://example.com/news-1" in system_context
    assert "## 网页来源" in text
    assert "长电科技最新公告" in text


def test_general_chat_pipeline_keeps_preferences_out_of_planner_but_in_final_answer(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    preference_history = [
        {"role": "system", "content": "用户投资偏好：低风险，长期持有，最大回撤 10%。"},
        {"role": "assistant", "content": "上一轮回答"},
    ]

    def fake_plan(message, history, selected_tools):
        captured["planner_history"] = history
        return PlannerDecision(
            needs_current_time=True,
            needs_web_search=True,
            stock_codes=["600584"],
            topic_type="stock_investment_judgement",
            confidence=0.9,
        )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["final_messages"] = messages
            yield _Token("综合回答")

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", fake_plan)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 来源")

    list(pipeline.general_chat_stream("600584 这个股票怎样", preference_history, selected_tools=[]))

    planner_text = "\n".join(item.get("content", "") for item in captured["planner_history"])
    final_text = "\n".join(item.get("content", "") for item in captured["final_messages"])
    assert "用户投资偏好" not in planner_text
    assert "用户投资偏好" in final_text


def test_general_chat_pipeline_searches_gaps_before_final_answer(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"tavily_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    decision = PlannerDecision(
        needs_current_time=True,
        needs_web_search=True,
        needs_market_data=True,
        stock_codes=["000858"],
        topic_type="stock_sentiment",
        confidence=0.9,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["final_messages"] = messages
            yield _Token("综合回答")

    def fake_tavily(query, max_results=None, time_range=None):
        captured["tavily_queries"].append(query)
        if "信息缺口" in query:
            return (
                "## Tavily 联网搜索结果\n"
                "### 1. 五粮液补充网页\n"
                "来源: https://example.com/wly-gap | 相关度: 0.88\n"
                "发布时间: 2026-06-07\n"
                "补充了缺失的舆情信息\n"
            )
        return (
            "## Tavily 联网搜索结果\n"
            "### 1. 五粮液初始网页\n"
            "来源: https://example.com/wly-initial | 相关度: 0.9\n"
            "发布时间: 2026-06-07\n"
            "初始网页信息\n"
        )

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", fake_tavily)
    monkeypatch.setattr(pipeline, "mx_data_query", lambda query: "金融数据查询异常: MX 数据失败")

    events = list(pipeline.general_chat_stream("五粮液舆情怎么样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    final_context = "\n".join(item["content"] for item in captured["final_messages"] if item["role"] == "system")

    assert len(captured["tavily_queries"]) == 2
    assert "信息缺口" in captured["tavily_queries"][1]
    assert "https://example.com/wly-gap" in final_context
    assert "## 网页来源" in text
    assert "五粮液补充网页" in text
    assert "## 未获取数据" not in text


def test_general_chat_pipeline_shows_unresolved_gaps_when_gap_search_fails(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"tavily_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    decision = PlannerDecision(
        needs_current_time=True,
        needs_web_search=True,
        needs_market_data=True,
        stock_codes=["000858"],
        topic_type="stock_sentiment",
        confidence=0.9,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["final_messages"] = messages
            yield _Token("综合回答")

    def fake_tavily(query, max_results=None, time_range=None):
        captured["tavily_queries"].append(query)
        if "信息缺口" in query:
            return "Tavily 联网搜索异常: timeout"
        return "Tavily: 初始网页"

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", fake_tavily)
    monkeypatch.setattr(pipeline, "mx_data_query", lambda query: "金融数据查询异常: MX 数据失败")

    events = list(pipeline.general_chat_stream("五粮液舆情怎么样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")

    assert len(captured["tavily_queries"]) == 2
    assert "## 未获取数据" in text
    assert "MX 数据失败" in text


def test_general_chat_pipeline_runs_sentiment_ai_on_existing_evidence(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    decision = PlannerDecision(
        needs_current_time=True,
        needs_web_search=True,
        needs_sentiment=True,
        stock_codes=["300750"],
        topic_type="stock_sentiment",
        confidence=0.9,
    )

    plan = build_tool_plan(decision, selected_tools=[])
    assert [step.tool for step in plan.steps] == [
        "current_time",
        "mx_search",
        "tavily_search",
    ]
    assert plan.needs_sentiment_analysis is True

    class FakeStreamingModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("最终回答")

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 宁德时代出现负面新闻")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query: "Tavily: 新能源车行业承压")

    def fake_sentiment_ai(query):
        captured["sentiment_input"] = query
        return "sentiment_ai: 舆情偏谨慎"

    monkeypatch.setattr(pipeline, "run_sentiment_on_evidence", fake_sentiment_ai)

    events = list(pipeline.general_chat_stream("300750 最近有没有雷", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    system_context = "\n".join(item["content"] for item in captured["messages"] if item["role"] == "system")

    assert "最终回答" in text
    assert "MX资讯: 宁德时代出现负面新闻" in captured["sentiment_input"]
    assert "Tavily: 新能源车行业承压" in captured["sentiment_input"]
    assert "sentiment_ai: 舆情偏谨慎" in system_context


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


def test_coordinator_general_chat_falls_back_when_stream_is_empty(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1024,
    )
    calls = []

    class EmptyStreamingModel:
        def stream(self, messages):
            yield _Token("")

    class InvokeModel:
        def invoke(self, messages):
            return _Token("通用聊天兜底回答")

    class FakeAgent:
        def __init__(self, model):
            self.model = model

        def stream(self, payload, **kwargs):
            yield _Token("")

        def invoke(self, payload):
            return self.model.invoke(payload["messages"])

    def fake_create_chat_model(*, streaming=True, settings=None, **kwargs):
        calls.append(streaming)
        return EmptyStreamingModel() if streaming else InvokeModel()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", fake_create_chat_model)
    monkeypatch.setattr(coordinator, "create_agent", lambda model, **kwargs: FakeAgent(model))

    events = list(coordinator._handle_general("聊聊当前市场风险", [], {}))

    assert calls == [True, False]
    assert {"type": "delta", "content": "通用聊天兜底回答"} in events
    assert events[-1]["type"] == "telemetry"
    assert events[-1]["stage"] == "llm_done"


def test_coordinator_general_chat_disables_qwen_thinking(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    calls = []

    class EmptyStreamingModel:
        def stream(self, messages):
            yield _Token("")

    class InvokeModel:
        def invoke(self, messages):
            return _Token("通用聊天回答")

    class FakeAgent:
        def __init__(self, model):
            self.model = model

        def stream(self, payload, **kwargs):
            yield _Token("")

        def invoke(self, payload):
            return self.model.invoke(payload["messages"])

    def fake_create_chat_model(*, streaming=True, settings=None, **kwargs):
        calls.append({"streaming": streaming, **kwargs})
        return EmptyStreamingModel() if streaming else InvokeModel()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", fake_create_chat_model)
    monkeypatch.setattr(coordinator, "create_agent", lambda model, **kwargs: FakeAgent(model))

    list(coordinator._handle_general("按照我的偏好，半导体光模块通信这些适合我买吗", [], {}))

    assert calls == [
        {"streaming": True, "extra_body": {"enable_thinking": False}},
        {"streaming": False, "extra_body": {"enable_thinking": False}},
    ]


def test_coordinator_general_chat_uses_financial_tools(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    captured = {}

    class FakeAgent:
        def stream(self, payload, **kwargs):
            captured["payload"] = payload
            captured["stream_kwargs"] = kwargs
            yield {"type": "messages", "data": [_Token("工具增强回答"), {}]}

    def fake_create_agent(*, model, tools, system_prompt, middleware):
        captured["tool_names"] = [tool.name for tool in tools]
        captured["system_prompt"] = system_prompt
        captured["middleware"] = middleware
        return FakeAgent()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(coordinator, "create_agent", fake_create_agent)

    events = list(
        coordinator._handle_general(
            "解释一下分散投资",
            [{"role": "system", "content": "## 用户投资偏好\n- 投资风格: 成长投资"}],
            {},
        )
    )

    assert captured["tool_names"] == ["current_time", "tavily_search", "mx_search", "mx_data"]
    assert "必须优先基于工具返回的信息" in captured["system_prompt"]
    assert captured["payload"]["messages"][0]["role"] == "system"
    assert captured["payload"]["messages"][-1]["content"] == "解释一下分散投资"
    assert {"type": "delta", "content": "工具增强回答"} in events


def test_coordinator_general_chat_prefetches_research_context(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )
    captured = {}

    class FakeAgent:
        def stream(self, payload, **kwargs):
            captured["payload"] = payload
            yield {"type": "messages", "data": [_Token("基于工具上下文回答"), {}]}

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(coordinator, "create_agent", lambda **kwargs: FakeAgent())
    monkeypatch.setattr(coordinator, "current_time_query", lambda: "当前日期: 2026-06-06")
    monkeypatch.setattr(coordinator, "tavily_search_query", lambda query: "Tavily: AI算力仍高景气")
    monkeypatch.setattr(coordinator, "mx_search_query", lambda query: "MX资讯: 光模块订单增长")
    monkeypatch.setattr(coordinator, "mx_data_query", lambda query: "MX数据: 行情估值数据")

    events = list(coordinator._handle_general("半导体光模块通信这些适合我买吗", [], {}))

    system_messages = [item["content"] for item in captured["payload"]["messages"] if item["role"] == "system"]
    assert any("## 工具预检上下文" in item for item in system_messages)
    assert any("当前日期: 2026-06-06" in item for item in system_messages)
    assert any("Tavily: AI算力仍高景气" in item for item in system_messages)
    assert any("MX资讯: 光模块订单增长" in item for item in system_messages)
    assert any(event.get("type") == "status" and "正在调用金融工具" in event.get("content", "") for event in events)
    assert {"type": "delta", "content": "基于工具上下文回答"} in events


def test_coordinator_general_chat_returns_visible_message_when_model_is_empty(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.llm_factory import LLMSettings

    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1024,
    )

    class EmptyStreamingModel:
        def stream(self, messages):
            yield _Token("")

    class EmptyInvokeModel:
        def invoke(self, messages):
            return _Token("")

    class FakeAgent:
        def __init__(self, model):
            self.model = model

        def stream(self, payload, **kwargs):
            yield _Token("")

        def invoke(self, payload):
            return self.model.invoke(payload["messages"])

    def fake_create_chat_model(*, streaming=True, settings=None, **kwargs):
        return EmptyStreamingModel() if streaming else EmptyInvokeModel()

    monkeypatch.setattr(coordinator, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(coordinator, "create_chat_model", fake_create_chat_model)
    monkeypatch.setattr(coordinator, "create_agent", lambda model, **kwargs: FakeAgent(model))

    events = list(coordinator._handle_general("按我的偏好说说风险", [], {}))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")

    assert "模型本次没有返回有效内容" in text


def test_coordinator_general_chat_stream_skips_agent_routing(monkeypatch):
    from agents.langchain_runtime import coordinator
    from agents.langchain_runtime.general_chat import pipeline

    def fake_general_chat_stream(user_message, history, selected_tools):
        yield {"type": "delta", "content": "通用金融回答"}

    def forbidden_select_agents(message, history):
        raise AssertionError("通用聊天不应进入股票 Agent 路由")

    monkeypatch.delenv("GENERAL_CHAT_PIPELINE", raising=False)
    monkeypatch.setattr(coordinator, "_select_agents", forbidden_select_agents)
    monkeypatch.setattr(pipeline, "general_chat_stream", fake_general_chat_stream)

    events = list(coordinator.coordinator_general_chat_stream("请说明当前市场风险", []))

    assert {"type": "delta", "content": "通用金融回答"} in events
    assert events[-1] == {"type": "done"}


def test_chat_stream_loads_database_context_and_saves_chat(monkeypatch):
    from app.services import chat_service, history_service, preference_service, record_service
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

    async def fake_preference_context(db, user_id="default"):
        captured["preference_user_id"] = user_id
        return "## 用户投资偏好\n- 风险承受度: 稳健型\n- 投资风格: 价值投资"

    async def fake_message(**kwargs):
        record_calls.append(("message", kwargs))
        return {"success": True, "message": {"id": len(record_calls)}}

    class FakeDb:
        pass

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
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(chat_service, "async_session_factory", lambda: _AsyncContext(FakeDb()), raising=False)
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
        {
            "role": "system",
            "content": "## 用户投资偏好\n- 风险承受度: 稳健型\n- 投资风格: 价值投资",
        },
        {"role": "assistant", "content": "上一轮助手回答"},
        {"role": "system", "content": "历史上下文: 最近保存的分析"},
    ]
    assert captured["conversation_context_kwargs"] == {"user_id": "default", "session_id": 202}
    assert captured["context_kwargs"]["stock_code"] == "600519"
    assert captured["preference_user_id"] == "default"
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
