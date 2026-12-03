"""阶段 7 快通道落地项单测：免责注入 / 实体继承 / 失败话术 / 惰性调度 / 手册 / 确定性块。

全部离线（不联网、不调 LLM），模型与工具均用 fake 替换。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from agents.langchain_runtime.disclaimer import DISCLAIMER_TEXT, ensure_disclaimer, has_disclaimer
from agents.langchain_runtime.general_chat import manual as manual_module
from agents.langchain_runtime.general_chat import pipeline
from agents.langchain_runtime.general_chat.entities import StockEntity
from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, build_evidence
from agents.langchain_runtime.general_chat.executor import execute_tool_plan
from agents.langchain_runtime.general_chat.planner import PlannerDecision
from agents.langchain_runtime.general_chat.scoring_context import build_scoring_context
from agents.langchain_runtime.general_chat.sufficiency import satisfied_slots
from agents.langchain_runtime.general_chat.tool_plan import ToolPlanResult, ToolStep


class _Token:
    def __init__(self, text):
        self.text = text
        self.content = text


class _FakeModel:
    def __init__(self, text):
        self._text = text

    def stream(self, messages):
        yield _Token(self._text)

    def invoke(self, messages):
        return _Token(self._text)


def _patch_llm(monkeypatch, text):
    settings = SimpleNamespace(provider="fake", model="fake", temperature=0.3, max_tokens=100)
    monkeypatch.setattr(pipeline, "resolve_llm_settings", lambda **kwargs: settings)
    monkeypatch.setattr(pipeline, "create_chat_model", lambda **kwargs: _FakeModel(text))
    monkeypatch.setattr(pipeline, "llm_start_event", lambda *a, **k: {"type": "trace", "stage": "llm_start"})
    monkeypatch.setattr(
        pipeline, "llm_done_event", lambda *a, **k: {"type": "trace", "stage": "llm_done"}
    )
    return settings


def _deltas(events):
    return "".join(event.get("content") or "" for event in events if event.get("type") == "delta")


# ---------- #30 免责注入 ----------


def test_ensure_disclaimer_appends_once():
    assert has_disclaimer(ensure_disclaimer("结论：观察"))
    assert ensure_disclaimer("结论：观察") == ensure_disclaimer(ensure_disclaimer("结论：观察"))


def test_ensure_disclaimer_keeps_existing_text():
    text = "结论：观察。以上内容仅供参考，不构成投资建议。"
    assert ensure_disclaimer(text) == text


def test_pipeline_injects_disclaimer_when_model_omits(monkeypatch):
    _patch_llm(monkeypatch, "结论：保持观察。")
    decision = PlannerDecision(target_type="concept", answer_shape="chat", slots=[], confidence=0.9)
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *a, **k: decision)
    monkeypatch.setattr(pipeline, "route_message", lambda message: _route("analysis"))

    events = list(pipeline.general_chat_stream("什么是分散投资", [], selected_tools=[]))

    assert DISCLAIMER_TEXT in _deltas(events)


def test_pipeline_does_not_duplicate_disclaimer(monkeypatch):
    _patch_llm(monkeypatch, "结论：观察。以上内容仅供参考，不构成投资建议。")
    decision = PlannerDecision(target_type="concept", answer_shape="chat", slots=[], confidence=0.9)
    monkeypatch.setattr(pipeline, "plan_general_chat", lambda *a, **k: decision)
    monkeypatch.setattr(pipeline, "route_message", lambda message: _route("analysis"))

    events = list(pipeline.general_chat_stream("什么是分散投资", [], selected_tools=[]))

    assert _deltas(events).count(DISCLAIMER_TEXT) == 1


def test_direct_answer_skips_planner_and_tools(monkeypatch):
    _patch_llm(monkeypatch, "市盈率是市值与净利润的比值。")

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("直答不应进入规划器")

    monkeypatch.setattr(pipeline, "plan_general_chat", forbidden_planner)
    monkeypatch.setattr(pipeline, "route_message", lambda message: _route("concept"))

    events = list(pipeline.general_chat_stream("什么是市盈率", [], selected_tools=[]))

    assert "市盈率" in _deltas(events)
    assert any(event.get("stage") == "route" for event in events if event.get("type") == "trace")


# ---------- #25 实体继承 ----------


def test_session_reference_inherits_entity(monkeypatch):
    entity = StockEntity(code="600519", name="贵州茅台", confidence=0.85, source="session")
    captured = {}

    def fake_plan(message, history, selected_tools=None):
        captured["message"] = message
        return PlannerDecision(target_type="general_chat", answer_shape="chat", confidence=0.4)

    monkeypatch.setattr(pipeline, "plan_general_chat", fake_plan)
    monkeypatch.setattr(pipeline, "route_message", lambda message: _route("analysis"))
    _patch_llm(monkeypatch, "回答")

    list(pipeline.general_chat_stream("它现在多少钱", [], selected_tools=[], session_entity=entity))

    assert "600519" in captured["message"]


def test_session_reference_ignored_when_message_has_own_target(monkeypatch):
    entity = StockEntity(code="600519", name="贵州茅台", confidence=0.85, source="session")
    captured = {}

    def fake_plan(message, history, selected_tools=None):
        captured["message"] = message
        return PlannerDecision(target_type="general_chat", answer_shape="chat", confidence=0.4)

    monkeypatch.setattr(pipeline, "plan_general_chat", fake_plan)
    monkeypatch.setattr(pipeline, "route_message", lambda message: _route("analysis"))
    _patch_llm(monkeypatch, "回答")

    list(pipeline.general_chat_stream("那比亚迪呢", [], selected_tools=[], session_entity=entity))

    assert captured["message"] == "那比亚迪呢"


def test_entity_from_history_picks_recent_code():
    history = [
        {"role": "user", "content": "分析一下 600519"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "它还能拿吗"},
    ]
    entity = pipeline._entity_from_history(history)
    assert entity is not None and entity.code == "600519"


def test_entity_from_history_returns_none_without_code():
    assert pipeline._entity_from_history([{"role": "user", "content": "你好"}]) is None


def test_other_word_is_not_treated_as_anaphora():
    entity = StockEntity(code="600519", name="贵州茅台", confidence=0.85, source="session")
    message, label = pipeline._apply_session_reference("其他板块怎么样", entity)
    assert message == "其他板块怎么样"
    assert label == ""


# ---------- #26 失败话术 ----------


def test_tool_failure_carries_hint_into_gaps():
    result = ToolExecutionResult(
        tool="structured_market_data",
        output="structured_market_data 查询失败: timeout",
        status="error",
        error="timeout",
        hint="行情接口受限，已尝试备用源",
    )
    evidence = build_evidence([result])
    assert any("备用源" in gap for gap in evidence[0].gaps)


def test_executor_fills_hint_on_failure():
    plan = ToolPlanResult(steps=[ToolStep(tool="mx_search", input="x")])

    def boom(query):
        raise RuntimeError("network down")

    results = execute_tool_plan(plan, "问题", {"mx_search": boom})
    assert results[0].status == "error"
    assert results[0].hint


# ---------- #54 惰性调度 ----------


def _plan_with_lazy():
    return ToolPlanResult(
        steps=[
            ToolStep(tool="current_time", required=True),
            ToolStep(tool="structured_market_data", input="target_type=single_stock; target=600519"),
        ],
        lazy_steps=[ToolStep(tool="mx_search", input="600519 资讯")],
    )


def _funcs(structured_output, calls):
    def structured(query):
        calls.append("structured_market_data")
        return structured_output

    def mx(query):
        calls.append("mx_search")
        return "### 资讯一\n内容\n### 资讯二\n内容\n### 资讯三\n内容"

    return {
        "current_time": lambda query: "当前日期: 2026-12-03",
        "structured_market_data": structured,
        "mx_search": mx,
    }


def test_lazy_step_skipped_when_must_evidence_sufficient():
    calls: list[str] = []
    events: list[dict] = []
    output = (
        "### 行情数据\n| 最新价 | 涨跌幅 |\n|---|---|\n| 10.0 | 1.2 |\n"
        "### 财务指标\n| 报告期 | 净利润 |\n|---|---|\n| 2026-09-30 | 3.2 |\n"
    )
    results = execute_tool_plan(_plan_with_lazy(), "600519 多少钱", _funcs(output, calls), events.append)

    assert "mx_search" not in calls
    assert not any(item.tool == "mx_search" for item in results)
    assert any(event.get("name") == "tool_call_skipped" for event in events)


def test_lazy_step_runs_when_must_evidence_insufficient():
    calls: list[str] = []
    results = execute_tool_plan(_plan_with_lazy(), "600519 多少钱", _funcs("未获取 行情数据: 接口异常", calls))

    assert "mx_search" in calls
    assert any(item.tool == "mx_search" for item in results)


def test_lazy_step_runs_when_only_quote_available():
    """只有行情、没有财务时，资讯补查仍要执行，避免仅凭价格下结论。"""
    calls: list[str] = []
    output = "### 行情数据\n| 最新价 | 涨跌幅 |\n|---|---|\n| 10.0 | 1.2 |"
    execute_tool_plan(_plan_with_lazy(), "600519 多少钱", _funcs(output, calls))

    assert "mx_search" in calls


def test_lazy_disabled_by_env(monkeypatch):
    monkeypatch.setenv("GENERAL_CHAT_LAZY_TOOLS", "0")
    calls: list[str] = []
    output = "### 行情数据\n| 最新价 | 涨跌幅 |\n|---|---|\n| 10.0 | 1.2 |"
    execute_tool_plan(_plan_with_lazy(), "600519 多少钱", _funcs(output, calls))

    assert "mx_search" in calls


def test_satisfied_slots_requires_price_and_change():
    ok = ToolExecutionResult(
        tool="structured_market_data", output="### 行情数据\n| 最新价 | 涨跌幅 |\n|---|---|\n| 10.0 | 1.2 |"
    )
    partial = ToolExecutionResult(tool="structured_market_data", output="### 行情数据\n| 最新价 |\n|---|\n| 10.0 |")
    assert "quote" in satisfied_slots([ok])
    assert "quote" not in satisfied_slots([partial])


def test_satisfied_slots_ignores_gap_results():
    gap = ToolExecutionResult(tool="structured_market_data", output="查询失败: 接口异常", status="error")
    assert satisfied_slots([gap]) == set()


# ---------- #42 手册按需加载 ----------


def test_manual_not_loaded_for_quick_quote():
    assert manual_module.load_manual("quick_quote", ["quote"]) == ""


def test_manual_loaded_for_stock_analysis():
    text = manual_module.load_manual("stock_analysis", ["quote", "financial"])
    assert "Step 0" in text or "个股分析流程" in text


def test_manual_cached_by_mtime():
    first = manual_module.load_manual("stock_analysis", [])
    cached = manual_module._CACHE.get("01-analysis-flow.md")
    second = manual_module.load_manual("stock_analysis", [])
    assert first == second
    assert cached is not None


# ---------- #15r 确定性块 ----------


def test_scoring_context_parses_markdown_sections():
    result = ToolExecutionResult(
        tool="structured_market_data",
        output=(
            "## 结构化个股数据\n股票代码: 600519\n"
            "### 行情数据\n#### 行情\n| 最新价 | 涨跌幅 | 市盈率-动态 | 换手率 |\n|---|---|---|---|\n"
            "| 1500.0 | 1.5 | 30.2 | 1.1 |\n"
            "### 财务指标\n#### 指标\n| 净资产收益率(ROE) | 归属母公司净利润增长率 |\n|---|---|\n"
            "| 25.3 | 12.0 |\n"
        ),
    )
    context = build_scoring_context([result])
    assert "确定性结论块" in context
    assert "综合评分" in context


def test_scoring_context_empty_without_structured_result():
    assert build_scoring_context([]) == ""
    assert build_scoring_context([ToolExecutionResult(tool="mx_search", output="资讯")]) == ""


def _route(kind):
    return SimpleNamespace(kind=kind, needs_tools=kind not in {"chat", "concept"}, confidence=0.9, reason="test")
