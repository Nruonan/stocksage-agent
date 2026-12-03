"""代码审查（对话流转/多智能体/推荐）修复的回归用例。

覆盖：风险门流式降级、error 事件协议、会话锁互斥、缺口判定、标的上下文剥离。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR, PROJECT_ROOT / "agents"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from agents.langchain_runtime.core.events import (
    HARD_ERROR_CODE,
    SOFT_ERROR_CODES,
    error_event,
    to_ndjson_event,
)
from agents.langchain_runtime.deep_research.synthesizer import (
    RiskGateStreamer,
    downgrade_buy_words,
    enforce_risk_gate,
)
from agents.langchain_runtime.general_chat.entities import (
    extract_stock_codes,
    find_stock_code_in_history,
    split_stock_prefix,
)
from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, looks_like_tool_failure
from agents.langchain_runtime.general_chat.sufficiency import is_usable


# ---------------------------------------------------------------------------
# 风险门：流式降级必须发生在 yield 之前，且不能按长度切片补发
# ---------------------------------------------------------------------------

_BLOCKED_RISK = {"can_buy": False, "blocked_reasons": ["评分卡数据覆盖率仅 45%"]}
_SOURCE = "当前价位可以买入，建议分两批建仓。强烈推荐重仓。"
_EXPECTED = "当前价位可以观察，建议分两批建仓。谨慎观察轻仓。"


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 4, 5, 7, len(_SOURCE)])
def test_risk_gate_streamer_survives_chunk_boundaries(chunk_size):
    gate = RiskGateStreamer(_BLOCKED_RISK)
    parts = []
    for start in range(0, len(_SOURCE), chunk_size):
        parts.append(gate.feed(_SOURCE[start : start + chunk_size]))
    parts.append(gate.flush())

    assert "".join(parts) == _EXPECTED


def test_risk_gate_streamer_is_length_preserving():
    gate = RiskGateStreamer(_BLOCKED_RISK)
    out = gate.feed(_SOURCE) + gate.flush()
    assert len(out) == len(_SOURCE)


def test_risk_gate_streamer_passthrough_when_can_buy():
    gate = RiskGateStreamer({"can_buy": True})
    assert gate.feed(_SOURCE) == _SOURCE
    assert gate.flush() == ""


def test_enforce_risk_gate_appends_notice_without_slicing():
    """最终校验只追加提示：返回 (全文, 提示)，不再让调用方按长度切片。"""
    gated = downgrade_buy_words(_SOURCE)
    final, notice = enforce_risk_gate(gated, _BLOCKED_RISK)

    assert notice
    assert final == gated + notice
    assert "风险门" in notice
    # 已降级的正文不会被重复拼接
    assert final.count("建仓。") == 1


def test_enforce_risk_gate_noop_when_can_buy():
    assert enforce_risk_gate("结论：可关注。", {"can_buy": True}) == ("结论：可关注。", "")


# ---------------------------------------------------------------------------
# error 事件协议：必须带 code 与 message
# ---------------------------------------------------------------------------


def test_error_event_carries_code_and_message():
    event = error_event("budget_exhausted", "今日深度分析次数已用完", stage="budget")

    assert event["type"] == "error"
    assert event["code"] == "budget_exhausted"
    assert event["message"] == "今日深度分析次数已用完"
    assert event["stage"] == "budget"
    assert event["code"] in SOFT_ERROR_CODES


@pytest.mark.parametrize("code, message", [("", "x"), ("x", "")])
def test_error_event_rejects_empty_fields(code, message):
    with pytest.raises(ValueError):
        error_event(code, message)


def test_runtime_stage_failed_uses_hard_error_code():
    mapped = to_ndjson_event({"name": "runtime.stage.failed", "stage": "planning", "content": "规划失败"})

    assert mapped["code"] == HARD_ERROR_CODE
    assert mapped["message"] == "规划失败"


# ---------------------------------------------------------------------------
# 会话锁：acquire 与锁表维护同锁，清理不得弹出在用条目
# ---------------------------------------------------------------------------


def test_session_lock_is_exclusive_and_reclaimed():
    from app.services import chat_service

    first = chat_service._acquire_session_lock(9_000_001)
    assert first is not None
    assert chat_service._acquire_session_lock(9_000_001) is None

    chat_service._release_session_lock(first)
    assert 9_000_001 not in chat_service._SESSION_LOCKS


def test_session_lock_survives_concurrent_cleanup():
    from app.services import chat_service

    failures: list[int] = []

    def worker(index: int) -> None:
        for _ in range(200):
            lock = chat_service._acquire_session_lock(9_100_000 + index)
            if lock is None:
                failures.append(index)
                continue
            chat_service._release_session_lock(lock)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(48)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert len(chat_service._SESSION_LOCKS) == 0


# ---------------------------------------------------------------------------
# 缺口判定：只认行首失败前缀，不扫全文
# ---------------------------------------------------------------------------


def test_news_body_is_not_a_data_gap():
    news = (
        "## 妙想资讯\n"
        "### 1. 某公司重整失败公告\n"
        "正文提到未找到相关公告摘要，属公司自身经营事项。\n"
        "### 2. 行业景气度回升\n"
    )
    assert looks_like_tool_failure(news) is False


@pytest.mark.parametrize(
    "output",
    [
        "未获取 财务指标: 接口超时",
        "错误：工具 structured_market_data 不可用。",
        "查询失败: timeout",
        "Tavily 联网搜索异常: timeout",
        "## 资讯搜索结果\n查询: 半导体\n错误: 状态码 401 - unauthorized",
    ],
)
def test_failure_prefixes_are_detected(output):
    assert looks_like_tool_failure(output) is True


def test_sufficiency_ignores_news_with_gap_words():
    result = ToolExecutionResult(
        tool="mx_search",
        output="## 资讯\n某公司重整失败\n未找到相关公告摘要\n行业新闻第三条\n",
    )
    assert is_usable(result) is True


# ---------------------------------------------------------------------------
# 个股页上下文前缀：剥离后不得污染标的解析
# ---------------------------------------------------------------------------


def test_split_stock_prefix_extracts_context_entity():
    body, entity = split_stock_prefix("[股票: 贵州茅台(600519)] 比亚迪呢")

    assert body == "比亚迪呢"
    assert entity is not None
    assert (entity.code, entity.name) == ("600519", "贵州茅台")


def test_split_stock_prefix_passthrough_without_prefix():
    body, entity = split_stock_prefix("比亚迪呢")

    assert body == "比亚迪呢"
    assert entity is None


# ---------------------------------------------------------------------------
# 代码识别：覆盖科创板/北交所，且历史回填与快通道同源
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("600519 怎么样", ["600519"]),
        ("688012 中微公司", ["688012"]),
        ("830799 艾融软件", ["830799"]),
        ("430047 诺思兰德", ["430047"]),
        ("600519比亚迪", ["600519"]),
    ],
)
def test_extract_stock_codes_covers_all_boards(text, expected):
    assert extract_stock_codes(text) == expected


def test_history_backfill_uses_shared_helper():
    history = [
        {"role": "user", "content": "分析一下 688012"},
        {"role": "assistant", "content": "中微公司..."},
        {"role": "user", "content": "它财务怎么样"},
    ]
    assert find_stock_code_in_history(history) == "688012"


# ---------------------------------------------------------------------------
# 推荐路由护栏：带标的（或来自个股页）的问句不得进选股引擎
# ---------------------------------------------------------------------------


def _patch_pipeline_for_route(monkeypatch):
    from agents.langchain_runtime.general_chat import pipeline
    from agents.langchain_runtime.general_chat.planner import PlannerDecision
    from agents.langchain_runtime.general_chat.tool_plan import ToolPlanResult

    recommend_calls: list[str] = []
    monkeypatch.setattr(
        pipeline,
        "_stream_recommendation",
        lambda message, history: recommend_calls.append(message) or iter(()),
    )
    monkeypatch.setattr(
        pipeline,
        "plan_general_chat",
        lambda *args, **kwargs: PlannerDecision(target_type="single_stock", confidence=0.9),
    )
    monkeypatch.setattr(
        pipeline,
        "build_tool_plan",
        lambda *args, **kwargs: ToolPlanResult(needs_clarification=True, clarification="停止"),
    )
    return pipeline, recommend_calls


def test_pipeline_keeps_stock_page_question_out_of_screener(monkeypatch):
    pipeline, recommend_calls = _patch_pipeline_for_route(monkeypatch)

    events = list(pipeline.general_chat_stream("[股票: 贵州茅台(600519)] 值得买吗", []))

    assert recommend_calls == []
    assert any(event.get("stage") == "route" and "路由修正" in event.get("content", "") for event in events)


def test_pipeline_routes_pure_screening_question_to_screener(monkeypatch):
    pipeline, recommend_calls = _patch_pipeline_for_route(monkeypatch)

    list(pipeline.general_chat_stream("推荐几只半导体股票", []))

    assert recommend_calls == ["推荐几只半导体股票"]
