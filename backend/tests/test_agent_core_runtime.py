import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_agent_state_defaults_and_request_validation():
    from agents.langchain_runtime.core.state import AgentState, UserRequest

    request = UserRequest(message="半导体板块最近怎么看", agent_type="general_chat")
    state = AgentState(request=request)

    assert state.request.message == "半导体板块最近怎么看"
    assert state.request.agent_type == "general_chat"
    assert state.context.history == []
    assert state.perception.intent == ""
    assert state.plan.steps == []
    assert state.policy.allowed_tools == []
    assert state.policy.blocked_steps == []
    assert state.execution.tool_results == []
    assert state.evidence.items == []
    assert state.reflection.recovery_attempts == 0
    assert state.synthesis.final_answer == ""


def test_tool_step_and_execution_result_schema():
    from agents.langchain_runtime.core.state import ToolExecutionResult, ToolStep

    step = ToolStep(
        id="market_data",
        tool="structured_market_data",
        input="target_type=single_stock; target=300750",
        reason="需要结构化行情和财务数据。",
        depends_on=["resolve_stock"],
        required=True,
    )
    result = ToolExecutionResult(
        step_id=step.id,
        tool=step.tool,
        input=step.input,
        output="结构化个股数据",
        status="ok",
        duration_ms=12,
    )

    assert step.timeout_seconds == 30
    assert result.status == "ok"
    assert result.error == ""


def test_core_package_exports_state_models():
    from agents.langchain_runtime import core

    assert core.AgentState
    assert core.UserRequest
    assert core.PerceptionResult
    assert core.ExecutionPlan
    assert core.PolicyDecision
    assert core.ToolStep
    assert core.ToolExecutionResult
    assert core.EvidenceItem
    assert core.Entity
    assert core.MemoryContext
    assert core.ExecutionState
    assert core.EvidenceState
    assert core.ReflectionState
    assert core.SynthesisResult
    assert core.ToolStatus
    assert core.runtime_event
    assert core.to_ndjson_event


def test_agent_state_rejects_invalid_schema_values():
    from agents.langchain_runtime.core.state import (
        Entity,
        EvidenceItem,
        ExecutionState,
        ExecutionPlan,
        PerceptionResult,
        ReflectionState,
        ToolExecutionResult,
        ToolStep,
    )

    invalid_cases = (
        lambda: ToolStep(id="bad", tool="x", timeout_seconds=0),
        lambda: ToolExecutionResult(status="bad"),
        lambda: ToolExecutionResult(duration_ms=-1),
        lambda: ExecutionState(duration_ms=-1),
        lambda: ExecutionState(retry_count=-1),
        lambda: ReflectionState(recovery_attempts=-1),
        lambda: Entity(confidence=1.1),
        lambda: PerceptionResult(confidence=-0.1),
        lambda: ExecutionPlan(confidence=1.1),
        lambda: EvidenceItem(source="x", confidence=-0.1),
    )

    for build_invalid_model in invalid_cases:
        try:
            build_invalid_model()
        except ValidationError:
            pass
        else:
            raise AssertionError("Expected ValidationError")


def test_agent_state_default_collections_are_isolated():
    from agents.langchain_runtime.core.state import AgentState, UserRequest

    first = AgentState(request=UserRequest(message="first"))
    second = AgentState(request=UserRequest(message="second"))

    first.context.history.append({"role": "user", "content": "first"})
    first.request.metadata["trace_id"] = "trace-1"
    first.policy.gaps.append("missing risk profile")

    assert second.context.history == []
    assert second.request.metadata == {}
    assert second.policy.gaps == []


def test_runtime_event_maps_stage_and_trace_to_ndjson():
    from agents.langchain_runtime.core.events import runtime_event, to_ndjson_event

    started = runtime_event("runtime.stage.started", stage="planning", content="正在规划")
    trace = runtime_event(
        "planner.decision",
        stage="intent",
        content="识别意图",
        payload={"target_type": "sector"},
    )

    assert to_ndjson_event(started) == {
        "type": "status",
        "stage": "planning",
        "content": "正在规划",
    }
    mapped_trace = to_ndjson_event(trace)
    assert mapped_trace["type"] == "trace"
    assert mapped_trace["stage"] == "intent"
    assert mapped_trace["payload"] == {"target_type": "sector"}


def test_runtime_event_maps_delta_and_telemetry_passthrough():
    from agents.langchain_runtime.core.events import runtime_event, to_ndjson_event

    delta = runtime_event("synthesis.delta", content="回答片段")
    telemetry = runtime_event("synthesis.completed", stage="llm_done", payload={"duration_ms": 10})

    assert to_ndjson_event(delta) == {"type": "delta", "content": "回答片段"}
    assert to_ndjson_event(telemetry)["type"] == "telemetry"
    assert to_ndjson_event(telemetry)["duration_ms"] == 10


def test_synthesis_completed_payload_cannot_override_reserved_fields():
    from agents.langchain_runtime.core.events import to_ndjson_event

    mapped = to_ndjson_event(
        {
            "name": "synthesis.completed",
            "stage": "llm_done",
            "payload": {"type": "status", "stage": "wrong_stage", "duration_ms": 10},
        }
    )

    assert mapped["type"] == "telemetry"
    assert mapped["stage"] == "llm_done"
    assert mapped["duration_ms"] == 10


def test_runtime_stage_failed_maps_error_with_context():
    from agents.langchain_runtime.core.events import to_ndjson_event

    mapped = to_ndjson_event(
        {
            "name": "runtime.stage.failed",
            "stage": "planning",
            "content": "规划失败",
            "payload": {"reason": "timeout"},
        }
    )

    assert mapped == {
        "type": "error",
        "stage": "planning",
        "content": "规划失败",
        "payload": {"reason": "timeout"},
    }


@pytest.mark.parametrize("payload", ([], ""))
def test_to_ndjson_event_rejects_falsy_non_dict_payload(payload):
    from agents.langchain_runtime.core.events import to_ndjson_event

    with pytest.raises(TypeError):
        to_ndjson_event({"name": "runtime.stage.started", "payload": payload})


def test_policy_blocks_unselected_buffett_and_missing_env(monkeypatch):
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    monkeypatch.delenv("MX_APIKEY", raising=False)
    state = AgentState(
        request=UserRequest(message="用巴菲特工具分析 600519", selected_tools=[]),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="data", tool="structured_market_data", input="target_type=single_stock; target=600519"),
                ToolStep(id="buffett", tool="buffett", input="600519 巴菲特价值投资评估"),
            ]
        ),
    )

    result = apply_policy(
        state,
        allowed_tools=["structured_market_data", "buffett"],
        env_requirements={"structured_market_data": ("MX_APIKEY",)},
    )

    assert result.blocked_tools["structured_market_data"] == "缺少配置 MX_APIKEY"
    assert result.blocked_tools["buffett"] == "用户未显式启用 buffett 工具"
    assert result.blocked_steps == [
        {"id": "data", "tool": "structured_market_data", "reason": "缺少配置 MX_APIKEY"},
        {"id": "buffett", "tool": "buffett", "reason": "用户未显式启用 buffett 工具"},
    ]
    assert "structured_market_data" not in [step.tool for step in state.plan.steps]
    assert "buffett" not in [step.tool for step in state.plan.steps]
    assert any("MX_APIKEY" in gap for gap in result.gaps)


def test_policy_returns_clarification_when_required_stock_code_missing():
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, Entity, ExecutionPlan, PerceptionResult, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="中微公司今年走势怎么样"),
        perception=PerceptionResult(
            target_type="single_stock",
            entities=[Entity(type="stock", name="中微公司", confidence=0.4)],
            missing_fields=["stock_code"],
        ),
        plan=ExecutionPlan(steps=[ToolStep(id="data", tool="structured_market_data", required=True)]),
    )

    result = apply_policy(state, allowed_tools=["structured_market_data"], env_requirements={})

    assert result.needs_clarification is True
    assert "请补充 6 位 A 股股票代码" in result.clarification
    assert "缺少 6 位 A 股股票代码" in result.gaps
    assert "missing_required_stock_code" in result.risk_flags
    assert state.plan.steps == []


def test_policy_retains_allowed_tools_and_blocks_disallowed_tools():
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="现在几点并调用未知工具"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="time", tool="current_time", input="Asia/Shanghai"),
                ToolStep(id="unknown", tool="unknown_tool", input="test"),
            ]
        ),
    )

    result = apply_policy(
        state,
        allowed_tools=["current_time"],
        env_requirements={},
    )

    assert [step.id for step in state.plan.steps] == ["time"]
    assert result.blocked_tools == {"unknown_tool": "工具不在允许列表中"}
    assert result.blocked_steps == [
        {"id": "unknown", "tool": "unknown_tool", "reason": "工具不在允许列表中"}
    ]
    assert "unknown_tool: 工具不在允许列表中" in result.gaps


def test_policy_treats_whitespace_env_as_missing(monkeypatch):
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    monkeypatch.setenv("MX_APIKEY", "   ")
    state = AgentState(
        request=UserRequest(message="分析 600519"),
        plan=ExecutionPlan(
            steps=[ToolStep(id="data", tool="structured_market_data", input="target_type=single_stock; target=600519")]
        ),
    )

    result = apply_policy(
        state,
        allowed_tools=["structured_market_data"],
        env_requirements={"structured_market_data": ("MX_APIKEY",)},
    )

    assert state.plan.steps == []
    assert result.blocked_tools == {"structured_market_data": "缺少配置 MX_APIKEY"}
    assert result.blocked_steps == [
        {"id": "data", "tool": "structured_market_data", "reason": "缺少配置 MX_APIKEY"}
    ]


def test_policy_records_duplicate_blocked_steps_individually():
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="调用两个未知工具步骤"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="unknown_a", tool="unknown_tool", input="a"),
                ToolStep(id="unknown_b", tool="unknown_tool", input="b"),
            ]
        ),
    )

    result = apply_policy(state, allowed_tools=[], env_requirements={})

    assert state.plan.steps == []
    assert result.blocked_tools == {"unknown_tool": "工具不在允许列表中"}
    assert len(result.blocked_steps) == 2
    assert [step["id"] for step in result.blocked_steps] == ["unknown_a", "unknown_b"]
    assert all(step["tool"] == "unknown_tool" for step in result.blocked_steps)


def test_execution_builds_dependency_batches():
    from agents.langchain_runtime.core.execution import build_tool_batches
    from agents.langchain_runtime.core.state import ToolStep

    steps = [
        ToolStep(id="time", tool="current_time"),
        ToolStep(id="resolve", tool="stock_resolver"),
        ToolStep(id="data", tool="structured_market_data", depends_on=["resolve"]),
        ToolStep(id="news", tool="mx_search", depends_on=["resolve"]),
        ToolStep(id="advisor", tool="advisor", depends_on=["data", "news"]),
    ]

    batches = build_tool_batches(steps)

    assert [[step.id for step in batch] for batch in batches] == [
        ["time", "resolve"],
        ["data", "news"],
        ["advisor"],
    ]


def test_build_tool_batches_rejects_duplicate_step_ids():
    from agents.langchain_runtime.core.execution import build_tool_batches
    from agents.langchain_runtime.core.state import ToolStep

    steps = [
        ToolStep(id="data", tool="structured_market_data"),
        ToolStep(id="data", tool="mx_search"),
    ]

    with pytest.raises(ValueError, match="重复工具步骤 id.*data"):
        build_tool_batches(steps)


def test_execute_plan_wraps_success_and_error_results():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="time", tool="current_time"),
                ToolStep(id="data", tool="structured_market_data", depends_on=["time"]),
                ToolStep(id="web", tool="tavily_search", depends_on=["time"]),
            ]
        ),
    )

    results = execute_plan(
        state,
        {
            "current_time": lambda query: "当前日期: 2026-06-07",
            "structured_market_data": lambda query: "结构化行情数据",
            "tavily_search": lambda query: (_ for _ in ()).throw(RuntimeError("network failed")),
        },
    )

    assert [result.tool for result in results] == ["current_time", "structured_market_data", "tavily_search"]
    assert results[0].status == "ok"
    assert results[1].output == "结构化行情数据"
    assert results[2].status == "error"
    assert "network failed" in results[2].error


def test_execute_plan_records_unsatisfied_dependency_errors():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="分析 300750"),
        plan=ExecutionPlan(
            steps=[ToolStep(id="data", tool="structured_market_data", depends_on=["resolve"])]
        ),
    )

    with pytest.raises(ValueError):
        execute_plan(state, {"structured_market_data": lambda query: "结构化行情数据"})

    assert state.execution.errors
    assert state.execution.duration_ms >= 0


def test_execute_plan_records_skipped_results_as_errors():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="分析 300750"),
        plan=ExecutionPlan(steps=[ToolStep(id="data", tool="structured_market_data")]),
    )

    results = execute_plan(state, {})

    assert results[0].status == "skipped"
    assert "工具 structured_market_data 不可用" in state.execution.errors


def test_execute_plan_skips_steps_when_dependencies_failed():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="分析依赖失败场景"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="source", tool="source_tool"),
                ToolStep(id="downstream", tool="downstream_tool", depends_on=["source"]),
            ]
        ),
    )

    def source_tool(query):
        raise RuntimeError("source failed")

    def downstream_tool(query):
        raise AssertionError("downstream tool should not be called")

    results = execute_plan(
        state,
        {
            "source_tool": source_tool,
            "downstream_tool": downstream_tool,
        },
    )

    assert [result.step_id for result in results] == ["source", "downstream"]
    assert results[0].status == "error"
    assert results[1].status == "skipped"
    assert "source failed" in results[0].error
    assert "依赖步骤失败: source" in (results[1].error or results[1].output)
    assert any("source failed" in error for error in state.execution.errors)
    assert any("依赖步骤失败: source" in error for error in state.execution.errors)


def test_execute_plan_preserves_parallel_result_order():
    from agents.langchain_runtime.core.execution import execute_plan
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="并行查询"),
        plan=ExecutionPlan(
            steps=[
                ToolStep(id="slow", tool="slow_tool"),
                ToolStep(id="fast", tool="fast_tool"),
            ]
        ),
    )

    def slow_tool(query):
        time.sleep(0.03)
        return "slow result"

    def fast_tool(query):
        return "fast result"

    results = execute_plan(
        state,
        {
            "slow_tool": slow_tool,
            "fast_tool": fast_tool,
        },
        max_parallel_tools=2,
    )

    assert [result.step_id for result in results] == ["slow", "fast"]
    assert [result.output for result in results] == ["slow result", "fast result"]


def test_evidence_normalizes_success_error_and_policy_gaps():
    from agents.langchain_runtime.core.evidence import build_evidence, format_evidence_context
    from agents.langchain_runtime.core.state import AgentState, ToolExecutionResult, UserRequest

    state = AgentState(request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"))
    state.execution.tool_results = [
        ToolExecutionResult(step_id="time", tool="current_time", output="当前日期: 2026-06-07"),
        ToolExecutionResult(step_id="data", tool="structured_market_data", output="## 结构化个股数据\n股票代码: 300750"),
        ToolExecutionResult(step_id="web", tool="tavily_search", status="error", error="缺少配置 TAVILY_API_KEY"),
    ]
    state.policy.gaps = ["mx_search: 缺少配置 MX_APIKEY"]

    items = build_evidence(state)
    context = format_evidence_context(items, state.policy.gaps)

    assert [item.source for item in items] == ["current_time", "structured_market_data", "tavily_search", "policy_gate"]
    assert items[1].source_kind == "a_share_structured_market_data"
    assert items[2].confidence == 0.35
    assert "缺少配置 MX_APIKEY" in context


def test_evidence_preserves_error_when_output_also_present():
    from agents.langchain_runtime.core.evidence import build_evidence
    from agents.langchain_runtime.core.state import AgentState, ToolExecutionResult, UserRequest

    state = AgentState(request=UserRequest(message="测试失败工具结果"))
    state.execution.tool_results = [
        ToolExecutionResult(
            step_id="web",
            tool="tavily_search",
            status="error",
            output="部分输出",
            error="真实失败",
        )
    ]

    items = build_evidence(state)

    assert len(items) == 1
    assert "真实失败" in items[0].summary
    assert "真实失败" in "\n".join([items[0].raw_excerpt, *items[0].gaps, state.evidence.context_text])


def test_evidence_gap_dedupe_and_empty_context():
    from agents.langchain_runtime.core.evidence import build_evidence, format_evidence_context
    from agents.langchain_runtime.core.state import AgentState, EvidenceItem, ToolExecutionResult, UserRequest

    empty_context = format_evidence_context([])

    assert "暂无证据" in empty_context

    state = AgentState(request=UserRequest(message="测试重复缺口"))
    state.execution.tool_results = [
        ToolExecutionResult(step_id="web", tool="tavily_search", status="error", error="查询失败")
    ]
    state.policy.gaps = ["查询失败"]

    build_evidence(state)
    context = format_evidence_context(
        [
            EvidenceItem(
                source="manual",
                category="gap",
                summary="查询失败",
                raw_excerpt="查询失败",
                gaps=["查询失败", "查询失败"],
            )
        ],
        ["查询失败", "查询失败"],
    )

    assert state.evidence.data_gaps == ["查询失败"]
    assert context.count("- 查询失败") == 1


def test_reflection_creates_one_gap_recovery_search_step():
    from agents.langchain_runtime.core.reflection import build_gap_recovery_plan
    from agents.langchain_runtime.core.state import AgentState, EvidenceItem, UserRequest

    state = AgentState(request=UserRequest(message="半导体板块最近怎么看"))
    state.evidence.items = [
        EvidenceItem(
            source="policy_gate",
            category="gap",
            summary="tavily_search: 缺少配置 TAVILY_API_KEY",
            gaps=["缺少近期网页信息"],
        )
    ]

    steps = build_gap_recovery_plan(state, recovery_tool="mx_search")
    second_attempt = build_gap_recovery_plan(state, recovery_tool="mx_search")

    assert len(steps) == 1
    assert steps[0].id == "gap_recovery_1"
    assert steps[0].tool == "mx_search"
    assert state.reflection.recovery_attempts == 1
    assert second_attempt == []


def test_reflection_recovery_step_id_avoids_existing_ids():
    from agents.langchain_runtime.core.reflection import build_gap_recovery_plan
    from agents.langchain_runtime.core.state import AgentState, EvidenceItem, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="半导体板块最近怎么看"),
        plan=ExecutionPlan(steps=[ToolStep(id="gap_recovery_1", tool="mx_search")]),
    )
    state.evidence.items = [
        EvidenceItem(
            source="policy_gate",
            category="gap",
            summary="缺少近期网页信息",
            gaps=["缺少近期网页信息"],
        )
    ]

    steps = build_gap_recovery_plan(state, recovery_tool="mx_search")

    assert len(steps) == 1
    assert steps[0].id == "gap_recovery_2"
    assert state.reflection.recovery_attempts == 1


def test_reflection_no_gaps_does_not_increment_attempts():
    from agents.langchain_runtime.core.reflection import build_gap_recovery_plan
    from agents.langchain_runtime.core.state import AgentState, UserRequest

    state = AgentState(request=UserRequest(message="半导体板块最近怎么看"))

    steps = build_gap_recovery_plan(state, recovery_tool="mx_search")

    assert steps == []
    assert state.reflection.recovery_attempts == 0


def test_agent_runtime_orchestrates_adapter_stages():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import (
        Entity,
        ExecutionPlan,
        PerceptionResult,
        ToolStep,
        UserRequest,
    )

    class FakeAdapter:
        allowed_tools = ["current_time"]
        env_requirements = {}

        def build_context(self, request):
            return {"history": [{"role": "user", "content": request.message}]}

        def perceive(self, state):
            return PerceptionResult(
                intent="market_research",
                target_type="single_stock",
                entities=[Entity(type="stock", code="300750", name="宁德时代", confidence=0.9)],
                confidence=0.9,
            )

        def plan(self, state):
            return ExecutionPlan(
                goal="回答个股问题",
                steps=[ToolStep(id="time", tool="current_time", reason="确认日期")],
                confidence=0.9,
            )

        def tool_funcs(self, state):
            return {"current_time": lambda query: "当前日期: 2026-06-07"}

        def synthesize(self, state):
            yield "最终回答"

    runtime = AgentRuntime(FakeAdapter())
    events = list(runtime.stream(UserRequest(message="宁德时代最近怎么看")))

    assert any(event.get("type") == "status" for event in events)
    assert any(event.get("type") == "trace" and event.get("stage") == "intent" for event in events)
    assert any(event.get("type") == "trace" and event.get("stage") == "tool_results" for event in events)
    assert {"type": "delta", "content": "最终回答"} in events
    assert any(event.get("type") == "telemetry" and event.get("operation") == "agent.core" for event in events)


def test_agent_runtime_emits_error_event_when_stage_fails():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import UserRequest

    class FailingAdapter:
        allowed_tools = []
        env_requirements = {}

        def build_context(self, request):
            return {}

        def perceive(self, state):
            raise RuntimeError("perception exploded")

    events = list(AgentRuntime(FailingAdapter()).stream(UserRequest(message="测试失败事件")))

    error_events = [event for event in events if event.get("type") == "error"]
    assert len(error_events) == 1
    assert error_events[0]["stage"] == "perception"
    assert error_events[0]["payload"]["error"] == "perception exploded"


def test_agent_runtime_treats_missing_tool_funcs_as_unavailable():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import ExecutionPlan, PerceptionResult, ToolStep, UserRequest

    class MissingToolFuncsAdapter:
        allowed_tools = ["current_time"]
        env_requirements = {}

        def build_context(self, request):
            return {}

        def perceive(self, state):
            return PerceptionResult(intent="time_check", confidence=0.8)

        def plan(self, state):
            return ExecutionPlan(steps=[ToolStep(id="time", tool="current_time", required=True)])

        def tool_funcs(self, state):
            return None

        def synthesize(self, state):
            yield "回答"

    events = list(AgentRuntime(MissingToolFuncsAdapter()).stream(UserRequest(message="现在几点")))
    tool_trace = next(event for event in events if event.get("stage") == "tool_results")

    assert tool_trace["payload"]["gap_tools"] == ["current_time"]
    assert {"type": "delta", "content": "回答"} in events


def test_agent_runtime_clarification_branch_emits_completion():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import ExecutionPlan, PerceptionResult, ToolStep, UserRequest

    class ClarificationAdapter:
        allowed_tools = ["structured_market_data"]
        env_requirements = {}

        def build_context(self, request):
            return {}

        def perceive(self, state):
            return PerceptionResult(
                target_type="single_stock",
                missing_fields=["stock_code"],
                confidence=0.4,
            )

        def plan(self, state):
            return ExecutionPlan(
                steps=[ToolStep(id="data", tool="structured_market_data", required=True)]
            )

        def tool_funcs(self, state):
            raise AssertionError("tools should not run during clarification")

        def synthesize(self, state):
            raise AssertionError("synthesis should not run during clarification")

    events = list(AgentRuntime(ClarificationAdapter()).stream(UserRequest(message="中微公司怎么样")))

    assert any(event.get("type") == "delta" and "请补充 6 位 A 股股票代码" in event.get("content", "") for event in events)
    assert any(event.get("type") == "telemetry" and event.get("operation") == "agent.core" for event in events)
    assert not any(event.get("stage") == "tool_results" for event in events)


def test_agent_runtime_uses_fallback_when_synthesis_is_empty_or_fails():
    from agents.langchain_runtime.core.runtime import AgentRuntime
    from agents.langchain_runtime.core.state import ExecutionPlan, PerceptionResult, UserRequest

    class EmptySynthesisAdapter:
        allowed_tools = []
        env_requirements = {}

        def build_context(self, request):
            return {}

        def perceive(self, state):
            return PerceptionResult(intent="chat", confidence=0.8)

        def plan(self, state):
            return ExecutionPlan()

        def tool_funcs(self, state):
            return {}

        def synthesize(self, state):
            return iter(())

    class FailingSynthesisAdapter(EmptySynthesisAdapter):
        def synthesize(self, state):
            raise RuntimeError("llm failed")

    empty_events = list(AgentRuntime(EmptySynthesisAdapter()).stream(UserRequest(message="解释分散投资")))
    failing_events = list(AgentRuntime(FailingSynthesisAdapter()).stream(UserRequest(message="解释分散投资")))

    assert any("模型本次没有返回有效内容" in event.get("content", "") for event in empty_events)
    assert not any(event.get("type") == "error" for event in empty_events)
    assert any(event.get("type") == "error" and event.get("stage") == "synthesis" for event in failing_events)
    assert any("模型本次没有返回有效内容" in event.get("content", "") for event in failing_events)


def test_general_chat_adapter_builds_core_plan_for_stock_question(monkeypatch):
    from agents.langchain_runtime.core.state import AgentState, UserRequest
    from agents.langchain_runtime.general_chat import adapter as general_adapter
    from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
    from agents.langchain_runtime.general_chat.entities import StockEntity
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        target_type="single_stock",
        targets=["300750"],
        answer_mode="stock_analysis",
        needs_current_time=True,
        needs_web_search=False,
        needs_stock_resolution=False,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=False,
        needs_advisor=False,
        stock_codes=["300750"],
        confidence=0.9,
        reason="测试规划",
    )

    monkeypatch.setattr(general_adapter, "plan_general_chat", lambda message, history, selected_tools=None: decision)
    monkeypatch.setattr(
        general_adapter,
        "resolve_stock_candidates",
        lambda message, decision, candidate_lookup=None: _FakeResolution(
            [StockEntity(code="300750", name="宁德时代", confidence=1.0, source="test")]
        ),
    )

    adapter = GeneralChatAdapter(history=[{"role": "user", "content": "hi"}], selected_tools=[])
    state = AgentState(request=UserRequest(message="300750 当前 PE 和 ROE 怎么样"))

    perception = adapter.perceive(state)
    state.perception = perception
    plan = adapter.plan(state)

    assert perception.target_type == "single_stock"
    assert any(entity.code == "300750" for entity in perception.entities)
    assert [step.tool for step in plan.steps] == ["current_time", "structured_market_data", "tavily_search"]
    assert any("target_type=single_stock" in step.input for step in plan.steps)
    assert any("question=300750 当前 PE 和 ROE 怎么样" in step.input for step in plan.steps)


def test_general_chat_adapter_removes_resolver_dependency_after_entity_resolution(monkeypatch):
    from agents.langchain_runtime.core.state import AgentState, UserRequest
    from agents.langchain_runtime.general_chat import adapter as general_adapter
    from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
    from agents.langchain_runtime.general_chat.entities import StockEntity
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        target_type="single_stock",
        targets=["中微公司"],
        answer_mode="stock_analysis",
        needs_current_time=True,
        needs_stock_resolution=True,
        needs_market_data=True,
        needs_financial_data=True,
        needs_sentiment=True,
        needs_advisor=True,
        stock_mentions=["中微公司"],
        confidence=0.8,
        reason="测试名称解析",
    )
    monkeypatch.setattr(general_adapter, "plan_general_chat", lambda message, history, selected_tools=None: decision)
    monkeypatch.setattr(
        general_adapter,
        "resolve_stock_candidates",
        lambda message, decision, candidate_lookup=None: _FakeResolution(
            [StockEntity(code="688012", name="中微公司", confidence=0.95, source="test")]
        ),
    )

    adapter = GeneralChatAdapter(history=[], selected_tools=[])
    state = AgentState(request=UserRequest(message="中微公司今年走势怎么样"))
    state.perception = adapter.perceive(state)
    plan = adapter.plan(state)

    assert "stock_resolver" not in [step.tool for step in plan.steps]
    assert all("stock_resolver" not in step.depends_on for step in plan.steps)
    assert any(step.tool == "structured_market_data" for step in plan.steps)


def test_general_chat_adapter_filters_missing_advisor_dependencies_and_orders_sentiment(monkeypatch):
    from agents.langchain_runtime.core.execution import build_tool_batches
    from agents.langchain_runtime.core.state import AgentState, UserRequest
    from agents.langchain_runtime.general_chat import adapter as general_adapter
    from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    decision = PlannerDecision(
        target_type="macro",
        targets=["宏观"],
        answer_mode="research",
        needs_current_time=True,
        needs_web_search=True,
        needs_market_data=False,
        needs_financial_data=False,
        needs_sentiment=True,
        needs_advisor=True,
        confidence=0.8,
        reason="测试宏观规划",
    )
    monkeypatch.setattr(general_adapter, "plan_general_chat", lambda message, history, selected_tools=None: decision)

    adapter = GeneralChatAdapter(history=[], selected_tools=[])
    state = AgentState(request=UserRequest(message="最近宏观政策怎么看"))
    state.perception = adapter.perceive(state)
    plan = adapter.plan(state)
    step_ids = {step.id for step in plan.steps}
    advisor = next(step for step in plan.steps if step.tool == "advisor")

    assert "structured_market_data" not in step_ids
    assert all(dependency in step_ids for dependency in advisor.depends_on)
    assert "sentiment_ai" in advisor.depends_on
    assert build_tool_batches(plan.steps)


def test_general_chat_adapter_resumes_stock_candidate_selection(monkeypatch):
    from agents.langchain_runtime.core.state import AgentState, UserRequest
    from agents.langchain_runtime.general_chat import adapter as general_adapter
    from agents.langchain_runtime.general_chat.adapter import GeneralChatAdapter
    from agents.langchain_runtime.general_chat.entities import StockEntity
    from agents.langchain_runtime.general_chat.planner import PlannerDecision

    captured = {}

    def fake_plan(message, history, selected_tools=None):
        captured["message"] = message
        return PlannerDecision(
            target_type="single_stock",
            targets=["688012"],
            answer_mode="stock_analysis",
            needs_current_time=True,
            needs_market_data=True,
            stock_codes=["688012"],
            confidence=0.8,
            reason="测试候选恢复",
        )

    monkeypatch.setattr(general_adapter, "plan_general_chat", fake_plan)
    monkeypatch.setattr(
        general_adapter,
        "resolve_stock_candidates",
        lambda message, decision, candidate_lookup=None: _FakeResolution(
            [StockEntity(code="688012", name="中微公司", confidence=1.0, source="test")]
        ),
    )
    history = [
        {"role": "user", "content": "中微公司今年走势怎么样"},
        {
            "role": "assistant",
            "content": "我识别到 中微公司，但存在多个可能的股票，请选择要分析的股票：\n1. 中微公司(688012) / SH",
        },
    ]
    adapter = GeneralChatAdapter(history=history, selected_tools=[])
    state = AgentState(request=UserRequest(message="1"))
    state.perception = adapter.perceive(state)
    plan = adapter.plan(state)

    assert "中微公司(688012)" in captured["message"]
    assert "中微公司今年走势怎么样" in captured["message"]
    assert plan.goal == captured["message"]


def test_policy_preserves_existing_adapter_gaps():
    from agents.langchain_runtime.core.policy import apply_policy
    from agents.langchain_runtime.core.state import AgentState, ExecutionPlan, ToolStep, UserRequest

    state = AgentState(
        request=UserRequest(message="分析 600519"),
        plan=ExecutionPlan(steps=[ToolStep(id="time", tool="current_time")]),
    )
    state.policy.gaps = ["Planner 判断适合巴菲特框架，但用户未显式启用 buffett 工具。"]

    decision = apply_policy(state, allowed_tools=["current_time"], env_requirements={})

    assert "Planner 判断适合巴菲特框架，但用户未显式启用 buffett 工具。" in decision.gaps


class _FakeResolution:
    def __init__(self, entities):
        self.entities = entities
        self.candidates = []
        self.needs_clarification = False
        self.clarification = ""
        self.gaps = []


def test_coordinator_uses_core_pipeline_when_configured(monkeypatch):
    from agents.langchain_runtime import coordinator

    captured = {}

    class FakeRuntime:
        def __init__(self, adapter):
            captured["adapter"] = adapter

        def stream(self, request):
            captured["request"] = request
            yield {"type": "delta", "content": "core answer"}

    monkeypatch.setenv("GENERAL_CHAT_PIPELINE", "core")
    monkeypatch.setattr(coordinator, "AgentRuntime", FakeRuntime)

    events = list(coordinator.coordinator_general_chat_stream("什么是分散投资", history=[], selected_tools=[]))

    assert {"type": "delta", "content": "core answer"} in events
    assert events[-1] == {"type": "done"}
    assert captured["request"].message == "什么是分散投资"
    assert captured["request"].agent_type == "general_chat"
