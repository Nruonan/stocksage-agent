"""阶段 6 落地项单测：报告快照聚合 / 增量刷新判定 / 渲染 / 任务模型。

全部离线（不联网）：快照采集器通过 monkeypatch 替换，验证编排与落盘逻辑。
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT, BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest

from app.services import report_renderer, report_service


# ---------------------------------------------------------------------------
# 测试工具：构造快照
# ---------------------------------------------------------------------------

def _fake_block(data, label="测试", period="", quarter_key="20260930"):
    return {
        "label": label,
        "data": data,
        "error": None,
        "fetched_at": "2026-12-03T10:00:00",
        "period": period,
        "quarter_key": quarter_key,
    }


def _make_snapshot(code="600519", as_of="2026-12-03") -> dict:
    return {
        "code": code,
        "name": "贵州茅台",
        "style": "standard",
        "as_of": as_of,
        "updated_at": "2026-12-03T10:00:00",
        "quarter_key": "20260930",
        "blocks": {
            "quote": _fake_block({"rows": [
                {
                    "名称": "贵州茅台", "代码": "600519", "最新价": 1481.78, "涨跌幅": 0.05,
                    "换手率": 0.32, "市盈率-动态": 22.55, "市净率": 6.83, "总市值": 18600e8,
                }
            ]}, "行情快照"),
            "kline": _fake_block({"rows": [
                {"日期": f"2026-12-{d:02d}", "开盘": 1480, "收盘": 1481 + d, "最低": 1470, "最高": 1490, "成交量": 10000 + d}
                for d in range(1, 11)
            ]}, "K线数据"),
            "indicators": _fake_block({
                "indicators": [
                    {"日期": f"2026-12-{d:02d}", "dif": 1.0 + d, "dea": 0.8 + d, "macd": 0.4,
                     "k": 60 + d, "d": 55, "j": 70, "rsi6": 55, "rsi12": 52, "rsi24": 50}
                    for d in range(1, 11)
                ],
                "signals": [{"date": "2026-12-10", "name": "MACD金叉", "type": "bullish", "detail": "DIF 上穿 DEA"}],
                "signal_summary": "MACD金叉（bullish）",
            }, "技术指标"),
            "financial": _fake_block({"period": "20260930", "metrics": {"净资产收益率(ROE)": 24.47}}, "财务摘要", period="20260930"),
            "statements": _fake_block({
                "资产负债表": [{"报告日": "20260930", "货币资金": 1.0, "资产总计": 2.0}],
                "利润表": [{"报告日": "20260930", "营业总收入": 3.0, "净利润": 1.0}],
                "现金流量表": [{"报告日": "20260930", "经营活动产生的现金流量净额": 0.5}],
            }, "三大报表", period="20260930"),
            "fund_flow": _fake_block({"rows": [
                {"日期": "2026-12-01", "主力净流入-净额": -1e6, "主力净流入-净占比": -3.2},
                {"日期": "2026-12-02", "主力净流入-净额": 5e5, "主力净流入-净占比": 1.1},
            ]}, "资金流向"),
            "holders": _fake_block({"rows": [
                {"股东名称": "中国贵州茅台酒厂集团", "股份类型": "流通A股", "持股数量": 606943400, "持股比例": 48.27, "报告期": "20260930"}
            ]}, "股东研究", period="20260930"),
            "main_business": _fake_block({
                "rows": [{"报告日期": "2026-09-30", "分类类型": "按产品分类", "主营构成": "茅台酒", "主营收入": 1e11, "收入比例": 0.86}],
                "periods": ["2026-09-30"],
            }, "主营构成", period="2026-09-30"),
            "equity_events": _fake_block({
                "dividends": [{"公告日期": "2026-06-22", "送股": 0, "转增": 0, "派息": 280.242, "进度": "实施", "除权除息日": "2026-06-26"}],
                "restricted": [],
                "hold_changes": [],
            }, "股权事件"),
            "institution": _fake_block({
                "ratings": [{"评级日期": "2026-12-02", "评级机构": "国泰海通证券", "最新评级": "买入", "目标价": None, "分析师": "张三"}],
                "fund_hold": [{"持有基金家数": 1146, "持股总数": 47813954, "持股市值": 6.02e10, "持股变化": "增仓", "报告期": "20260930"}],
                "margin": {"date": "20261201", "rows": [{"信用交易日期": "20261201", "融资余额": 10000}]},
                "lhb": [],
            }, "机构研究"),
            "news": _fake_block({
                "news": [{"发布时间": "2026-12-02 10:00:00", "新闻标题": "贵州茅台公告", "文章来源": "证券时报"}],
                "notices": [{"公告日期": "2026-12-01", "公告标题": "关于分红实施公告"}],
                "research": [],
            }, "资讯公告"),
        },
    }


# ---------------------------------------------------------------------------
# 快照聚合与增量刷新（#36 / #40）
# ---------------------------------------------------------------------------

def _patch_fetchers(monkeypatch, base: dict, *, fail: list[str] | None = None):
    """把 _FETCHERS 字典内全部采集器替换为读 base 快照的 stub（fail 列表内的章节抛错）。"""
    fail = fail or []

    def _make(key):
        def _fetch(code):
            if key in fail:
                raise RuntimeError(f"{key} offline failure")
            return base["blocks"][key]["data"]
        return _fetch

    monkeypatch.setattr(
        report_service, "_FETCHERS", {key: _make(key) for key in report_service._FETCHERS}
    )


def test_collect_snapshot_offline_all_blocks(monkeypatch, tmp_path):
    """全部采集器替换后，快照 11 个章节齐全并落盘。"""
    monkeypatch.setattr(report_service, "_snapshot_dir", lambda c: tmp_path / c.upper())
    (tmp_path / "600519").mkdir(exist_ok=True)
    base = _make_snapshot()
    _patch_fetchers(monkeypatch, base)

    stages = []

    def _cb(block, progress, detail):
        stages.append((block, progress))

    snapshot = report_service.collect_snapshot("600519", name="贵州茅台", progress_cb=_cb)
    assert set(snapshot["blocks"].keys()) == {k for k, _ in report_service.REPORT_BLOCKS}
    assert snapshot["code"] == "600519"
    assert snapshot["as_of"]
    assert snapshot["snapshot_path"]
    assert Path(snapshot["snapshot_path"]).exists()
    # 进度回调覆盖每个章节 + 1 次 done，且单调递增
    assert len(stages) == len(report_service.REPORT_BLOCKS) + 1
    progresses = [p for _, p in stages]
    assert progresses == sorted(progresses)
    # 单章节错误不拖垮整体（reuse=False 强制重拉，不受旧快照复用影响）
    _patch_fetchers(monkeypatch, base, fail=["news"])
    snapshot2 = report_service.collect_snapshot("600519", name="贵州茅台", reuse=False)
    assert snapshot2["blocks"]["news"]["error"]
    assert snapshot2["blocks"]["quote"]["data"]


def test_collect_reuses_quarterly_blocks_across_days(monkeypatch, tmp_path):
    """季度级章节跨日复用：报告期未变不重拉（#40）。"""
    monkeypatch.setattr(report_service, "_snapshot_dir", lambda c: tmp_path / c.upper())
    (tmp_path / "600519").mkdir(exist_ok=True)
    base = _make_snapshot(as_of="2026-12-02")
    # 昨天的快照：行情类与季度级都齐
    for key, block in base["blocks"].items():
        block["quarter_key"] = report_service._latest_quarter_key()
        block["period"] = block["period"] or "20260930"
    old = dict(base)
    old["as_of"] = "2026-12-02"
    report_service._save_snapshot(old)

    called = []

    def _spy(name):
        def _fetch(code):
            called.append(name)
            return base["blocks"][name]["data"]
        return _fetch

    monkeypatch.setattr(
        report_service, "_FETCHERS", {key: _spy(key) for key in report_service._FETCHERS}
    )

    snapshot = report_service.collect_snapshot("600519", name="贵州茅台")
    # 季度级章节全部复用
    for key in report_service._QUARTERLY_BLOCKS:
        assert snapshot["blocks"][key].get("reused") is True
    # 行情类章节跨日重拉
    for key, _label in report_service.REPORT_BLOCKS:
        if key not in report_service._QUARTERLY_BLOCKS:
            assert snapshot["blocks"][key].get("reused") is None
            assert key in called


def test_collect_refetches_when_quarter_changes(monkeypatch, tmp_path):
    """报告期跨季度后重拉（#40）。"""
    monkeypatch.setattr(report_service, "_snapshot_dir", lambda c: tmp_path / c.upper())
    (tmp_path / "600519").mkdir(exist_ok=True)
    base = _make_snapshot()
    old = dict(base)
    old["as_of"] = "2026-09-01"
    # 旧快照的 quarter_key 是上一季度
    for block in old["blocks"].values():
        block["quarter_key"] = "20250630"
    report_service._save_snapshot(old)

    called = []

    def _fetch(code, k=""):
        called.append(k)
        return base["blocks"][k]["data"]

    monkeypatch.setattr(
        report_service, "_FETCHERS", {key: (lambda c, k=key: _fetch(c, k)) for key in report_service._FETCHERS}
    )

    snapshot = report_service.collect_snapshot("600519")
    for key in report_service._QUARTERLY_BLOCKS:
        assert key in called


def test_load_latest_snapshot(monkeypatch, tmp_path):
    monkeypatch.setattr(report_service, "_snapshot_dir", lambda c: tmp_path / c.upper())
    (tmp_path / "600519").mkdir(exist_ok=True)
    report_service._save_snapshot(_make_snapshot(as_of="2026-12-01"))
    report_service._save_snapshot(_make_snapshot(as_of="2026-12-03"))
    latest = report_service.load_latest_snapshot("600519")
    assert latest["as_of"] == "2026-12-03"


def test_block_summary():
    snapshot = _make_snapshot()
    snapshot["blocks"]["news"]["error"] = "boom"
    snapshot["blocks"]["quote"]["reused"] = True
    summary = report_service.block_summary(snapshot)
    assert "news" in summary["failed"]
    assert "quote" in summary["reused"]
    assert "kline" in summary["ok"]


# ---------------------------------------------------------------------------
# 渲染（#38）
# ---------------------------------------------------------------------------

def test_render_report_html(tmp_path, monkeypatch):
    """快照 → HTML 产物：标题、章节与免责声明齐全，产物落盘 outputs/reports。"""
    from app.config import settings

    out_root = tmp_path / "out"
    monkeypatch.setattr(report_renderer, "_output_root", lambda: out_root)

    snapshot = _make_snapshot()
    score = {
        "total": 72,
        "grade": "良好",
        "dimensions": {
            "financial_quality": {"label": "财务质量", "score": 24, "weight": 30},
            "momentum": {"label": "弹性/动量", "score": 15, "weight": 20},
        },
    }
    result = report_renderer.render_report_html(snapshot, score_card=score)
    html = Path(result["path"]).read_text(encoding="utf-8")
    assert result["file_name"] == "600519-2026-12-03.html"
    assert "贵州茅台（600519）深度研究报告" in html
    assert "财务摘要（报告期 20260930）" in html
    assert "三大报表" in html or "资产负债表" in html
    assert "十大股东" in html
    assert "免责声明" in html
    assert "不构成任何投资建议" in html
    assert "echarts" in html.lower()
    # ECharts 数据注入
    assert "macd" in html.lower()
    # 评分卡渲染
    assert "财务质量" in html


def test_render_handles_missing_blocks(tmp_path, monkeypatch):
    """章节缺失时渲染不崩溃，只少渲染对应卡片。"""
    out_root = tmp_path / "out"
    monkeypatch.setattr(report_renderer, "_output_root", lambda: out_root)
    snapshot = _make_snapshot()
    snapshot["blocks"] = {"quote": snapshot["blocks"]["quote"]}
    result = report_renderer.render_report_html(snapshot)
    html = Path(result["path"]).read_text(encoding="utf-8")
    assert "深度研究报告" in html
    assert "十大股东" not in html


# ---------------------------------------------------------------------------
# 金额/股数换算
# ---------------------------------------------------------------------------

def test_amount_and_share_humanized_in_report(tmp_path, monkeypatch):
    """报表/股东/主营/机构章节的「元/股」大数必须换算成亿、万，不能裸露长数字。"""
    import re

    out_root = tmp_path / "out"
    monkeypatch.setattr(report_renderer, "_output_root", lambda: out_root)
    snapshot = _make_snapshot()
    snapshot["blocks"]["main_business"]["data"]["rows"][0]["主营收入"] = 112925500000.0
    snapshot["blocks"]["holders"]["data"]["rows"][0]["持股数量"] = 606943400
    snapshot["blocks"]["statements"]["data"]["利润表"][0]["营业总收入"] = 1.16e11

    html = Path(report_renderer.render_report_html(snapshot)["path"]).read_text(encoding="utf-8")
    assert "1129.26亿元" in html          # 主营收入
    assert "1160.00亿元" in html          # 营业总收入
    assert "6.07亿股" in html             # 持股数量
    # 无裸露的长数字 / 科学计数法
    assert not re.findall(r">\s*-?\d{9,}\s*<", html)
    assert "e+11" not in html
    # 比率与每股指标不换算
    assert "24.47" in html


def test_unit_helpers_keep_ratios():
    """换算辅助函数：金额/股数换算，比率与每股指标原样保留。"""
    assert report_renderer._money(1.2e9) == "12.00亿元"
    assert report_renderer._shares(606943400) == "6.07亿股"
    assert report_renderer._humanize_row({"净资产收益率(ROE)": 24.47})["净资产收益率(ROE)"] == 24.47
    assert report_renderer._humanize_row({"每股收益": 1.23})["每股收益"] == 1.23
    assert report_renderer._humanize_row({"融资余额": 1.4e9}, money=("融资余额",))["融资余额"] == "14.00亿元"


# ---------------------------------------------------------------------------
# 任务模型（#37）
# ---------------------------------------------------------------------------

def test_report_job_model_to_dict():
    from app.models.report_job import ReportJob

    job = ReportJob(user_id="u1", stock_code="600519", stock_name="贵州茅台", style="standard", status="pending")
    d = job.to_dict()
    assert d["status"] == "pending"
    assert d["stock_code"] == "600519"
    assert "started_at" in d


def test_snapshot_quarter_key_matches_periods():
    """季度 key 与最近报告期一致，保证跨任务复用判定正确。"""
    from datetime import date

    q = report_service._latest_quarter_key()
    today = date.today().strftime("%Y%m%d")
    assert q <= today
    assert q.endswith(("0331", "0630", "0930", "1231"))
