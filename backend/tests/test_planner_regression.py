"""规划器决策回归集：断言槽位与工具集合，防止规划改动引入回退。

用例数据在 agents/tests/planner_regression_cases.py，全程走确定性信号，不依赖 LLM。
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from agents.langchain_runtime.general_chat.entities import StockEntity
from agents.langchain_runtime.general_chat.planner import strong_signal_decision
from agents.langchain_runtime.general_chat.tool_plan import build_tool_plan
from agents.tests.planner_regression_cases import CASES


def _entities(case):
    entities = case.get("entities")
    if not entities:
        return None
    return [
        StockEntity(code=code, name=name, confidence=1.0, source="fixture")
        for code, name in entities
    ]


@pytest.mark.parametrize("case", CASES, ids=[case["question"] for case in CASES])
def test_planner_regression_case(case):
    selected_tools = case.get("selected_tools", [])
    decision = strong_signal_decision(case["question"], selected_tools=selected_tools)
    plan = build_tool_plan(decision, selected_tools=selected_tools, resolved_entities=_entities(case))

    assert decision.target_type == case["target_type"], decision.target_type
    assert [(slot.id, slot.priority) for slot in decision.slots] == case["slots"]
    # #54 起 if_ok 步骤下沉到 lazy_steps：断言工具集合不变，不锁死分段位置
    planned_tools = [step.tool for step in plan.steps] + [step.tool for step in plan.lazy_steps]
    assert sorted(planned_tools) == sorted(case["tools"])
    assert plan.needs_clarification is case.get("clarification", False)

def test_regression_matrix_covers_key_dimensions():
    """回归集必须持续覆盖同义词、省略表达、多标的与非个股目标，防止被裁剪成单一题型。"""
    questions = [case["question"] for case in CASES]
    targets = {case["target_type"] for case in CASES}

    assert len(CASES) >= 30
    assert {"single_stock", "sector", "index", "fund", "market", "macro", "concept"} <= targets
    assert any("今天" in question for question in questions)
    assert any("怎么看" in question for question in questions)
    assert any("600519 600036" in question for question in questions)
    assert all(case["slots"] or not case["tools"] for case in CASES)
