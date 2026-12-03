"""阶段 3+4 落地项单测：语义信号 / 证据分级 / 评分卡 / 目标价 / 风险门 / CSV fixture。

全部离线（不联网），数据为构造行；联网链路已在实施时用真实接口验证过。
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from agents.langchain_runtime.core.evidence_grading import (
    detect_conflicts,
    extract_numbers,
    grade_for_source,
    grade_label,
    is_fresh,
)
from agents.langchain_runtime.deep_research import (
    RiskGateStreamer,
    build_risk_conditions,
    compute_price_targets,
    compute_score_card,
    enforce_risk_gate,
    format_risk_section,
)
from agents.langchain_runtime.deep_research.scoring import _num as score_num
from agents.langchain_runtime.deep_research.scoring import _ratio as score_ratio
from app.services.indicator_service import compute_indicators, compute_signals


# ---------------------------------------------------------------------------
# #14 语义信号
# ---------------------------------------------------------------------------

def _kline_rows(prices: list[float], volumes: list[float] | None = None) -> list[dict]:
    volumes = volumes or [1000.0] * len(prices)
    rows = []
    for i, price in enumerate(prices):
        rows.append(
            {
                "日期": f"D{i:03d}",
                "开盘": price,
                "收盘": price,
                "最高": price * 1.01,
                "最低": price * 0.99,
                "成交量": volumes[i],
            }
        )
    return rows


def test_signals_catch_crossover_on_trend_reversal():
    """先涨→跌→涨：窗口内应捕捉到死叉与金叉。"""
    prices = []
    price = 100.0
    for i in range(60):
        price *= 1.02 if i < 20 else (0.98 if i < 40 else 1.03)
        prices.append(price)
    rows = _kline_rows(prices)
    indicators = compute_indicators(rows)
    result = compute_signals(rows, indicators, lookback=45)
    names = {s["name"] for s in result["signals"]}
    assert {"MACD死叉", "MACD金叉"} <= names
    assert result["summary"]


def test_signals_overbought_and_bullish_alignment():
    """单调上涨 80 根：RSI 超买 + 均线多头排列。"""
    price = 10.0
    prices = []
    for _ in range(80):
        price *= 1.01
        prices.append(price)
    rows = _kline_rows(prices)
    result = compute_signals(rows, compute_indicators(rows))
    names = {s["name"] for s in result["signals"]}
    assert "RSI超买" in names
    assert "均线多头排列" in names
    bullish = [s for s in result["signals"] if s["type"] == "bullish"]
    assert bullish


def test_signals_empty_on_short_data():
    assert compute_signals([], [])["signals"] == []
    # indicators 显式给空列表 ≠ 内部重算：显式空列表表示「无指标数据」→ 无信号
    rows = _kline_rows([10.0, 10.1])
    assert compute_signals(rows, [])["signals"] == []
    assert "信号" in compute_signals(rows, [])["summary"]


# ---------------------------------------------------------------------------
# #11 证据 A/B/C 分级
# ---------------------------------------------------------------------------

def test_grade_for_source_known_and_unknown():
    assert grade_for_source("structured_market_data") == "A"
    assert grade_for_source("mx_search") == "B"
    assert grade_for_source("tavily_search") == "C"
    assert grade_for_source("unknown_tool", "high") == "B"
    assert grade_for_source("unknown_tool") == "C"
    assert grade_label("A") == "A·一手结构化"

def test_is_fresh_by_category_limits():
    now = datetime.now(timezone.utc)
    fresh_iso = now.isoformat(timespec="seconds")
    stale_quote = (now - timedelta(hours=30)).isoformat(timespec="seconds")
    stale_web = (now - timedelta(days=8)).isoformat(timespec="seconds")
    assert is_fresh(fresh_iso, "quote") is True
    assert is_fresh(stale_quote, "quote") is False   # 行情 T+0（24h）
    assert is_fresh(stale_web, "web") is False       # 网页 7 天
    assert is_fresh(stale_quote, "financial") is True  # 财务允许一季
    assert is_fresh("not-a-date", "quote") is True   # 解析失败不误伤
    assert is_fresh("", "quote") is True


def test_detect_conflicts_same_slot_same_grade():
    items = [
        {"slot": "quote", "source": "structured_market_data", "grade": "A", "summary": "最新价 1481.78 元"},
        {"slot": "quote", "source": "mx_data", "grade": "A", "summary": "最新价 1481.2 元"},
    ]
    conflicts = detect_conflicts(items)
    assert len(conflicts) == 1
    assert conflicts[0]["slot"] == "quote"
    assert conflicts[0]["grade"] == "A"

    # 跨等级不标（引用关系属正常）
    items_mixed = [
        {"slot": "quote", "source": "structured_market_data", "grade": "A", "summary": "最新价 1481.78 元"},
        {"slot": "quote", "source": "tavily_search", "grade": "C", "summary": "最新价 1481.2 元"},
    ]
    assert detect_conflicts(items_mixed) == []


def test_extract_numbers_filters_small_noise():
    assert extract_numbers("最新价 1481.78 元，涨跌幅 0.05%")[-1] == 1481.78
    assert 0.05 not in extract_numbers("0.05 与 12")  # 小噪声被过滤


# ---------------------------------------------------------------------------
# general_chat evidence 集成（grade/fresh 落到 EvidenceItem）
# ---------------------------------------------------------------------------

def test_general_chat_evidence_carries_grade_and_fresh():
    from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, build_evidence

    results = [
        ToolExecutionResult(tool="structured_market_data", output="最新价 100 元", category="structured_market_data"),
        ToolExecutionResult(tool="mx_search", output="研报内容", category="sentiment"),
        ToolExecutionResult(tool="tavily_search", output="网页内容", category="web_search"),
    ]
    evidence = build_evidence(results)
    by_source = {item.source: item for item in evidence}
    assert by_source["structured_market_data"].grade == "A"
    assert by_source["mx_search"].grade == "B"
    assert by_source["tavily_search"].grade == "C"
    assert all(item.fresh for item in evidence)  # 刚采集，全部新鲜


def test_general_chat_evidence_context_includes_evidence_id_and_grade():
    from agents.langchain_runtime.general_chat.evidence import ToolExecutionResult, build_evidence, format_evidence_context

    results = [ToolExecutionResult(tool="structured_market_data", output="收盘 100 元", category="structured_market_data")]
    context = format_evidence_context(build_evidence(results))
    assert "evidence_id: E1" in context
    assert "grade: A" in context
    assert "fresh: 是" in context


# ---------------------------------------------------------------------------
# #16 评分卡
# ---------------------------------------------------------------------------

def test_score_card_full_and_missing():
    card = compute_score_card(
        financial={"metrics": {"净资产收益率(ROE)": 24.47, "归属母公司净利润增长率": -0.246}},
        quote={"涨跌幅": 1.5, "市盈率-动态": 22.55, "换手率": 3.2},
        signals=[{"name": "MACD金叉", "type": "bullish"}],
        profile={"行业": "白酒", "总市值": 1000},
    )
    assert card["total"] == sum(dim["score"] for dim in card["dimensions"].values())
    assert 0 <= card["total"] <= 100
    # ROE 24.47 → 满分 0.6 权重；增速 -24.6% → 0 → 18/30
    assert card["dimensions"]["financial_quality"]["score"] == 18
    assert card["tier"] in {"优秀", "良好", "中性", "偏弱"}

    empty = compute_score_card()
    assert empty["dimensions"]["financial_quality"]["score"] == 0  # 无数据 → 0 分
    assert {"ROE", "净利润增速"} <= set(empty["missing"])


def test_capital_dimension_uses_fund_flow_direction():
    """有资金流明细时按主力净流入方向打分（不再只看换手率）。"""
    inflow = [{"主力净流入-净占比": 4.0}] * 20
    outflow = [{"主力净流入-净占比": -4.0}] * 20
    # 换手率同为 0.17%（大盘蓝筹常态），资金方向不同得分必须拉开
    low = compute_score_card(quote={"换手率": 0.17}, fund_flow=outflow)["dimensions"]["capital"]
    high = compute_score_card(quote={"换手率": 0.17}, fund_flow=inflow)["dimensions"]["capital"]
    assert high["score"] >= 7
    assert low["score"] <= 2
    assert "主力净流入净占比均值" in high["basis"]


def test_capital_dimension_turnover_fallback_not_zero():
    """资金流缺失时回退换手率分段：低换手蓝筹不再直接 0 分。"""
    low_turnover = compute_score_card(quote={"换手率": 0.17})["dimensions"]["capital"]
    mid_turnover = compute_score_card(quote={"换手率": 3.0})["dimensions"]["capital"]
    assert low_turnover["score"] >= 2
    assert mid_turnover["score"] > low_turnover["score"]
    assert "分段映射" in low_turnover["basis"]


def test_score_num_and_ratio_conventions():
    assert score_num("1,234.56") == 1234.56
    assert score_num(None) is None
    # 增长率小数 → 百分数；比率百分数不动
    assert score_ratio(-0.246) == pytest.approx(-24.6)
    assert score_ratio(24.47) == 24.47
    assert score_ratio(None) is None


# ---------------------------------------------------------------------------
# #17 目标价与盈亏比
# ---------------------------------------------------------------------------

def test_price_targets_with_klines():
    prices = [100.0 + i for i in range(30)]
    klines = [
        {"收盘": p, "最高": p * 1.02, "最低": p * 0.98}
        for p in prices
    ]
    result = compute_price_targets(quote={"最新价": 129.0, "市盈率-动态": 20}, klines=klines)
    assert result["available"] is True
    assert len(result["targets"]) == 3
    tiers = {t["tier"] for t in result["targets"]}
    assert tiers == {"悲观", "中性", "乐观"}
    assert result["stop_loss"] < result["current_price"]
    # 盈亏比：乐观 > 悲观（止损固定在下方）；悲观/中性锚低于现价时盈亏比为负属正常（趋势中回落目标）
    rr = {t["tier"]: t["reward_risk"] for t in result["targets"]}
    assert rr["乐观"] > rr["悲观"]
    assert rr["中性"] >= rr["悲观"]


def test_price_targets_without_price():
    result = compute_price_targets(quote={}, klines=[])
    assert result["available"] is False
    assert result["targets"] == []


# ---------------------------------------------------------------------------
# #18 强制风险条件
# ---------------------------------------------------------------------------

def test_risk_gate_blocks_buy_with_insufficient_evidence():
    targets = compute_price_targets(quote={"最新价": 100.0}, klines=[{"收盘": 100, "最高": 101, "最低": 99}])
    card = compute_score_card(quote={"涨跌幅": 1, "换手率": 2, "市盈率-动态": 20})
    risk = build_risk_conditions(quote={"最新价": 100}, targets=targets, score_card=card, evidence_count=1)
    assert risk["can_buy"] is False
    assert risk["conditions"]  # ≥3 条
    assert len(risk["conditions"]) >= 3
    streamer = RiskGateStreamer(risk)
    gated = streamer.feed("该股基本面扎实，建议买入并长期持有。") + streamer.flush()
    assert "建议买入" not in gated
    assert "观察" in gated
    final, notice = enforce_risk_gate(gated, risk)
    assert "不构成投资建议" in final
    assert notice and "风险门" in notice


def test_risk_gate_allows_buy_with_full_evidence():
    targets = compute_price_targets(quote={"最新价": 100.0}, klines=[{"收盘": 100, "最高": 101, "最低": 99}])
    card = compute_score_card(
        quote={"涨跌幅": 1.5, "换手率": 4.0, "市盈率-动态": 15},
        financial={"metrics": {"净资产收益率(ROE)": 20.0, "归属母公司净利润增长率": 0.4}},
        signals=[{"name": "MACD金叉", "type": "bullish"}],
        profile={"行业": "x"},
    )
    risk = build_risk_conditions(quote={"最新价": 100}, targets=targets, score_card=card, evidence_count=3)
    assert risk["can_buy"] is True
    assert enforce_risk_gate("结论：可关注。", risk) == ("结论：可关注。", "")
    section = format_risk_section(risk)
    assert "结论资格" in section
    assert "止损位" in section


# ---------------------------------------------------------------------------
# #2 akshare CSV fixture（离线回放）
# ---------------------------------------------------------------------------

def test_akshare_fixture_save_and_replay(tmp_path, monkeypatch):
    from app.config import settings
    from app.utils import akshare_fixture

    monkeypatch.setattr(settings, "AK_REPLAY_FIXTURES", True)
    monkeypatch.setattr(settings, "AK_FIXTURE_DIR", tmp_path)

    rows = [{"代码": "600519", "名称": "贵州茅台", "最新价": 1481.78}]
    path = akshare_fixture.save_rows("stock_spot_all", (), {}, rows)
    assert path is not None and path.is_file()

    loaded = akshare_fixture.try_load_rows("stock_spot_all", (), {})
    assert loaded is not None
    assert loaded[0]["代码"] == "600519"
    # 数值列以字符串往返，由下游 _clean/pd.to_numeric 归一
    frame = akshare_fixture.fixture_frame(loaded)
    assert list(frame.columns) == ["代码", "名称", "最新价"]

    # 参数不同 → 不同文件
    assert akshare_fixture.try_load_rows("stock_spot_all", ("x",), {}) is None
    # 关闭回放 → None
    monkeypatch.setattr(settings, "AK_REPLAY_FIXTURES", False)
    assert akshare_fixture.try_load_rows("stock_spot_all", (), {}) is None


def test_mx_quota_hint_semantics():
    from app.utils.mx_quota import MX_QUOTA_HINT, RATE_LIMITED_HINT

    # 语义收敛：不再出现"今日妙想调用额度已用尽"这种用户不可理解的话术开头
    assert "妙想兜底额度用尽" in MX_QUOTA_HINT
    assert "限流" in RATE_LIMITED_HINT
    from app.utils.mx_http import mx_result_to_http

    ok = mx_result_to_http({"success": True, "_mx_meta": {"quota_exhausted": True, "channel": "akshare:screener"}})
    assert RATE_LIMITED_HINT in ok["message"]
