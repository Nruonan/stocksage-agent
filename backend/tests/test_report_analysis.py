"""深度报告 AI 分析层离线单测（不联网、不调 LLM）。

覆盖：证据包缺失标注、分章降级、全失败返回 None、估值相对分位、渲染产物结构。
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from agents.langchain_runtime.deep_research import compute_score_card
from app.services import report_analysis_service as ras
from app.services import report_renderer


def _snapshot() -> dict:
    """最小可用快照：行情 + K线 + 指标 + 财务 + 一个采集失败的块。"""
    klines = [
        {"日期": f"2026-11-{i:02d}", "开盘": 100 + i, "收盘": 101 + i, "最高": 103 + i, "最低": 99 + i, "成交量": 1000 + i}
        for i in range(1, 21)
    ]
    indicators = [
        {
            "日期": k["日期"],
            "dif": 0.5, "dea": 0.3, "macd": 0.4,
            "k": 60.0, "d": 55.0, "j": 70.0,
            "rsi6": 58.0, "rsi12": 55.0, "rsi24": 52.0,
            "ma5": 110.0, "ma10": 108.0, "ma20": 105.0, "ma60": 100.0,
            "boll_up": 118.0, "boll_mid": 108.0, "boll_low": 98.0,
        }
        for k in klines
    ]
    return {
        "code": "600519",
        "name": "测试股",
        "as_of": "2026-12-03",
        "blocks": {
            "quote": {"data": {"rows": [{"名称": "测试股", "最新价": 112.0, "涨跌幅": 1.2, "换手率": 2.0, "市盈率-动态": 30.0}]}},
            "kline": {"data": {"rows": klines}},
            "indicators": {"data": {"indicators": indicators, "klines": klines, "signals": [{"name": "MACD金叉", "type": "bullish", "date": "2026-11-20"}]}},
            "financial": {"data": {"period": "2026三季报", "metrics": {"净资产收益率(ROE)": "18.5%", "归属母公司净利润增长率": 0.25}}},
            "fund_flow": {"error": "触发东方财富限流", "data": None},
        },
    }


def test_evidence_marks_failed_block():
    snapshot = _snapshot()
    evidence = ras.build_evidence(
        snapshot,
        score_card=compute_score_card(),
        targets={"available": False},
        risk={},
        score_card_text="评分卡",
        risk_text="风险门",
    )
    assert "本节缺失" in evidence["fund_flow"]
    assert "触发东方财富限流" in evidence["fund_flow"]
    assert evidence["macro"] == "无数据"


def test_analyze_report_degrades_per_section(monkeypatch):
    """单章失败不影响其它章，失败章节记入 failed。"""

    def fake_invoke(prompt: str) -> str:
        if "同业对标" in prompt:
            raise RuntimeError("模型超时")
        return "## 小标题\n\n正文引用 ROE 18.5%（财务摘要）。"

    monkeypatch.setattr(ras, "_invoke_llm", fake_invoke)
    result = ras.analyze_report(
        _snapshot(),
        score_card=compute_score_card(),
        targets={"available": False},
        risk={"can_buy": False, "conclusion_level": "仅允许观察类结论"},
        score_card_text="评分卡",
        risk_text="风险门",
    )
    assert result is not None
    ids = {s["id"] for s in result["sections"]}
    assert "core" in ids and "peers" not in ids
    assert [f["id"] for f in result["failed"]] == ["peers"]


def test_analyze_report_returns_none_when_all_fail(monkeypatch):
    def boom(prompt: str) -> str:
        raise RuntimeError("上游 401")

    monkeypatch.setattr(ras, "_invoke_llm", boom)
    result = ras.analyze_report(
        _snapshot(),
        score_card=compute_score_card(),
        targets={},
        risk={},
        score_card_text="",
        risk_text="",
    )
    assert result is None


def test_valuation_uses_peer_median_when_available():
    """有同业中位时按相对分位打分；无同业数据回退绝对阈值并标代理。"""
    relative = compute_score_card(
        quote={"市盈率-动态": 52.52},
        peers={"stats": {"pe_median": 68.2, "count": 120, "self_pe_percentile": 38.5}},
    )["dimensions"]["valuation"]
    absolute = compute_score_card(quote={"市盈率-动态": 52.52})["dimensions"]["valuation"]

    assert relative["score"] > 0  # 相对行业不贵，不再归零
    assert relative["status"] == "ok"
    assert absolute["status"] == "proxy"  # 无同业数据 → 代理口径
    assert absolute["score"] == 0


def test_render_report_includes_hero_and_analysis(tmp_path, monkeypatch):
    monkeypatch.setattr(report_renderer, "_output_root", lambda: tmp_path)
    analysis = {
        "sections": [
            {"id": "core", "title": "核心判断", "markdown": "**结论：观察。**"},
            {"id": "macro", "title": "宏观与周期定位", "markdown": "| 指标 | 值 |\n|---|---|\n| CPI | 0.7 |"},
        ],
        "failed": [{"id": "peers", "title": "同业对标", "error": "timeout"}],
    }
    decision = {
        "score_card": compute_score_card(quote={"市盈率-动态": 30}),
        "targets": {"available": True, "current_price": 112.0, "stop_loss": 100.0, "targets": [{"tier": "中性", "price": 120.0, "upside_pct": 7.1, "reward_risk": 1.2}]},
        "risk": {"can_buy": False, "conclusion_level": "仅允许观察类结论"},
    }
    out = report_renderer.render_report_html(
        _snapshot(), score_card=decision["score_card"], decision=decision, analysis=analysis
    )
    html = Path(out["path"]).read_text(encoding="utf-8")
    assert "核心判断" in html
    assert "hero-metrics" in html
    assert "仅允许观察类结论" in html
    assert "macdChart" in html and "bollChart" in html
    assert "<table>" in html  # markdown 表格已转 HTML
    assert "同业对标" in html  # 失败章节仍被披露
    assert "{%" not in html
