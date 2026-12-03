"""#24 意图路由前置：确定性判定与安全阀。"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from agents.langchain_runtime.general_chat.router import ROUTE_MIN_CONFIDENCE, route_message


@pytest.mark.parametrize(
    "message, expected_kind",
    [
        ("你好", "chat"),
        ("谢谢", "chat"),
        ("早上好", "chat"),
        ("什么是市盈率", "concept"),
        ("市盈率是什么意思", "concept"),
        ("解释一下ROE", "concept"),
        ("市盈率高好还是低好", "concept"),
        ("PE 和 PB 的区别", "concept"),
        ("600519 现在多少钱", "fact"),
        ("贵州茅台今天股价多少", "fact"),
        ("宁德时代最新财报", "fact"),
        ("招商银行涨跌幅", "fact"),
        ("推荐几只半导体股票", "recommend"),
        ("有什么好票", "recommend"),
        ("帮我选股，ROE大于15", "recommend"),
        ("分析一下比亚迪", "analysis"),
    ],
)
def test_route_kind(message, expected_kind):
    assert route_message(message).kind == expected_kind


@pytest.mark.parametrize(
    "message",
    ["你好", "什么是市盈率", "推荐几只半导体股票"],
)
def test_route_confidence_is_trusted(message):
    """命中明确规则的场景必须达到阈值，否则会被回落逻辑吞掉。"""
    assert route_message(message).confidence >= ROUTE_MIN_CONFIDENCE


@pytest.mark.parametrize("message", ["", "   ", "明天会涨吗", "帮我看看新能源板块"])
def test_unclear_message_falls_back_to_planner(message):
    result = route_message(message)
    assert result.kind == "analysis"
    assert result.needs_tools is True
    assert result.confidence < ROUTE_MIN_CONFIDENCE


def test_chat_and_concept_skip_tools():
    assert route_message("你好").needs_tools is False
    assert route_message("什么是市盈率").needs_tools is False


def test_code_wins_over_concept_terms():
    """带具体代码时不得判成概念题，否则会跳过取数。"""
    result = route_message("600519 是什么公司")
    assert result.kind == "fact"
    assert result.needs_tools is True


def test_recommend_beats_judgement_terms():
    result = route_message("推荐几只值得买的半导体股票")
    assert result.kind == "recommend"


@pytest.mark.parametrize(
    "message",
    ["600519 值得买吗", "宁德时代值得投资吗", "600519 能买吗", "分析一下 600519"],
)
def test_recommend_terms_do_not_swallow_stock_questions(message):
    """带明确标的的"值得买吗"必须走个股分析，不能进选股引擎退化成全市场 top-N。"""
    assert route_message(message).kind == "analysis"
