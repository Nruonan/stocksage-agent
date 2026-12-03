"""#27/#28 推荐引擎与买入建议：覆盖率口径、排序降级、区间与止损校验。"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR, PROJECT_ROOT / "agents"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from app.services import recommend_service


def _snapshot_rows() -> list[dict]:
    """默认数据源（stock_zh_a_spot_em）归一后的行：只有行情与估值，没有 ROE 列。"""
    return [
        {
            "代码": "600519",
            "名称": "贵州茅台",
            "最新价": 1481.78,
            "涨跌幅": 1.2,
            "换手率": 0.35,
            "市盈率": 22.5,
            "成交额": 44.0,
        },
        {
            "代码": "000858",
            "名称": "五粮液",
            "最新价": 120.0,
            "涨跌幅": -0.5,
            "换手率": 0.8,
            "市盈率": 15.0,
            "成交额": 20.0,
        },
        {
            "代码": "300750",
            "名称": "宁德时代",
            "最新价": 200.0,
            "涨跌幅": 3.1,
            "换手率": 1.5,
            "市盈率": 35.0,
            "成交额": 60.0,
        },
    ]


def _patch_screen(monkeypatch, rows: list[dict], *, sort_by: str | None = "成交额") -> None:
    monkeypatch.setattr(
        recommend_service,
        "_run_screen",
        lambda query: {"success": True, "stocks": rows, "sort_by": sort_by},
    )


def test_recommend_returns_candidates_from_snapshot_only(monkeypatch):
    """只有行情+估值时也必须出候选：覆盖率是披露字段，不是准入门槛。"""
    _patch_screen(monkeypatch, _snapshot_rows())

    result = recommend_service.recommend_stocks("半导体", limit=5)

    assert result["success"] is True
    assert len(result["candidates"]) == 3
    assert result["universe_size"] == 3
    # 排序按分数降序
    scores = [item["score"] for item in result["candidates"]]
    assert scores == sorted(scores, reverse=True)


def test_recommend_reads_metrics_from_financial_filter_keys(monkeypatch):
    """财务过滤写入的键是指标全名，不是快照归一出的 ROE 短键。"""
    rows = [
        {
            "代码": "600519",
            "名称": "贵州茅台",
            "最新价": 100.0,
            "涨跌幅": 1.0,
            "换手率": 1.0,
            "市盈率": 20.0,
            "净资产收益率(ROE)": 25.0,
            "归属母公司净利润增长率": 0.2,
        }
    ]
    _patch_screen(monkeypatch, rows)

    candidates = recommend_service.recommend_stocks("ROE大于15", limit=1)["candidates"]

    assert len(candidates) == 1
    assert candidates[0]["roe"] == 25.0
    assert candidates[0]["score_breakdown"]["financial_quality"]["status"] == "ok"
    assert "财务质量" in " ".join(candidates[0]["reasons"])


def test_recommend_reports_missing_sort_column(monkeypatch):
    """排序键缺列时不能静默改按涨幅排，必须写进 degraded 让调用方感知。"""
    _patch_screen(monkeypatch, _snapshot_rows(), sort_by=None)

    result = recommend_service.recommend_stocks("", limit=3)

    assert "未排序" in (result["degraded"] or "")
    assert len(result["candidates"]) == 3


def _history_rows(closes: list[float]) -> list[dict]:
    return [
        {"收盘": value, "最高": value * 1.01, "最低": value * 0.99} for value in closes
    ]


def test_buy_advice_refuses_range_in_downtrend(monkeypatch):
    """现价低于 MA20 时不给区间与止损，避免"买入即触发止损"。"""
    closes = [12.0] * 19 + [10.0]
    monkeypatch.setattr(recommend_service, "_history_rows", lambda code: _history_rows(closes))

    result = recommend_service.build_buy_advice("600519")

    assert result["success"] is False
    assert "低于 MA20" in result["error"]
    assert "entry_range" not in result
    assert result["observe_conditions"]


def test_buy_advice_range_and_stop_are_consistent(monkeypatch):
    closes = [9.0 + index * 0.1 for index in range(20)]
    monkeypatch.setattr(recommend_service, "_history_rows", lambda code: _history_rows(closes))

    result = recommend_service.build_buy_advice("600519")

    assert result["success"] is True
    entry_low, entry_high = result["entry_range"]
    assert entry_low <= entry_high
    assert result["stop_loss"] < result["price"]


def test_buy_advice_handles_all_none_lows(monkeypatch):
    """某列全为 None 时走"数据不足"分支，不能抛 ValueError。"""
    rows = [{"收盘": 10.0 + index * 0.1, "最高": 10.5 + index * 0.1, "最低": None} for index in range(25)]
    monkeypatch.setattr(recommend_service, "_history_rows", lambda code: rows)

    result = recommend_service.build_buy_advice("600519")

    assert result["success"] is False
    assert "最高/最低价缺失" in result["error"]


@pytest.mark.parametrize("code", ["", "60051", "6005199", "abcdef"])
def test_buy_advice_rejects_invalid_code(code):
    result = recommend_service.build_buy_advice(code)
    assert result["success"] is False
    assert "6 位 A 股代码" in result["error"]
