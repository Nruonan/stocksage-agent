import asyncio
import sys
import threading
from pathlib import Path

import pytest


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


def test_structured_market_data_query_formats_stock_backend_sections(monkeypatch):
    from agents.langchain_runtime.tools import structured_stock_data

    monkeypatch.setattr(
        structured_stock_data,
        "_get_market_service",
        lambda: _FakeMarketService(),
    )

    text = structured_stock_data.structured_market_data_query("target_type=single_stock; target=300308")

    assert "## 结构化个股数据" in text
    assert "股票代码: 300308" in text
    assert "### 行情数据" in text
    assert "最新价" in text
    assert "涨跌幅" in text
    assert "### 财务指标" in text
    assert "净资产收益率" in text
    assert "### 公司概况" in text
    assert "主营业务" in text
    assert "### 股东信息" in text
    assert "十大股东" in text


def test_structured_market_data_query_adds_question_specific_stock_sections(monkeypatch):
    from agents.langchain_runtime.tools import structured_stock_data

    monkeypatch.setattr(
        structured_stock_data,
        "_get_market_service",
        lambda: _FakeMarketService(),
    )

    text = structured_stock_data.structured_market_data_query(
        "target_type=single_stock; target=300308; question=今年涨跌幅、当前股价、最新财报亏损多少"
    )

    assert "### 年内表现" in text
    assert "300308 今年以来涨跌幅 年内涨跌幅" in text
    assert "### 最新财报利润" in text
    assert "300308 最新财报 报告期 营业收入 净利润 归母净利润 扣非净利润 亏损额" in text


def test_general_chat_executor_passes_user_question_to_structured_market_data():
    from agents.langchain_runtime.general_chat.executor import execute_tool_plan
    from agents.langchain_runtime.general_chat.tool_plan import ToolPlanResult, ToolStep

    captured = {}
    results = execute_tool_plan(
        ToolPlanResult(steps=[ToolStep(tool="structured_market_data", input="target_type=single_stock; target=300308")]),
        "今年涨跌幅、当前股价、最新财报亏损多少",
        {"structured_market_data": lambda query: captured.setdefault("query", query) or "结构化行情数据"},
    )

    assert results[0].status == "ok"
    assert "question=今年涨跌幅、当前股价、最新财报亏损多少" in captured["query"]


def test_structured_market_data_query_formats_sector_index_and_fund(monkeypatch):
    from agents.langchain_runtime.tools import structured_stock_data

    monkeypatch.setattr(
        structured_stock_data,
        "_get_market_service",
        lambda: _FakeMarketService(),
    )

    sector_text = structured_stock_data.structured_market_data_query("target_type=sector; target=半导体")
    index_text = structured_stock_data.structured_market_data_query("target_type=index; target=沪深300")
    fund_text = structured_stock_data.structured_market_data_query("target_type=fund; target=中证白酒基金")

    assert "## 结构化板块数据" in sector_text
    assert "半导体板块最新行情" in sector_text
    assert "## 结构化指数数据" in index_text
    assert "沪深300 最新点位 涨跌幅" in index_text
    assert "## 结构化基金数据" in fund_text
    assert "中证白酒基金 基金 净值 规模" in fund_text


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


def test_general_chat_planner_llm_decides_stock_field_data_needs(monkeypatch):
    import json

    from agents.langchain_runtime.general_chat import planner

    class FakeModel:
        def invoke(self, messages):
            return _Token(
                json.dumps(
                    {
                        "target_type": "single_stock",
                        "targets": ["300308"],
                        "answer_mode": "stock_analysis",
                        "needs_current_time": True,
                        "needs_web_search": True,
                        "needs_stock_resolution": False,
                        "needs_market_data": True,
                        "needs_financial_data": True,
                        "needs_sentiment": False,
                        "needs_advisor": True,
                        "needs_buffett": False,
                        "stock_mentions": [],
                        "stock_codes": ["300308"],
                        "topic_type": "stock_field_data_request",
                        "missing_fields": [],
                        "confidence": 0.91,
                        "reason": "用户询问当前股价、今年涨跌幅和最新财报亏损，必须调用结构化行情和财务数据。",
                    },
                    ensure_ascii=False,
                )
            )

    monkeypatch.setattr(planner, "resolve_llm_settings", lambda **kwargs: object())
    monkeypatch.setattr(planner, "create_chat_model", lambda **kwargs: FakeModel())

    decision = planner.plan_general_chat("300308今年涨跌幅、当前股价、最新财报亏损多少", [], selected_tools=[])

    assert decision.needs_market_data is True
    assert decision.needs_financial_data is True
    assert decision.needs_advisor is True
    assert decision.topic_type == "stock_field_data_request"


def test_general_chat_planner_derives_slots_when_llm_omits_tool_needs(monkeypatch):
    import json

    from agents.langchain_runtime.general_chat import planner

    class FakeModel:
        def invoke(self, messages):
            return _Token(
                json.dumps(
                    {
                        "target_type": "single_stock",
                        "targets": ["300308"],
                        "answer_mode": "stock_analysis",
                        "needs_current_time": False,
                        "needs_web_search": False,
                        "needs_stock_resolution": False,
                        "needs_market_data": False,
                        "needs_financial_data": False,
                        "needs_sentiment": False,
                        "needs_advisor": False,
                        "needs_buffett": False,
                        "stock_mentions": [],
                        "stock_codes": ["300308"],
                        "topic_type": "general_chat",
                        "missing_fields": [],
                        "confidence": 0.8,
                        "reason": "测试 LLM 漏填工具需求时做一致性修复。",
                    },
                    ensure_ascii=False,
                )
            )

    monkeypatch.setattr(planner, "resolve_llm_settings", lambda **kwargs: object())
    monkeypatch.setattr(planner, "create_chat_model", lambda **kwargs: FakeModel())

    decision = planner.plan_general_chat("300308今年涨跌幅、当前股价、最新财报亏损多少", [], selected_tools=[])

    assert decision.needs_market_data is True
    assert decision.needs_financial_data is True
    # 事实型问题（涨跌幅/股价/财报数字）不再被强行种上舆情与投资参考
    assert decision.needs_sentiment is False
    assert decision.needs_web_search is False
    assert decision.needs_advisor is False
    assert [(slot.id, slot.priority) for slot in decision.slots] == [
        ("time", "must"),
        ("quote", "must"),
        ("financial", "must"),
    ]


def test_general_chat_final_answer_prompt_requires_richer_data_driven_output():
    from agents.langchain_runtime.general_chat.prompts import FINAL_ANSWER_PROMPT

    assert "数据快照" in FINAL_ANSWER_PROMPT
    assert "当前价" in FINAL_ANSWER_PROMPT
    assert "今年以来" in FINAL_ANSWER_PROMPT
    assert "最新报告期" in FINAL_ANSWER_PROMPT
    assert "只列真实缺口" in FINAL_ANSWER_PROMPT
    assert "不要泛泛写" in FINAL_ANSWER_PROMPT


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
    assert "structured_market_data" in tool_names
    assert "mx_data" not in tool_names
    assert "mx_search" in tool_names
    assert "tavily_search" in tool_names
    assert "advisor" in tool_names
    assert "buffett" not in tool_names
    assert any("未显式启用" in gap for gap in result.gaps)


def test_general_chat_tool_plan_uses_structured_data_for_single_stock():
    from agents.langchain_runtime.general_chat.entities import StockEntity
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan

    result = build_tool_plan(
        PlannerDecision(
            target_type="single_stock",
            needs_current_time=True,
            needs_web_search=True,
            needs_market_data=True,
            needs_financial_data=True,
            needs_sentiment=True,
            needs_advisor=True,
            stock_codes=["300308"],
            topic_type="stock_investment_judgement",
            confidence=0.9,
        ),
        resolved_entities=[StockEntity(code="300308", name="中际旭创", confidence=0.95)],
    )
    tool_names = [step.tool for step in result.steps]

    assert "structured_market_data" in tool_names
    assert "mx_data" not in tool_names
    assert tool_names.index("structured_market_data") < tool_names.index("mx_search")
    assert "target_type=single_stock" in next(step.input for step in result.steps if step.tool == "structured_market_data")
    assert "中际旭创(300308)" in next(step.input for step in result.steps if step.tool == "structured_market_data")


def test_general_chat_planner_classifies_sector_index_fund_and_concept_without_model(monkeypatch):
    from agents.langchain_runtime.general_chat import planner

    monkeypatch.setattr(planner, "resolve_llm_settings", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("no llm")))

    sector = planner.plan_general_chat("半导体板块最近怎么看", [], selected_tools=[])
    index = planner.plan_general_chat("沪深300今年走势和估值", [], selected_tools=[])
    fund = planner.plan_general_chat("中证白酒基金还能买吗", [], selected_tools=[])
    concept = planner.plan_general_chat("ROE 是什么意思", [], selected_tools=[])
    casual = planner.plan_general_chat("你好，帮我总结一下仓位管理原则", [], selected_tools=[])

    assert sector.target_type == "sector"
    assert sector.targets == ["半导体"]
    assert sector.needs_market_data is True
    assert sector.needs_web_search is True
    assert index.target_type == "index"
    assert index.targets == ["沪深300"]
    assert index.needs_market_data is True
    assert fund.target_type == "fund"
    assert fund.targets == ["中证白酒基金"]
    assert fund.needs_market_data is True
    assert concept.target_type == "concept"
    assert concept.needs_web_search is False
    assert casual.target_type == "general_chat"
    assert casual.needs_market_data is False


def test_general_chat_planner_detects_stock_price_performance_and_report_fields(monkeypatch):
    from agents.langchain_runtime.general_chat import planner

    monkeypatch.setattr(planner, "resolve_llm_settings", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("no llm")))

    decision = planner.plan_general_chat("300308今年涨跌幅、当前股价、最新财报亏损多少", [], selected_tools=[])

    assert decision.target_type == "single_stock"
    assert decision.stock_codes == ["300308"]
    assert decision.needs_market_data is True
    assert decision.needs_financial_data is True
    assert decision.needs_advisor is False


def test_general_chat_tool_plan_uses_structured_data_for_sector_index_and_fund():
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan

    sector = build_tool_plan(
        PlannerDecision(
            target_type="sector",
            targets=["半导体"],
            needs_current_time=True,
            needs_web_search=True,
            needs_market_data=True,
            needs_financial_data=True,
            needs_sentiment=True,
            topic_type="sector_analysis",
        )
    )
    index = build_tool_plan(
        PlannerDecision(
            target_type="index",
            targets=["沪深300"],
            needs_current_time=True,
            needs_web_search=True,
            needs_market_data=True,
            topic_type="index_analysis",
        )
    )
    fund = build_tool_plan(
        PlannerDecision(
            target_type="fund",
            targets=["中证白酒基金"],
            needs_current_time=True,
            needs_web_search=True,
            needs_market_data=True,
            needs_financial_data=True,
            topic_type="fund_analysis",
        )
    )

    for plan in (sector, index, fund):
        tools = [step.tool for step in plan.steps]
        assert "stock_resolver" not in tools
        assert "structured_market_data" in tools
        assert "mx_data" not in tools
        assert "tavily_search" in tools

    assert "target_type=sector" in next(step.input for step in sector.steps if step.tool == "structured_market_data")
    assert "target=半导体" in next(step.input for step in sector.steps if step.tool == "structured_market_data")
    assert "target_type=index" in next(step.input for step in index.steps if step.tool == "structured_market_data")
    assert "target=沪深300" in next(step.input for step in index.steps if step.tool == "structured_market_data")
    assert "target_type=fund" in next(step.input for step in fund.steps if step.tool == "structured_market_data")
    assert "target=中证白酒基金" in next(step.input for step in fund.steps if step.tool == "structured_market_data")


def test_general_chat_tool_plan_keeps_concept_and_general_chat_lightweight():
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan

    concept = build_tool_plan(PlannerDecision(target_type="concept", topic_type="concept_explanation"))
    casual = build_tool_plan(PlannerDecision(target_type="general_chat", topic_type="general_chat"))
    latest_concept = build_tool_plan(
        PlannerDecision(
            target_type="concept",
            topic_type="concept_current_context",
            needs_current_time=True,
            needs_web_search=True,
        )
    )

    assert concept.steps == []
    assert casual.steps == []
    assert [step.tool for step in latest_concept.steps] == ["current_time", "tavily_search"]


def test_general_chat_pipeline_handles_sector_without_stock_resolution(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"structured_queries": [], "tavily_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            yield _Token("板块回答")

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(
        pipeline,
        "structured_market_data_query",
        lambda query: captured["structured_queries"].append(query) or "结构化行情数据: 半导体板块行情",
    )
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 半导体行业研报")
    monkeypatch.setattr(
        pipeline,
        "tavily_search_query",
        lambda query, max_results=None, time_range=None: captured["tavily_queries"].append(query) or "Tavily: 半导体最新网页",
    )
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 半导体板块观察")

    events = list(pipeline.general_chat_stream("半导体板块最近怎么看", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    traces = [event for event in events if event.get("type") == "trace"]

    assert "板块回答" in text
    assert captured["structured_queries"]
    assert "target_type=sector" in captured["structured_queries"][0]
    assert "target=半导体" in captured["structured_queries"][0]
    assert captured["tavily_queries"]
    assert not any(event.get("stage") == "clarification_needed" for event in events)
    assert next(event for event in traces if event.get("stage") == "intent")["payload"]["topic_type"] in {
        "general_finance",
        "sector_analysis",
    }
    assert next(event for event in traces if event.get("stage") == "intent")["payload"]["target_type"] == "sector"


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


def test_stock_resolver_supports_code_name_abbreviation_and_pinyin():
    from agents.langchain_runtime.general_chat.stock_resolver import lookup_stock_candidates

    by_code = lookup_stock_candidates("600584")
    by_name = lookup_stock_candidates("长电科技")
    by_short = lookup_stock_candidates("长电")
    by_pinyin = lookup_stock_candidates("changdiankeji")
    by_initials = lookup_stock_candidates("wly")
    by_tuojing_name = lookup_stock_candidates("拓荆科技")
    by_tuojing_code = lookup_stock_candidates("688072")
    by_amec_name = lookup_stock_candidates("中微公司")
    by_amec_short = lookup_stock_candidates("中微")
    by_xingye_name = lookup_stock_candidates("兴业银锡")
    by_xingye_alias = lookup_stock_candidates("银锡矿业")

    assert by_code[0].code == "600584"
    assert by_code[0].name == "长电科技"
    assert by_name[0].code == "600584"
    assert by_short[0].code == "600584"
    assert by_pinyin[0].code == "600584"
    assert by_initials[0].code == "000858"
    assert by_initials[0].name == "五粮液"
    assert by_tuojing_name[0].code == "688072"
    assert by_tuojing_name[0].name == "拓荆科技"
    assert by_tuojing_code[0].name == "拓荆科技"
    assert by_amec_name[0].code == "688012"
    assert by_amec_name[0].name == "中微公司"
    assert by_amec_short[0].code == "688012"
    assert by_xingye_name[0].code == "000426"
    assert by_xingye_alias[0].code == "000426"
    assert by_xingye_alias[0].name == "兴业银锡"


def test_stock_resolver_ranks_exact_match_before_fuzzy_candidates():
    from agents.langchain_runtime.general_chat.stock_resolver import lookup_stock_candidates

    candidates = lookup_stock_candidates("长电")

    assert candidates[0].code == "600584"
    assert candidates[0].confidence > 0.9
    assert len({item.code for item in candidates}) == len(candidates)


def test_general_chat_resolver_resolves_code_with_local_stock_name():
    from agents.langchain_runtime.general_chat.entity_resolution import resolve_stock_candidates
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        needs_market_data=True,
        stock_codes=["600584"],
        topic_type="stock_investment_judgement",
        confidence=0.8,
    )

    result = resolve_stock_candidates("600584 这个股票怎样", decision)

    assert result.entities[0].code == "600584"
    assert result.entities[0].name == "长电科技"
    assert result.needs_clarification is False


def test_general_chat_resolver_resolves_tuojing_technology_name():
    from agents.langchain_runtime.general_chat.entity_resolution import resolve_stock_candidates
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        needs_stock_resolution=True,
        needs_market_data=True,
        needs_financial_data=True,
        stock_mentions=["拓荆科技"],
        topic_type="stock_investment_judgement",
        confidence=0.8,
    )

    result = resolve_stock_candidates("分析一下拓荆科技这个股票，我想下周一买进", decision)

    assert result.entities[0].code == "688072"
    assert result.entities[0].name == "拓荆科技"
    assert result.needs_clarification is False


def test_general_chat_resolver_resolves_amec_name_without_suffix_noise():
    from agents.langchain_runtime.general_chat.entity_resolution import extract_probable_stock_mentions, resolve_stock_candidates
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    mentions = extract_probable_stock_mentions("分析一下中微公司今年的走势")
    decision = PlannerDecision(
        needs_stock_resolution=True,
        needs_market_data=True,
        needs_financial_data=True,
        stock_mentions=mentions,
        topic_type="stock_investment_judgement",
        confidence=0.8,
    )

    result = resolve_stock_candidates("分析一下中微公司今年的走势", decision)

    assert mentions == ["中微公司"]
    assert result.entities[0].code == "688012"
    assert result.entities[0].name == "中微公司"
    assert result.needs_clarification is False


def test_general_chat_resolver_resolves_yinxi_mining_alias():
    from agents.langchain_runtime.general_chat.entity_resolution import resolve_stock_candidates
    from agents.langchain_runtime.general_chat.planner import strong_signal_decision

    decision = strong_signal_decision("分析一下今天银锡矿业")
    result = resolve_stock_candidates("分析一下今天银锡矿业", decision)

    assert decision.target_type == "single_stock"
    assert result.needs_clarification is False
    assert result.entities[0].code == "000426"
    assert result.entities[0].name == "兴业银锡"


def test_general_chat_resolver_cleans_time_prefix_before_mx_lookup():
    from agents.langchain_runtime.general_chat.entity_resolution import (
        CandidateStock,
        extract_probable_stock_mentions,
        resolve_stock_candidates,
    )
    from agents.langchain_runtime.general_chat.planner import strong_signal_decision

    captured = []

    def fake_lookup(mention):
        captured.append(mention)
        if mention == "神火股份":
            return [CandidateStock(code="000933", name="神火股份", market="SZ", confidence=0.88, source="fixture")]
        return []

    mentions = extract_probable_stock_mentions("分析一下今天神火股份走势")
    decision = strong_signal_decision("分析一下今天神火股份走势")
    result = resolve_stock_candidates("分析一下今天神火股份走势", decision, candidate_lookup=fake_lookup)

    assert mentions == ["神火股份"]
    assert captured == ["神火股份"]
    assert result.needs_clarification is False
    assert result.entities[0].code == "000933"
    assert result.entities[0].name == "神火股份"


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
    monkeypatch.setattr(pipeline, "structured_market_data_query", lambda query: "结构化行情数据: 600519 PE 25 ROE 30%")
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
    assert "结构化行情数据: 600519 PE 25 ROE 30%" in system_context
    assert "MX资讯: 贵州茅台公告" in system_context
    assert "advisor: 稳健观察" in system_context
    assert "结构化行情数据: 600519 PE 25 ROE 30%" in captured["advisor_inputs"][0]


def test_general_chat_pipeline_uses_larger_final_answer_budget(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=2800,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            yield _Token("最终回答")

    def fake_resolve_llm_settings(**kwargs):
        captured["settings_kwargs"] = kwargs
        return settings

    monkeypatch.setattr(pipeline, "resolve_llm_settings", fake_resolve_llm_settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())

    events = list(pipeline._stream_final_answer("300308怎么样", [], "## Evidence Context\n结构化行情数据"))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")

    assert captured["settings_kwargs"]["max_tokens"] >= 2800
    assert "最终回答" in text


def test_general_chat_pipeline_uses_mx_sentiment_for_stock_analysis_by_default(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.entity_resolution import CandidateStock
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.llm_factory import LLMSettings

    captured = {"mx_queries": [], "tavily_queries": []}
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
    monkeypatch.setattr(
        pipeline,
        "mx_search_query",
        lambda query: captured["mx_queries"].append(query) or "MX资讯: 长电科技公告",
    )
    monkeypatch.setattr(pipeline, "structured_market_data_query", lambda query: "结构化行情数据: 600584 PE 35 ROE 12%")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 结合偏好谨慎观察")

    events = list(pipeline.general_chat_stream("长电这个股票怎样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    system_context = "\n".join(item["content"] for item in captured["messages"] if item["role"] == "system")

    assert captured["mx_queries"]
    assert "长电科技(600584)" in captured["mx_queries"][0]
    assert captured["tavily_queries"] == []
    assert "MX资讯: 长电科技公告" in system_context
    assert "advisor: 结合偏好谨慎观察" in system_context
    assert "综合回答" in text


def test_general_chat_pipeline_emits_observable_trace_events(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.entity_resolution import CandidateStock
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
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
            yield _Token("综合回答")

    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *args, **kwargs: decision)
    monkeypatch.setattr(
        pipeline,
        "lookup_stock_candidates",
        lambda mention: [CandidateStock(code="600584", name="长电科技", market="SH", confidence=0.92, source="fixture")],
    )
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 来源")
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 长电科技公告")
    monkeypatch.setattr(pipeline, "structured_market_data_query", lambda query: "结构化行情数据: 600584 PE 35 ROE 12%")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 结合偏好谨慎观察")

    events = list(pipeline.general_chat_stream("长电这个股票怎样", [], selected_tools=[]))
    traces = [event for event in events if event.get("type") == "trace"]
    stages = [event.get("stage") for event in traces]

    # 里程碑阶段按序出现（route 为 #24 新增的前置路由），工具开始/结束事件插在 tool_plan 与 tool_results 之间
    milestones = [stage for stage in stages if not stage.startswith("tool_call_")]
    assert milestones == ["route", "intent", "entity_resolution", "tool_plan", "tool_results"]
    assert "tool_call_started" in stages
    assert "tool_call_completed" in stages
    assert stages.index("tool_call_started") > stages.index("tool_plan")
    assert stages.index("tool_call_completed") < stages.index("tool_results")
    assert traces[0]["stage"] == "route"
    assert traces[1]["payload"]["topic_type"] == "stock_investment_judgement"
    assert traces[2]["payload"]["entities"][0]["code"] == "600584"
    assert "structured_market_data" in traces[3]["payload"]["tools"]
    assert "mx_search" in traces[3]["payload"]["tools"]
    assert "tavily_search" not in traces[3]["payload"]["tools"]
    tool_results_trace = next(trace for trace in traces if trace["stage"] == "tool_results")
    assert tool_results_trace["payload"]["ok_tools"]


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
    monkeypatch.setattr(pipeline, "structured_market_data_query", lambda query: "结构化行情数据查询异常: MX 数据失败")

    events = list(pipeline.general_chat_stream("五粮液舆情怎么样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    final_context = "\n".join(item["content"] for item in captured["final_messages"] if item["role"] == "system")

    assert len(captured["tavily_queries"]) == 2
    assert "信息缺口" in captured["tavily_queries"][1]
    assert "https://example.com/wly-gap" in final_context
    assert "## 网页来源" in text
    assert "五粮液补充网页" in text
    # 网页补查只消解联网类缺口：行情接口缺口仍要如实披露，不能被一次成功检索抹掉
    assert "结构化行情数据查询异常" in text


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
    monkeypatch.setattr(pipeline, "structured_market_data_query", lambda query: "结构化行情数据查询异常: MX 数据失败")

    events = list(pipeline.general_chat_stream("五粮液舆情怎么样", [], selected_tools=[]))
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")

    assert len(captured["tavily_queries"]) == 2
    assert "## 未获取数据" in text
    assert "MX 数据失败" in text


def test_general_chat_evidence_labels_source_quality():
    from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, build_evidence, format_evidence_context

    evidence = build_evidence(
        [
            ToolExecutionResult(tool="mx_data", category="market_data", output="MX数据: 000858 PE 20 ROE 18%"),
            ToolExecutionResult(tool="mx_search", category="sentiment", output="MX资讯: 五粮液公告"),
            ToolExecutionResult(
                tool="tavily_search",
                category="web_search",
                output=(
                    "## Tavily 联网搜索结果\n"
                    "### 1. 五粮液新闻\n"
                    "来源: https://example.com/wly | 相关度: 0.9\n"
                    "发布时间: 2026-06-07\n"
                    "网页新闻摘要\n"
                ),
            ),
            ToolExecutionResult(tool="advisor", category="advisor", output="advisor: 谨慎观察"),
        ]
    )

    by_source = {item.source: item for item in evidence}
    assert by_source["mx_data"].source_kind == "a_share_market_data"
    assert by_source["mx_data"].reliability == "high"
    assert by_source["mx_search"].source_kind == "a_share_disclosure_news"
    assert by_source["tavily_search"].source_kind == "web_news"
    assert by_source["tavily_search"].freshness == "recent"
    assert by_source["advisor"].source_kind == "model_reasoning"

    context = format_evidence_context(evidence)
    assert "quality:" in context
    assert "source_kind=a_share_market_data" in context
    assert "source_kind=web_news" in context


def test_general_chat_evidence_keeps_large_structured_market_excerpt():
    from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, build_evidence, format_evidence_context

    long_output = "结构化行情数据\n" + ("A" * 12000) + "\n关键字段: 最新财报亏损额"
    evidence = build_evidence(
        [
            ToolExecutionResult(
                tool="structured_market_data",
                category="structured_market_data",
                output=long_output,
            )
        ]
    )

    context = format_evidence_context(evidence)

    assert "关键字段: 最新财报亏损额" in evidence[0].raw_excerpt
    assert "关键字段: 最新财报亏损额" in context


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

    assert captured["tool_names"] == ["current_time", "tavily_search", "mx_search", "structured_market_data"]
    assert "必须优先基于工具返回的信息" in captured["system_prompt"]
    assert captured["payload"]["messages"][0]["role"] == "system"
    assert captured["payload"]["messages"][-1]["content"] == "解释一下分散投资"
    assert {"type": "delta", "content": "工具增强回答"} in events


def test_coordinator_general_prefetch_uses_structured_market_data(monkeypatch):
    from agents.langchain_runtime import coordinator

    captured = {}

    monkeypatch.setattr(coordinator, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(coordinator, "tavily_search_query", lambda query: "Tavily: 网页")
    monkeypatch.setattr(coordinator, "mx_search_query", lambda query: "MX资讯: 公告")
    monkeypatch.setattr(
        coordinator,
        "structured_market_data_query",
        lambda query: captured.update({"structured_query": query}) or "结构化行情数据: 当前股价 涨跌幅",
    )

    context = coordinator._build_general_research_context("300308今年涨跌幅、当前股价、最新财报亏损多少")

    assert "structured_query" in captured
    assert "target_type=single_stock" in captured["structured_query"]
    assert "target=300308" in captured["structured_query"]
    assert "结构化行情数据" in context
    assert "mx_data" not in context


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

    def fake_general_chat_stream(user_message, history, selected_tools, session_entity=None):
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
    # 有服务端会话上下文时不再重复注入前端 history；偏好等 system 段排在最前
    assert captured["history"] == [
        {
            "role": "system",
            "content": "## 用户投资偏好\n- 风险承受度: 稳健型\n- 投资风格: 价值投资",
        },
        {"role": "system", "content": "历史上下文: 最近保存的分析"},
        {"role": "assistant", "content": "上一轮助手回答"},
    ]
    assert captured["context_kwargs"]["session_id"] == 202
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


def test_general_chat_stream_service_uses_structured_market_data_evidence(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings
    from app.services import chat_service, history_service, preference_service, record_service

    captured = {"structured_queries": []}
    saved_messages = []
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=1600,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("已获取结构化实时数据")

    async def fake_session(**kwargs):
        return {"success": True, "session": {"id": 303, "stock_code": None, "stock_name": None}}

    async def fake_empty_context(**kwargs):
        return []

    async def fake_preference_context(db, user_id="default"):
        return ""

    async def fake_save_message(**kwargs):
        saved_messages.append(kwargs)
        return {"success": True, "message": {"id": len(saved_messages)}}

    async def fake_save_analysis(**kwargs):
        captured["analysis"] = kwargs
        return {"success": True, "id": 404}

    monkeypatch.delenv("GENERAL_CHAT_PIPELINE", raising=False)
    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(
        pipeline,
        "structured_market_data_query",
        lambda query: captured["structured_queries"].append(query)
        or "## 结构化个股数据\n### 数据摘要\n- 当前价: 1179.99元\n- 最近交易日涨跌幅: -7.813%\n- 今年以来涨跌幅: 93.44%\n- 最新报告期: 2026一季报，归母净利润57.35亿元",
    )
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 公告")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 网页")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 已读取结构化数据")
    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_empty_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_save_message)
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_empty_context)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_analysis)

    events = list(
        chat_service.iter_general_chat_stream_events(
            "300308今年涨跌幅、当前股价、最新财报亏损多少",
            history=[],
            selected_tools=[],
            user_id="u1",
        )
    )
    text = "".join(event.get("content", "") for event in events if event.get("type") == "delta")
    traces = [event for event in events if event.get("type") == "trace"]
    system_context = "\n".join(item["content"] for item in captured["messages"] if item["role"] == "system")

    assert captured["structured_queries"]
    assert "question=300308今年涨跌幅、当前股价、最新财报亏损多少" in captured["structured_queries"][0]
    assert any("structured_market_data" in event["payload"].get("tools", []) for event in traces if event.get("stage") == "tool_plan")
    assert "当前价: 1179.99元" in system_context
    assert "今年以来涨跌幅: 93.44%" in system_context
    assert "已获取结构化实时数据" in text


def test_general_chat_stream_preserves_assistant_history_for_context(monkeypatch):
    from app.services import chat_service, history_service, preference_service, record_service
    import agents.agent_system as agent_system

    captured = {}

    async def fake_session(**kwargs):
        return {"success": True, "session": {"id": 707, "stock_code": None, "stock_name": None}}

    async def fake_empty_context(**kwargs):
        return []

    async def fake_preference_context(db, user_id="default"):
        return ""

    async def fake_save_message(**kwargs):
        return {"success": True, "message": {"id": 1}}

    async def fake_save_analysis(**kwargs):
        return {"success": True, "id": 808}

    class FakeAgentSystem:
        def general_chat_stream(self, user_message, history, selected_tools, session_entity=None):
            captured["history"] = history
            yield {"type": "delta", "content": "回答"}
            yield {"type": "done"}

    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_empty_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_save_message)
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_empty_context)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_analysis)
    monkeypatch.setattr(agent_system, "get_agent_system", lambda: FakeAgentSystem())

    list(
        chat_service.iter_general_chat_stream_events(
            "兴业银锡",
            history=[
                {"role": "user", "content": "分析一下今天银锡矿业"},
                {"role": "assistant", "content": "我识别到 今天银锡矿业，但无法确认对应的 A 股代码，请补充 6 位股票代码。"},
            ],
            selected_tools=[],
            user_id="u1",
        )
    )

    assert captured["history"][:2] == [
        {"role": "user", "content": "分析一下今天银锡矿业"},
        {"role": "assistant", "content": "我识别到 今天银锡矿业，但无法确认对应的 A 股代码，请补充 6 位股票代码。"},
    ]


def test_general_chat_stream_repairs_underplanned_tuojing_stock_analysis(monkeypatch):
    import json

    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings
    from app.services import chat_service, history_service, preference_service, record_service

    captured = {"structured_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=2800,
    )

    class PlannerModel:
        def invoke(self, messages):
            return _Token(
                json.dumps(
                    {
                        "target_type": "single_stock",
                        "targets": ["拓荆科技"],
                        "answer_mode": "stock_analysis",
                        "needs_current_time": False,
                        "needs_web_search": False,
                        "needs_stock_resolution": True,
                        "needs_market_data": False,
                        "needs_financial_data": False,
                        "needs_sentiment": False,
                        "needs_advisor": False,
                        "needs_buffett": False,
                        "stock_mentions": ["拓荆科技"],
                        "stock_codes": [],
                        "topic_type": "stock_investment_judgement",
                        "missing_fields": [],
                        "confidence": 0.86,
                        "reason": "故意漏填工具需求，验证一致性修复。",
                    },
                    ensure_ascii=False,
                )
            )

    class FinalModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("已读取拓荆科技结构化行情")

    async def fake_session(**kwargs):
        return {"success": True, "session": {"id": 505, "stock_code": None, "stock_name": None}}

    async def fake_empty_context(**kwargs):
        return []

    async def fake_preference_context(db, user_id="default"):
        return ""

    async def fake_save_message(**kwargs):
        return {"success": True, "message": {"id": 1}}

    async def fake_save_analysis(**kwargs):
        return {"success": True, "id": 606}

    def fake_create_chat_model(*, streaming=True, **kwargs):
        return FinalModel() if streaming else PlannerModel()

    monkeypatch.delenv("GENERAL_CHAT_PIPELINE", raising=False)
    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", fake_create_chat_model)
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(
        pipeline,
        "structured_market_data_query",
        lambda query: captured["structured_queries"].append(query)
        or "## 结构化个股数据\n股票代码: 688072\n### 行情数据\n拓荆科技实时行情",
    )
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 拓荆科技公告")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 拓荆科技网页")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 已读取拓荆科技结构化数据")
    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_empty_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_save_message)
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_empty_context)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_analysis)

    events = list(
        chat_service.iter_general_chat_stream_events(
            "分析一下拓荆科技这个股票，我想下周一买进",
            history=[],
            selected_tools=[],
            user_id="u1",
        )
    )
    traces = [event for event in events if event.get("type") == "trace"]

    assert captured["structured_queries"]
    assert "target_type=single_stock" in captured["structured_queries"][0]
    assert "target=拓荆科技(688072)" in captured["structured_queries"][0]
    assert any("structured_market_data" in event["payload"].get("tools", []) for event in traces if event.get("stage") == "tool_plan")


def test_general_chat_stream_selection_reply_resumes_previous_stock_candidate(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings
    from app.services import chat_service, history_service, preference_service, record_service

    captured = {"structured_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=2800,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            captured["messages"] = messages
            yield _Token("已读取中微公司结构化行情")

    async def fake_session(**kwargs):
        return {"success": True, "session": {"id": 707, "stock_code": None, "stock_name": None}}

    async def fake_empty_context(**kwargs):
        return []

    async def fake_preference_context(db, user_id="default"):
        return ""

    async def fake_save_message(**kwargs):
        return {"success": True, "message": {"id": 1}}

    async def fake_save_analysis(**kwargs):
        return {"success": True, "id": 808}

    history = [
        {"role": "user", "content": "分析一下中微公司今年的走势"},
        {
            "role": "assistant",
            "content": "我识别到 中微公司今年的走势，但存在多个可能的股票，请选择要分析的股票：\n1. 中微公司(688012) / SH",
        },
    ]

    monkeypatch.delenv("GENERAL_CHAT_PIPELINE", raising=False)
    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(
        pipeline,
        "structured_market_data_query",
        lambda query: captured["structured_queries"].append(query)
        or "## 结构化个股数据\n股票代码: 688012\n### 年内表现\n中微公司今年以来涨跌幅",
    )
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 中微公司公告")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 中微公司网页")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 已读取中微公司结构化数据")
    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_empty_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_save_message)
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_empty_context)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_analysis)

    events = list(chat_service.iter_general_chat_stream_events("1", history=history, selected_tools=[], user_id="u1"))
    traces = [event for event in events if event.get("type") == "trace"]

    assert captured["structured_queries"]
    assert "target=中微公司(688012)" in captured["structured_queries"][0]
    assert "question=中微公司(688012) 分析一下中微公司今年的走势" in captured["structured_queries"][0]
    assert any("structured_market_data" in event["payload"].get("tools", []) for event in traces if event.get("stage") == "tool_plan")


def test_general_chat_stream_selection_reply_uses_candidate_code_without_local_mapping(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.llm_factory import LLMSettings
    from app.services import chat_service, history_service, preference_service, record_service

    captured = {"structured_queries": []}
    settings = LLMSettings(
        provider="openai-compatible",
        model="qwen-test",
        api_key="test-key",
        base_url="https://example.test/v1",
        timeout=180,
        temperature=0.3,
        max_tokens=2800,
    )

    class FakeStreamingModel:
        def stream(self, messages):
            yield _Token("已读取候选股票结构化行情")

    async def fake_session(**kwargs):
        return {"success": True, "session": {"id": 909, "stock_code": None, "stock_name": None}}

    async def fake_empty_context(**kwargs):
        return []

    async def fake_preference_context(db, user_id="default"):
        return ""

    async def fake_save_message(**kwargs):
        return {"success": True, "message": {"id": 1}}

    async def fake_save_analysis(**kwargs):
        return {"success": True, "id": 1001}

    history = [
        {"role": "user", "content": "分析一下虚构公司今年的走势"},
        {
            "role": "assistant",
            "content": "我识别到 虚构公司，但存在多个可能的股票，请选择要分析的股票：\n1. 虚构公司(688888) / SH",
        },
    ]

    monkeypatch.delenv("GENERAL_CHAT_PIPELINE", raising=False)
    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: FakeStreamingModel())
    monkeypatch.setattr(pipeline, "current_time_query", lambda: "当前日期: 2026-06-07")
    monkeypatch.setattr(
        pipeline,
        "structured_market_data_query",
        lambda query: captured["structured_queries"].append(query) or "## 结构化个股数据\n股票代码: 688888",
    )
    monkeypatch.setattr(pipeline, "mx_search_query", lambda query: "MX资讯: 候选公告")
    monkeypatch.setattr(pipeline, "tavily_search_query", lambda query, max_results=None, time_range=None: "Tavily: 候选网页")
    monkeypatch.setattr(pipeline, "run_advisor", lambda prompt, max_answer_chars=None: "advisor: 已读取候选结构化数据")
    monkeypatch.setattr(record_service, "get_or_create_conversation_session", fake_session)
    monkeypatch.setattr(record_service, "get_recent_conversation_context_messages", fake_empty_context)
    monkeypatch.setattr(record_service, "save_conversation_message", fake_save_message)
    monkeypatch.setattr(preference_service, "get_preference_context", fake_preference_context)
    monkeypatch.setattr(history_service, "get_chat_context_messages", fake_empty_context)
    monkeypatch.setattr(history_service, "save_analysis", fake_save_analysis)

    events = list(chat_service.iter_general_chat_stream_events("1", history=history, selected_tools=[], user_id="u1"))
    traces = [event for event in events if event.get("type") == "trace"]

    assert captured["structured_queries"]
    assert "target=虚构公司(688888)" in captured["structured_queries"][0]
    assert any("structured_market_data" in event["payload"].get("tools", []) for event in traces if event.get("stage") == "tool_plan")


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


def test_quality_record_sync_call_uses_registered_event_loop():
    from app.services import quality_record_service

    worker_loop = asyncio.new_event_loop()
    thread = threading.Thread(target=worker_loop.run_forever, daemon=True)
    thread.start()

    async def current_loop_id():
        return id(asyncio.get_running_loop())

    try:
        quality_record_service.set_quality_record_event_loop(worker_loop)
        assert quality_record_service._run_async(current_loop_id()) == id(worker_loop)
    finally:
        if hasattr(quality_record_service, "set_quality_record_event_loop"):
            quality_record_service.set_quality_record_event_loop(None)
        worker_loop.call_soon_threadsafe(worker_loop.stop)
        thread.join(timeout=2)
        worker_loop.close()


@pytest.mark.asyncio
async def test_history_sync_call_rejects_unregistered_async_context():
    from app.services import history_service

    async def noop():
        return "ok"

    history_service.set_history_event_loop(None)
    with pytest.raises(RuntimeError, match="未注册历史记录事件循环"):
        history_service.run_async_history_call(noop())


@pytest.mark.asyncio
async def test_quality_issues_endpoint_awaits_async_service(monkeypatch):
    from app.api import quality

    async def fake_list_quality_issues_async(**kwargs):
        return {"success": True, "items": [{"stock_code": kwargs["stock_code"]}], "total": 1, "days": kwargs["days"]}

    def fail_sync_wrapper(**kwargs):
        raise AssertionError("async endpoint must not call sync quality query wrapper")

    monkeypatch.setattr(quality, "list_quality_issues", fail_sync_wrapper, raising=False)
    monkeypatch.setattr(quality, "list_quality_issues_async", fake_list_quality_issues_async, raising=False)

    result = await quality.get_quality_issues(stock_code="600036", days=3, limit=5)

    assert result["code"] == 0
    assert result["data"]["items"] == [{"stock_code": "600036"}]
    assert result["data"]["total"] == 1
    assert result["data"]["days"] == 3


@pytest.mark.asyncio
async def test_financial_holders_runs_sync_market_service_off_event_loop(monkeypatch):
    from app.api import financial

    caller_thread_id = threading.get_ident()
    service_thread_ids = []

    def fake_get_stock_holders(code):
        service_thread_ids.append(threading.get_ident())
        return {"success": True, "stock_code": code}

    monkeypatch.setattr(financial.market_service, "get_stock_holders", fake_get_stock_holders)
    monkeypatch.setattr(financial, "mx_result_to_http", lambda result: result)

    result = await financial.get_top_holders("600036")

    assert result == {"success": True, "stock_code": "600036"}
    assert service_thread_ids
    assert service_thread_ids[0] != caller_thread_id


@pytest.mark.asyncio
async def test_chat_session_list_returns_conversation_summary(monkeypatch):
    from datetime import datetime

    from app.services import history_service

    class FakeSession:
        id = 88
        title = "旧标题"
        stock_code = None
        stock_name = None
        updated_at = datetime(2026, 6, 8, 18, 42, 34)

    class FakeMessage:
        def __init__(self, id, role, content, created_at):
            self.id = id
            self.role = role
            self.content = content
            self.created_at = created_at

    class FakeScalarResult:
        def __init__(self, items=None, one=None, scalar_value=None):
            self._items = items or []
            self._one = one
            self._scalar_value = scalar_value

        def scalars(self):
            return self

        def all(self):
            return self._items

        def scalar(self):
            return self._scalar_value

        def scalar_one_or_none(self):
            return self._one

    first_user = FakeMessage(1, "user", "招商银行最近股东情况如何？", datetime(2026, 6, 8, 18, 40, 0))
    recent_messages = [
        FakeMessage(3, "user", "继续分析", datetime(2026, 6, 8, 18, 42, 0)),
        FakeMessage(2, "assistant", "这是上一轮回答", datetime(2026, 6, 8, 18, 41, 0)),
    ]

    class FakeDb:
        def __init__(self):
            self.calls = 0

        async def execute(self, stmt):
            self.calls += 1
            if self.calls == 1:
                return FakeScalarResult(items=[FakeSession()])
            if self.calls == 2:
                return FakeScalarResult(scalar_value=1)
            if self.calls == 3:
                return FakeScalarResult(one=first_user)
            if self.calls == 4:
                return FakeScalarResult(items=recent_messages)
            raise AssertionError(f"unexpected query #{self.calls}")

    monkeypatch.setattr(history_service, "async_session_factory", lambda: _AsyncContext(FakeDb()))

    result = await history_service.get_chat_session_list(user_id="2", limit=20)

    assert result["success"] is True
    assert result["total"] == 1
    assert result["items"] == [
        {
            "source_type": "conversation_session",
            "source_id": "88",
            "analysis_type": "chat",
            "title": "招商银行最近股东情况",
            "snippet": "助手: 这是上一轮回答\n用户: 继续分析",
            "created_at": "2026-06-08T18:42:34",
            "stock_code": None,
            "stock_name": None,
            "extra": {
                "session_id": 88,
                "first_user_message_id": 1,
            },
        }
    ]


class _Token:
    def __init__(self, text):
        self.text = text
        self.content = text


class _ToolMessage:
    def __init__(self, content):
        self.content = content
        self.content_blocks = [{"type": "text", "text": content}]


class _FakeMarketService:
    @staticmethod
    def query_financial_data(query):
        return {
            "success": True,
            "query": query,
            "tables": [
                {
                    "name": "generic",
                    "fieldnames": ["指标", "数值"],
                    "rows": [{"指标": "查询", "数值": query}],
                }
            ],
        }

    @staticmethod
    def get_stock_quote(code):
        return {
            "success": True,
            "query": f"{code} 最新价 涨跌幅",
            "tables": [
                {
                    "name": "quote",
                    "fieldnames": ["指标", "数值"],
                    "rows": [{"指标": "最新价", "数值": "18.88"}, {"指标": "涨跌幅", "数值": "2.31%"}],
                }
            ],
        }

    @staticmethod
    def get_stock_financial(code):
        return {
            "success": True,
            "query": f"{code} 净资产收益率",
            "tables": [
                {
                    "name": "financial",
                    "fieldnames": ["指标", "数值"],
                    "rows": [{"指标": "净资产收益率", "数值": "12.5%"}],
                }
            ],
        }

    @staticmethod
    def get_stock_profile(code):
        return {
            "success": True,
            "query": f"{code} 主营业务",
            "tables": [
                {
                    "name": "profile",
                    "fieldnames": ["项目", "内容"],
                    "rows": [{"项目": "主营业务", "内容": "电子元件"}],
                }
            ],
        }

    @staticmethod
    def get_stock_holders(code):
        return {
            "success": True,
            "query": f"{code} 十大股东",
            "tables": [
                {
                    "name": "holders",
                    "fieldnames": ["股东", "持股比例"],
                    "rows": [{"股东": "十大股东A", "持股比例": "5%"}],
                }
            ],
        }

    @staticmethod
    def get_index_quote(index_name):
        return {
            "success": True,
            "query": f"{index_name} 最新点位 涨跌幅",
            "tables": [
                {
                    "name": "index",
                    "fieldnames": ["指标", "数值"],
                    "rows": [{"指标": "涨跌幅", "数值": "1.2%"}],
                }
            ],
        }

    @staticmethod
    def get_sector_quote(sector_name):
        return {
            "success": True,
            "query": f"{sector_name}板块最新行情",
            "tables": [
                {
                    "name": "sector",
                    "fieldnames": ["指标", "数值"],
                    "rows": [{"指标": "涨跌幅", "数值": "2.1%"}],
                }
            ],
        }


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
