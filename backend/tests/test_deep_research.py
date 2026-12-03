"""阶段 5（深通道 #19~#23）单测：预算闸门 / 仲裁规则 / 红队反驳 / 板块覆盖率 / 编排器事件流。

全部离线（不联网、不调 LLM）：编排器通过 monkeypatch 替换分析师采集与 LLM 流，
验证事件顺序、降级矩阵与 WS 交付层分支。
"""

import sys
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from agents.langchain_runtime.deep_research import budget as deep_budget
from agents.langchain_runtime.deep_research.analysts import AnalystResult
from agents.langchain_runtime.deep_research.arbitration import (
    merge_conclusion_conflicts,
    resolve_conflict,
)
from agents.langchain_runtime.deep_research.board import EvidenceBoard
from agents.langchain_runtime.deep_research.prompts import reviewer_challenges_from_board
from agents.langchain_runtime.deep_research.state import Conflict, ResearchBrief


# ---------------------------------------------------------------------------
# #21 预算
# ---------------------------------------------------------------------------

def test_deadline_normalize_clamps_range():
    assert deep_budget.normalize_deadline(None) == deep_budget.DEFAULT_DEADLINE_SECONDS
    assert deep_budget.normalize_deadline(10) == 30
    assert deep_budget.normalize_deadline(9999) == deep_budget.MAX_DEADLINE_SECONDS


def test_quota_counts_per_user_per_day(monkeypatch):
    # record_usage 的下标写法依赖 defaultdict 语义，测试用同样的容器替换
    monkeypatch.setattr(deep_budget, "_daily_usage", defaultdict(dict))
    user = "quota-test-user"
    allowed, remaining = deep_budget.check_quota(user)
    assert allowed and remaining == deep_budget.DAILY_QUOTA_PER_USER
    for _ in range(deep_budget.DAILY_QUOTA_PER_USER):
        deep_budget.record_usage(user)
    allowed, remaining = deep_budget.check_quota(user)
    assert not allowed and remaining == 0
    # 其他用户不受影响
    other_allowed, other_remaining = deep_budget.check_quota("someone-else")
    assert other_allowed and other_remaining == deep_budget.DAILY_QUOTA_PER_USER


# ---------------------------------------------------------------------------
# #21 仲裁 R1~R4（数值冲突禁止 LLM 选数）
# ---------------------------------------------------------------------------

def _conflict(values: list[dict]) -> Conflict:
    return Conflict(field="pe_ttm", values=values)


def test_arbitration_r1_reliability_wins():
    resolved = resolve_conflict(
        _conflict(
            [
                {"producer": "a", "value": 10.0, "reliability": "B", "as_of": "2026-06-01", "source": "mx"},
                {"producer": "b", "value": 99.0, "reliability": "A", "as_of": "2026-06-02", "source": "akshare"},
            ]
        )
    )
    assert resolved.rule == "R1_reliability"
    assert resolved.resolution == 99.0


def test_arbitration_r2_as_of_wins_when_same_grade():
    resolved = resolve_conflict(
        _conflict(
            [
                {"producer": "a", "value": 10.0, "reliability": "A", "as_of": "2026-06-01", "source": "akshare"},
                {"producer": "b", "value": 20.0, "reliability": "A", "as_of": "2026-06-05", "source": "akshare"},
            ]
        )
    )
    assert resolved.rule == "R2_as_of"
    assert resolved.resolution == 20.0


def test_arbitration_r3_structured_source_wins():
    resolved = resolve_conflict(
        _conflict(
            [
                {"producer": "a", "value": 10.0, "reliability": "B", "as_of": "", "source": "mx_search"},
                {"producer": "b", "value": 30.0, "reliability": "B", "as_of": "", "source": "akshare:spot"},
            ]
        )
    )
    assert resolved.rule == "R3_structured_source"
    assert resolved.resolution == 30.0


def test_arbitration_r4_keeps_first_when_tied():
    resolved = resolve_conflict(
        _conflict(
            [
                {"producer": "a", "value": 10.0, "reliability": "C", "as_of": "", "source": "unknown"},
                {"producer": "b", "value": 25.0, "reliability": "C", "as_of": "", "source": "unknown"},
            ]
        )
    )
    assert resolved.rule == "R4_first_kept"
    assert resolved.resolution == 10.0


def test_conclusion_conflicts_reduced_confidence_not_merged():
    results = [
        AnalystResult(agent="fundamental", status="ok", verdict="基本面偏多", confidence=0.8),
        AnalystResult(agent="technical", status="ok", verdict="技术面偏空", confidence=0.7),
    ]
    divergence = merge_conclusion_conflicts(results)
    assert divergence["divergence"] is True
    assert divergence["bullish_dims"] == ["fundamental"]
    assert divergence["bearish_dims"] == ["technical"]
    assert divergence["confidence"] == 0.65  # (0.8+0.7)/2 - 0.1


# ---------------------------------------------------------------------------
# #19 黑板：覆盖 / 冲突检测 / 引用纪律
# ---------------------------------------------------------------------------

def test_board_assigns_ids_and_coverage():
    brief = ResearchBrief(code="600519", required_dims=["fundamental", "technical"], optional_dims=[])
    board = EvidenceBoard(brief)
    ids = board.write("fundamental", [{"field": "roe", "value": 30.0, "source": "akshare:financial", "reliability": "A"}])
    assert ids == ["E1"]
    ids2 = board.write(
        "technical",
        [{"field": "close", "value": 1481.0, "source": "local_calc:indicators", "reliability": "A"}],
    )
    assert ids2 == ["E2"]
    results = [
        AnalystResult(agent="fundamental", status="ok"),
        AnalystResult(agent="technical", status="partial"),
    ]
    coverage = board.coverage(results)
    assert coverage == {"fundamental": "ok", "technical": "partial"}


def test_board_detects_numeric_conflict_same_field():
    brief = ResearchBrief(code="600519", required_dims=[], optional_dims=[])
    board = EvidenceBoard(brief)
    board.write("fundamental", [{"field": "pe_ttm", "value": 20.0, "source": "akshare:spot", "reliability": "A"}])
    board.write("sentiment", [{"field": "pe_ttm", "value": 60.0, "source": "mx_search", "reliability": "B"}])
    conflicts = board.detect_conflicts()
    assert len(conflicts) == 1
    assert conflicts[0].field == "pe_ttm"


def test_board_no_conflict_within_tolerance():
    brief = ResearchBrief(code="600519", required_dims=[], optional_dims=[])
    board = EvidenceBoard(brief)
    board.write("fundamental", [{"field": "pe_ttm", "value": 20.0, "source": "akshare:spot", "reliability": "A"}])
    board.write("sentiment", [{"field": "pe_ttm", "value": 21.5, "source": "mx_search", "reliability": "B"}])
    assert board.detect_conflicts() == []


# ---------------------------------------------------------------------------
# 红队（与估值互不可见：只读证据快照与结论摘要）
# ---------------------------------------------------------------------------

def test_reviewer_flags_low_confidence_dims():
    snapshot = [{"id": "E1", "field": "roe", "value": 30.0}]
    verdicts = [{"dim": "fundamental", "status": "failed", "confidence": 0.2, "verdict": "数据缺失"}]
    challenges = reviewer_challenges_from_board(snapshot, verdicts)
    assert any(c["type"] == "evidence_gap" and c["target"] == "fundamental" for c in challenges)


def test_reviewer_flags_overconfidence_with_few_evidence():
    snapshot = [{"id": "E1", "field": "close", "value": 10.0}]
    verdicts = [
        {"dim": "fundamental", "status": "ok", "confidence": 0.8, "verdict": "偏多"},
        {"dim": "technical", "status": "ok", "confidence": 0.8, "verdict": "偏多"},
    ]
    challenges = reviewer_challenges_from_board(snapshot, verdicts)
    assert any(c["type"] == "overconfidence" for c in challenges)


# ---------------------------------------------------------------------------
# #22/#23 编排器事件流（替换分析师与 LLM，验证事件顺序与降级）
# ---------------------------------------------------------------------------

def _patch_pipeline(monkeypatch, results: list[AnalystResult], llm_text: str = "报告正文"):
    """替换 Batch1 分析师与 Synthesizer 的 LLM，离线驱动 deep_research_stream。"""
    import agents.langchain_runtime.deep_research.orchestrator as orch

    monkeypatch.setattr(orch, "run_batch1_analysts", lambda code, dims, max_workers=3: results)
    monkeypatch.setattr(orch, "reviewer_challenges_from_board", lambda snapshot, verdicts: [])

    class _FakeLLM:
        def stream(self, prompt):
            yield type("Chunk", (), {"content": llm_text})()

    monkeypatch.setattr(orch, "create_chat_model", lambda **kwargs: _FakeLLM())
    return orch


def test_orchestrator_happy_path_event_order(monkeypatch):
    results = [
        AnalystResult(
            agent="fundamental",
            status="ok",
            verdict="基本面数据已采集",
            confidence=0.8,
            evidence=[
                {"field": "最新价", "value": 1481.78, "source": "akshare:spot", "reliability": "A", "category": "quote", "summary": "最新价 1481.78"},
            ],
            payload={
                "quote": {"success": True, "tables": [{"rows": [{"最新价": 1481.78, "市盈率-动态": 22.5, "换手率": 0.6, "涨跌幅": 0.5}]}]},
                "financial": {"success": True, "metrics": {"净资产收益率(ROE)": 30.0}},
                "profile": {"success": True, "tables": [{"rows": [{"行业": "白酒"}]}]},
            },
        ),
        AnalystResult(
            agent="technical",
            status="ok",
            verdict="技术面偏多（看多 2 vs 看空 1）",
            confidence=0.7,
            evidence=[],
            payload={
                "indicators": {"success": True, "klines": [{"收盘": p} for p in range(100, 160, 1)]},
                "signals": [{"type": "bullish", "name": "均线多头"}],
            },
        ),
    ]
    orch = _patch_pipeline(monkeypatch, results, llm_text="综合结论")
    events = list(
        orch.deep_research_stream(code="600519", question="深度分析", user_id="orch-test", deadline_seconds=30)
    )
    types = [e["type"] for e in events]
    assert types[0] == "status"  # deep_start
    assert "delta" in types
    assert types[-1] == "telemetry"  # deep_completed
    agent_events = [e for e in events if e["type"] == "trace" and e.get("stage") == "agent"]
    assert agent_events, "应包含分析师启动/完成 trace"
    assert events[-1]["payload"]["llm_ok"] is True
    assert events[-1]["payload"]["coverage"]["fundamental"] == "ok"


def test_orchestrator_quota_rejected(monkeypatch):
    orch = _patch_pipeline(monkeypatch, [])
    monkeypatch.setattr(
        deep_budget, "check_quota", lambda user_id: (False, 0), raising=False
    )
    events = list(orch.deep_research_stream(code="600519", question="x", user_id="quota-user"))
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "每日 10 次" in events[0]["content"]


def test_orchestrator_all_required_dims_missing_no_llm(monkeypatch):
    results = [AnalystResult(agent="fundamental", status="failed", verdict="失败", confidence=0.0, gaps=["x"])]
    orch = _patch_pipeline(monkeypatch, results)
    called = {"llm": False}

    def _boom():
        called["llm"] = True
        raise AssertionError("必做维度全部缺失时不应调用 LLM")

    monkeypatch.setattr(orch, "create_chat_model", _boom)
    events = list(
        orch.deep_research_stream(code="600519", question="x", user_id="orch-miss", deadline_seconds=30)
    )
    assert called["llm"] is False
    assert events[-1]["type"] == "error"
    assert "数据不足" in events[-1]["content"]


def test_orchestrator_llm_failure_falls_back_to_structured_summary(monkeypatch):
    results = [
        AnalystResult(
            agent="fundamental",
            status="ok",
            verdict="ok",
            confidence=0.8,
            evidence=[],
            payload={
                "quote": {"success": True, "tables": [{"rows": [{"最新价": 10.0, "市盈率-动态": 20.0, "换手率": 1.0}]}]},
                "financial": {"success": True, "metrics": {"净资产收益率(ROE)": 12.0}},
                "profile": {"success": True, "tables": [{"rows": []}]},
            },
        ),
        AnalystResult(agent="technical", status="failed", verdict="技术指标不可用", confidence=0.0),
    ]
    orch = _patch_pipeline(monkeypatch, results)

    class _BoomLLM:
        def stream(self, prompt):
            raise RuntimeError("LLM down")
            yield  # pragma: no cover

    monkeypatch.setattr(orch, "create_chat_model", lambda: _BoomLLM())
    events = list(
        orch.deep_research_stream(code="600519", question="x", user_id="orch-fallback", deadline_seconds=30)
    )
    deltas = [e for e in events if e["type"] == "delta"]
    assert deltas, "LLM 失败也应产出结构化摘要 delta"
    assert "结构化摘要" in deltas[0]["content"]
    assert events[-1]["type"] == "telemetry"
    assert events[-1]["payload"]["llm_ok"] is False


# ---------------------------------------------------------------------------
# 财务数据契约适配（regression：market_service 返回 tables 结构而非 metrics，
# 曾导致财务质量恒 0/30 → 综合评分 <45 → 风险门误判「基本面恶化」）
# ---------------------------------------------------------------------------

def test_financial_metrics_extracts_from_tables_payload():
    from agents.langchain_runtime.deep_research.analysts import _financial_metrics

    tables_payload = {
        "success": True,
        "tables": [
            {
                "fieldnames": ["报告期", "净资产收益率(ROE)"],
                "rows": [{"报告期": "2026三季报", "净资产收益率(ROE)": "24.4700%"}],
            }
        ],
    }
    metrics = _financial_metrics(tables_payload)
    assert metrics["净资产收益率(ROE)"] == "24.4700%"
    # metrics 契约优先
    assert _financial_metrics({"metrics": {"a": 1}, "tables": []}) == {"a": 1}
    assert _financial_metrics({}) == {}
    assert _financial_metrics(None) == {}


def test_financial_metrics_normalizes_roe_key_aliases():
    from agents.langchain_runtime.deep_research.analysts import _normalize_financial_metrics

    normalized = _normalize_financial_metrics(
        {"净资产收益率ROE(加权)": "24.4700%", "毛利率": 89.5}
    )
    assert normalized["净资产收益率(ROE)"] == "24.4700%"
    assert normalized["毛利率"] == 89.5
    # 标准键不受影响
    assert _normalize_financial_metrics({"净资产收益率(ROE)": 24.47})["净资产收益率(ROE)"] == 24.47


def test_orchestrator_tables_financial_yields_passing_risk_gate(monkeypatch):
    """端到端回归：财务 payload 为 tables 结构时，评分卡应拿到 ROE，
    财务质量不再恒 0/30，优质标的应能通过风险门。"""
    from agents.langchain_runtime.deep_research.analysts import _collect_fundamental

    tables_financial = {
        "success": True,
        "tables": [
            {
                "fieldnames": ["报告期", "净资产收益率(ROE)", "归属母公司净利润增长率"],
                "rows": [{"报告期": "2026三季报", "净资产收益率(ROE)": "24.47%", "归属母公司净利润增长率": "-0.246"}],
            }
        ],
    }

    class _FakeMS:
        def get_stock_quote(self, code):
            return {"success": True, "tables": [{"rows": [{"最新价": 100.0, "市盈率-动态": 15.0, "换手率": 4.0, "涨跌幅": 1.5}]}]}

        def get_stock_financial(self, code):
            return tables_financial

        def get_stock_profile(self, code):
            return {"success": True, "tables": [{"rows": [{"行业": "白酒"}]}]}

        def get_stock_indicators(self, code, days=60):
            return {"success": True, "indicators": [{"收盘": 100.0}], "signals": [{"name": "MACD金叉", "type": "bullish"}]}

    result = _collect_fundamental("600519", _FakeMS())
    assert result["_status"] == "ok"
    # 归一后 ROE 可读 → 证据条目带真实 ROE 值（_collect_fundamental 的证据挂在 _evidence）
    roe_evidence = [e for e in result["_evidence"] if e["field"] == "roe"]
    assert roe_evidence and roe_evidence[0]["value"] == 24.47

    orch = _patch_pipeline(monkeypatch, [
        AnalystResult(
            agent="fundamental",
            status="ok",
            verdict="基本面数据已采集",
            confidence=0.8,
            evidence=result["_evidence"],
            payload={"quote": result["quote"], "metrics": result["metrics"], "profile": result["profile"]},
        ),
        AnalystResult(
            agent="technical",
            status="ok",
            verdict="技术面偏多",
            confidence=0.7,
            evidence=[],
            payload={
                "indicators": {"success": True, "klines": [{"收盘": p, "最高": p * 1.02, "最低": p * 0.98} for p in range(100, 160)]},
                "signals": [{"name": "MACD金叉", "type": "bullish"}],
            },
        ),
    ], llm_text="综合结论：财务质量良好。")
    events = list(
        orch.deep_research_stream(code="600519", question="深度分析", user_id="orch-gate", deadline_seconds=30)
    )
    telemetry = events[-1]["payload"]
    # 财务质量拿到 ROE 24.47（0.6 满分线）+ 动量看多 → 总分应显著高于 45
    assert telemetry["score_total"] > 45, f"评分应通过风险门，实际 {telemetry['score_total']}"
    assert "基本面恶化" not in [c["name"] for c in telemetry.get("conditions", [])] or all(
        not c.get("hard") for c in telemetry.get("conditions", []) if c["name"] == "基本面恶化"
    )
