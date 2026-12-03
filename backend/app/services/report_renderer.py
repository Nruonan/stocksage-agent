"""深度报告 HTML 渲染（#38）。

Jinja2 模板渲染而非 AI 手写：产物 ``outputs/reports/{code}-{as_of}.html``，
内嵌 ECharts（K线 + 成交量、MACD/KDJ/RSI 副图、评分雷达由深通道评分卡提供时渲染）。
快照里每个章节块都标注数据时点（fetched_at / period），与 #40 增量刷新共用。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path

from jinja2 import Environment, BaseLoader, StrictUndefined

from app.utils.units import format_cn_number, humanize_amount_row

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "report"
_OUTPUT_DIR_NAME = "reports"

_env: Environment | None = None


def _get_env() -> Environment:
    global _env
    if _env is None:
        _env = Environment(
            loader=BaseLoader(),
            autoescape=True,
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
    return _env


def _output_root() -> Path:
    from app.config import settings

    root = settings.PROJECT_ROOT / "outputs" / _OUTPUT_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# 金额/股数换算（快照里的报表、股东、主营、股权、机构、资金章节都是 akshare 原始「元/股」口径，
# 直接展示会出现 112925500000 这类长数字，统一在此换算成「亿元/亿股」）
# ---------------------------------------------------------------------------

def _money(value):
    return format_cn_number(value, unit="元")


def _shares(value):
    return format_cn_number(value, unit="股")


def _humanize_row(row: dict, *, money=(), shares=()) -> dict:
    """按字段名自动换算，再用显式字段清单补齐名称无「元/股」线索的列。"""
    out = humanize_amount_row(row)
    for key in money:
        if key in out:
            out[key] = _money(row.get(key))
    for key in shares:
        if key in out:
            out[key] = _shares(row.get(key))
    return out


# ---------------------------------------------------------------------------
# 快照 → 视图模型
# ---------------------------------------------------------------------------

def _quote_view(block: dict | None) -> dict:
    """行情快照 → 页头摘要（最新价/涨跌幅/换手/市值/PE/PB）。"""
    if not block or block.get("error") or not block.get("data"):
        return {}
    data = block["data"]
    rows = data.get("rows") or []
    if not rows:
        return {}
    row = rows[0]
    fields = (
        "名称", "代码", "最新价", "涨跌幅", "涨跌额", "今开", "最高", "最低", "昨收",
        "成交量", "成交额", "换手率", "量比", "市盈率-动态", "市净率", "总市值", "流通市值",
        "60日涨跌幅", "年初至今涨跌幅",
    )
    return {f: row.get(f) for f in fields if row.get(f) not in (None, "", "--")}


def _kline_series(kline_block: dict | None, indicator_block: dict | None) -> dict:
    """K线 + 成交量 + MACD/KDJ/RSI 副图的 ECharts 数据。"""
    rows = []
    if kline_block and not kline_block.get("error") and kline_block.get("data"):
        rows = kline_block["data"].get("rows") or []
    inds = []
    if indicator_block and not indicator_block.get("error") and indicator_block.get("data"):
        inds = indicator_block["data"].get("indicators") or []
    if not rows:
        return {"available": False}

    dates = [str(r.get("日期") or "") for r in rows]
    k = [
        [r.get("开盘"), r.get("收盘"), r.get("最低"), r.get("最高")]
        for r in rows
    ]
    vols = [r.get("成交量") for r in rows]
    # 指标与 K 线按日期对齐（indicator_service 输出与 klines 等长，这里再保险对齐一次）
    ind_by_date = {str(i.get("日期") or ""): i for i in inds}
    macd = [[ind_by_date.get(d, {}).get("dif"), ind_by_date.get(d, {}).get("dea"), ind_by_date.get(d, {}).get("macd")] for d in dates]
    kdj = [[ind_by_date.get(d, {}).get("k"), ind_by_date.get(d, {}).get("d"), ind_by_date.get(d, {}).get("j")] for d in dates]
    rsi = [[ind_by_date.get(d, {}).get("rsi6"), ind_by_date.get(d, {}).get("rsi12"), ind_by_date.get(d, {}).get("rsi24")] for d in dates]
    signals = []
    if indicator_block and not indicator_block.get("error") and indicator_block.get("data"):
        signals = indicator_block["data"].get("signals") or []
    boll = [
        [
            ind_by_date.get(d, {}).get("boll_up"),
            ind_by_date.get(d, {}).get("boll_mid"),
            ind_by_date.get(d, {}).get("boll_low"),
        ]
        for d in dates
    ]
    ma = [
        [
            ind_by_date.get(d, {}).get("ma5"),
            ind_by_date.get(d, {}).get("ma10"),
            ind_by_date.get(d, {}).get("ma20"),
            ind_by_date.get(d, {}).get("ma60"),
        ]
        for d in dates
    ]
    return {
        "available": True,
        "dates": dates,
        "k": k,
        "vols": vols,
        "macd": macd,
        "kdj": kdj,
        "rsi": rsi,
        "boll": boll,
        "ma": ma,
        "signals": signals[-8:],
        "signal_summary": (indicator_block["data"] or {}).get("signal_summary", ""),
    }


def _statements_view(block: dict | None) -> list[dict]:
    """三大报表 → 每表最近 4 期的关键行。"""
    if not block or block.get("error") or not block.get("data"):
        return []
    data = block["data"]
    key_rows: dict[str, list[str]] = {
        "资产负债表": ["货币资金", "存货", "流动资产合计", "资产总计", "流动负债合计", "负债合计", "归属于母公司股东权益合计", "所有者权益(或股东权益)合计", "归属于母公司股东的权益"],
        "利润表": ["营业总收入", "营业收入", "营业成本", "销售费用", "管理费用", "研发费用", "净利润", "归属于母公司所有者的净利润", "基本每股收益"],
        "现金流量表": ["经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额", "现金及现金等价物净增加额", "期末现金及现金等价物余额"],
    }
    tables = []
    for name, wanted in key_rows.items():
        rows = data.get(name) or []
        if not rows:
            continue
        periods = [str(r.get("报告日") or "") for r in rows]
        items = []
        for field in wanted:
            values = []
            for r in rows:
                v = r.get(field)
                # 逐值换算：字段名自带单位线索（净利润/资产/现金…），每股与比率类原样保留
                values.append(None if v in (None, "") else humanize_amount_row({field: v})[field])
            if all(v is None for v in values):
                continue
            items.append({"field": field, "values": values})
        tables.append({"name": name, "periods": periods, "items": items})
    return tables


def _fund_flow_view(block: dict | None) -> dict:
    """资金流章节视图。块存在但采集失败时带上原因，报告里显式标注「本节暂缺」。"""
    if not block:
        return {"available": False}
    if not block.get("data"):
        raw = str(block.get("error") or "").strip()
        if "限流" in raw or "熔断" in raw:
            reason = "东方财富资金流接口触发限流，稍后重新生成即可补齐"
        else:
            reason = raw[:80] or "未采集到该标的的资金流数据"
        return {"available": False, "reason": reason}
    rows = block["data"].get("rows") or []
    if not rows:
        return {"available": False, "reason": "接口未返回该标的的资金流明细"}
    recent = rows[-20:]
    # 「主力净流入-净额」不含「金额/资金」等关键词，units 规则匹配不到，这里按后缀显式换算
    money_fields = tuple(k for k in rows[-1] if str(k).endswith("-净额"))
    return {
        "available": True,
        "dates": [str(r.get("日期") or "") for r in recent],
        # 图表需要数值，保持原始量级（轴标签按「亿」格式化）
        "main_net": [r.get("主力净流入-净额") for r in recent],
        "main_pct": [r.get("主力净流入-净占比") for r in recent],
        "rows": [_humanize_row(r, money=money_fields) for r in rows[-5:]],
    }


def _holders_view(block: dict | None) -> list[dict]:
    """十大股东 → 归一化列名并换算股数。

    akshare `stock_gdfx_top_10_em` 返回 `持股数` / `占总股本持股比例`，
    模板按 `持股数量` / `持股比例` 渲染，这里统一列名并补百分比后缀。
    """
    if not block or block.get("error") or not block.get("data"):
        return []
    rows = block["data"].get("rows") or []
    out = []
    for raw in rows:
        row = _humanize_row(raw, shares=("持股数", "持股数量"))
        shares = row.get("持股数量") if row.get("持股数量") is not None else row.get("持股数")
        ratio = row.get("持股比例") if row.get("持股比例") is not None else row.get("占总股本持股比例")
        row["持股数量"] = shares if shares is not None else "—"
        if isinstance(ratio, (int, float)):
            row["持股比例"] = f"{ratio}%"
        else:
            row["持股比例"] = ratio if ratio is not None else "—"
        out.append(row)
    return out

def _main_biz_view(block: dict | None) -> dict:
    if not block or block.get("error") or not block.get("data"):
        return {"rows": [], "periods": []}
    data = block["data"]
    return {
        "rows": [_humanize_row(r) for r in (data.get("rows") or [])],
        "periods": data.get("periods") or [],
    }


def _equity_view(block: dict | None) -> dict:
    if not block or block.get("error") or not block.get("data"):
        return {"dividends": [], "restricted": [], "hold_changes": []}
    data = block["data"]
    restricted = [
        _humanize_row(
            r,
            money=("实际解禁数量市值",),
            shares=("解禁数量", "实际解禁数量", "未解禁数量"),
        )
        for r in (data.get("restricted") or [])[:8]
    ]
    hold_changes = [
        _humanize_row(
            r,
            shares=("变动股份数量", "本次变动前持股数", "变动数", "本次变动后持股数", "当日结存股数"),
        )
        for r in (data.get("hold_changes") or [])[:8]
    ]
    return {
        "dividends": (data.get("dividends") or [])[:8],
        "restricted": restricted,
        "hold_changes": hold_changes,
    }


def _institution_view(block: dict | None) -> dict:
    if not block or block.get("error") or not block.get("data"):
        return {"ratings": [], "fund_hold": [], "margin": {"date": "", "rows": []}, "lhb": []}
    data = block["data"]
    margin = data.get("margin") or {"date": "", "rows": []}
    fund_hold = [
        _humanize_row(r, money=("持股市值",), shares=("持股总数", "持股增减"))
        for r in (data.get("fund_hold") or [])
    ]
    margin_rows = [
        _humanize_row(
            r,
            money=("融资余额", "融资买入额", "融资偿还额", "融券余额", "融资融券余额"),
            shares=("融券余量", "融券卖出量", "融券偿还量"),
        )
        for r in (margin.get("rows") or [])[:1]
    ]
    lhb = [
        _humanize_row(
            r,
            money=(
                "龙虎榜净买额", "龙虎榜买入额", "龙虎榜卖出额",
                "龙虎榜成交额", "市场总成交额",
            ),
        )
        for r in (data.get("lhb") or [])
    ]
    return {
        "ratings": data.get("ratings") or [],
        "fund_hold": fund_hold,
        "margin": {"date": margin.get("date", ""), "rows": margin_rows},
        "lhb": lhb,
    }


def _news_view(block: dict | None) -> dict:
    if not block or block.get("error") or not block.get("data"):
        return {"news": [], "notices": [], "research": []}
    data = block["data"]
    return {
        "news": data.get("news") or [],
        "notices": data.get("notices") or [],
        "research": data.get("research") or [],
    }


def _financial_view(block: dict | None) -> dict:
    if not block or block.get("error") or not block.get("data"):
        return {"period": "", "metrics": []}
    data = block["data"]
    metrics = data.get("metrics") or {}
    wanted = [
        "营业总收入", "净利润", "净资产收益率(ROE)", "每股收益", "毛利率",
        "资产负债率", "归属母公司净利润增长率", "营业总收入增长率",
    ]
    items = [{"name": k, "value": v} for k, v in metrics.items() if k in wanted]
    items += [{"name": k, "value": v} for k, v in metrics.items() if k not in wanted]
    return {"period": str(data.get("period") or ""), "metrics": items[:24]}


def _financial_table_view(block: dict | None) -> dict:
    """财务摘要 → 指标名 × 单期值的表格（展示最新一期 + period 标注）。"""
    if not block or block.get("error") or not block.get("data"):
        return {"period": "", "rows": []}
    data = block["data"]
    metrics = data.get("metrics") or {}
    wanted = [
        "营业总收入", "净利润", "净资产收益率(ROE)", "每股收益", "毛利率", "净利率",
        "资产负债率", "归属母公司净利润增长率", "营业总收入增长率",
    ]

    def _item(name: str, value):
        # 财务摘要里的营业总收入/净利润是「元」口径，按字段名换算；比率与每股指标原样保留
        return {"name": name, "value": humanize_amount_row({name: value})[name]}

    rows = [_item(k, v) for k, v in metrics.items() if k in wanted]
    extra = [_item(k, v) for k, v in metrics.items() if k not in wanted][:10]
    return {"period": str(data.get("period") or ""), "rows": rows + extra}


# ---------------------------------------------------------------------------
# 渲染入口
# ---------------------------------------------------------------------------

def _score_card_view(score_card: dict | None) -> dict | None:
    """评分卡 → 视图模型：补维度中文标签、统一字段名。

    deep_research.compute_score_card 返回 {total, tier, dimensions: {key: {score, weight, basis}}}
    （无 label 字段），模板与雷达图需要带标签的结构，这里统一归一化。
    """
    if not score_card or score_card.get("total") is None:
        return None
    try:
        from agents.langchain_runtime.deep_research.scoring import DIMENSION_LABELS
    except Exception:
        DIMENSION_LABELS = {}
    dimensions = []
    for key, dim in (score_card.get("dimensions") or {}).items():
        dimensions.append(
            {
                "key": key,
                "label": DIMENSION_LABELS.get(key, key),
                "score": dim.get("score", 0),
                "weight": dim.get("weight", 0),
                "basis": dim.get("basis", ""),
                "status": dim.get("status") or "ok",
            }
        )
    return {
        "total": score_card.get("total"),
        "tier": score_card.get("tier") or score_card.get("grade") or "",
        "available_weight": score_card.get("available_weight"),
        "coverage_pct": score_card.get("coverage_pct"),
        "tier_capped": score_card.get("tier_capped"),
        "dimensions": dimensions,
        "missing": score_card.get("missing") or [],
    }


def _peers_view(block: dict | None) -> dict:
    """同业对比：行业中位统计 + 可比公司行。"""
    if not block or block.get("error") or not block.get("data"):
        return {"available": False, "reason": (block or {}).get("error") or "未采集", "industry": "", "stats": {}, "rows": []}
    data = block["data"]
    return {
        "available": True,
        "reason": "",
        "industry": data.get("industry") or "",
        "stats": data.get("stats") or {},
        "rows": [_humanize_row(r, money=("总市值",)) for r in (data.get("peers") or [])],
    }


def _macro_view(block: dict | None) -> dict:
    """宏观环境：各指标最近 6 期。"""
    if not block or block.get("error") or not block.get("data"):
        return {"available": False, "reason": (block or {}).get("error") or "未采集", "rows": [], "missing": []}
    data = block["data"]
    indicators = data.get("indicators") or {}
    items = [
        {
            "label": item.get("label") or key,
            "latest": (item.get("latest") or {}).get("value"),
            "period": (item.get("latest") or {}).get("period"),
            "series": item.get("series") or [],
        }
        for key, item in indicators.items()
    ]
    return {"available": bool(items), "reason": "", "rows": items, "missing": data.get("missing") or []}


def _forecast_view(block: dict | None) -> dict:
    """业绩预告 / 快报。"""
    if not block or block.get("error") or not block.get("data"):
        return {"available": False, "reason": (block or {}).get("error") or "未采集", "forecast": [], "express": []}
    data = block["data"]
    forecast = data.get("forecast") or []
    express = data.get("express") or []
    return {
        "available": bool(forecast or express),
        "reason": "",
        "forecast": forecast[:6],
        "express": [_humanize_row(r, money=("营业收入", "净利润")) for r in express[:4]],
    }


def _markdown_to_html(text: str) -> str:
    """LLM 输出的 Markdown → HTML（表格/围栏代码/列表）。缺依赖时降级为段落。"""
    text = (text or "").strip()
    if not text:
        return ""
    try:
        import markdown

        return markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
    except Exception as exc:  # markdown 未安装或语法异常时不让整份报告失败
        logger.warning("Markdown 渲染失败，降级为纯文本段落: %s", exc)
        import html as html_lib

        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        return "".join(f"<p>{html_lib.escape(p)}</p>" for p in paragraphs)


def _analysis_view(analysis: dict | None) -> dict:
    """AI 分析产物 → 模板视图（markdown 转 HTML，保留章节顺序）。"""
    if not analysis:
        return {"available": False, "sections": [], "failed": [], "generated_at": ""}
    sections = []
    for item in analysis.get("sections") or []:
        sections.append(
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "html": _markdown_to_html(item.get("markdown") or ""),
            }
        )
    return {
        "available": bool(sections),
        "sections": sections,
        "failed": analysis.get("failed") or [],
        "generated_at": analysis.get("generated_at") or "",
    }


def _hero_view(decision: dict | None, analysis: dict | None, quote: dict, score_view: dict | None) -> dict:
    """结论先行卡：核心判断正文 + 5 项可复算的交易参数。

    只展示代码算得出的数字（现价/止损/目标/盈亏比/评分），不臆造仓位建议。
    """
    core_html = ""
    for item in (analysis or {}).get("sections") or []:
        if item.get("id") == "core":
            core_html = _markdown_to_html(item.get("markdown") or "")
            break

    targets = (decision or {}).get("targets") or {}
    risk = (decision or {}).get("risk") or {}
    metrics: list[dict] = []
    if quote.get("最新价") not in (None, "", "--"):
        metrics.append({"label": "现价", "value": quote.get("最新价")})
    if targets.get("stop_loss"):
        metrics.append({"label": "止损位", "value": targets.get("stop_loss")})
    neutral = next((t for t in (targets.get("targets") or []) if t.get("tier") == "中性"), None)
    if neutral:
        metrics.append({"label": "中性目标", "value": f"{neutral.get('price')}（{neutral.get('upside_pct')}%）"})
        metrics.append({"label": "盈亏比", "value": neutral.get("reward_risk")})
    if score_view and score_view.get("total") is not None:
        metrics.append({"label": "综合评分", "value": f"{score_view['total']}（{score_view.get('tier') or ''}）"})

    return {
        "available": bool(core_html or metrics),
        "verdict_html": core_html,
        "metrics": metrics,
        "gate_level": risk.get("conclusion_level") or "",
        "can_buy": bool(risk.get("can_buy")),
        "has_risk": bool(risk),
    }


def _kline_marklines(decision: dict | None) -> list[dict]:
    """K 线标注：止损位 + 三档目标价（只在有价格时画）。"""
    targets = (decision or {}).get("targets") or {}
    marks: list[dict] = []
    if targets.get("stop_loss"):
        marks.append({"name": "止损", "y": targets["stop_loss"], "color": "#c0392b"})
    for item in targets.get("targets") or []:
        if item.get("price"):
            marks.append({"name": f"{item.get('tier')}目标", "y": item.get("price"), "color": "#2e86c1"})
    return marks


def render_report_html(
    snapshot: dict,
    *,
    score_card: dict | None = None,
    decision: dict | None = None,
    analysis: dict | None = None,
) -> dict:
    """快照 → HTML 报告。

    score_card: 深通道评分卡（可选），提供时渲染评分雷达与维度条。
    decision: 评分卡/目标价/风险门三件套（可选），提供时渲染结论先行卡与 K 线标注。
    analysis: AI 分析产物（可选），提供时渲染 Step 0-8 章节正文。
    返回 {path, url_path, file_name}。
    """
    from jinja2 import FileSystemLoader

    env = _get_env()
    env.loader = FileSystemLoader(str(_TEMPLATE_DIR))
    template = env.get_template("report.html.j2")

    blocks = snapshot.get("blocks") or {}
    code = snapshot.get("code", "")
    name = snapshot.get("name", "")

    quote = _quote_view(blocks.get("quote"))
    kline = _kline_series(blocks.get("kline"), blocks.get("indicators"))
    financial = _financial_table_view(blocks.get("financial"))
    statements = _statements_view(blocks.get("statements"))
    fund_flow = _fund_flow_view(blocks.get("fund_flow"))
    holders = _holders_view(blocks.get("holders"))
    main_biz = _main_biz_view(blocks.get("main_business"))
    equity = _equity_view(blocks.get("equity_events"))
    institution = _institution_view(blocks.get("institution"))
    news = _news_view(blocks.get("news"))
    peers = _peers_view(blocks.get("peers"))
    macro = _macro_view(blocks.get("macro"))
    forecast = _forecast_view(blocks.get("forecast"))

    if kline.get("available"):
        kline["marklines"] = _kline_marklines(decision)

    generated_at = datetime.now().isoformat(timespec="seconds")
    score_view = _score_card_view(score_card)
    analysis_view = _analysis_view(analysis)
    hero = _hero_view(decision, analysis, quote, score_view)
    html = template.render(
        code=code,
        name=name or (quote.get("名称") or code),
        as_of=snapshot.get("as_of", ""),
        generated_at=generated_at,
        quote=quote,
        kline=kline,
        financial=financial,
        statements=statements,
        fund_flow=fund_flow,
        holders=holders,
        main_biz=main_biz,
        equity=equity,
        institution=institution,
        news=news,
        peers=peers,
        macro=macro,
        forecast=forecast,
        score_card=score_view,
        analysis=analysis_view,
        hero=hero,
        kline_json=json.dumps(kline, ensure_ascii=False, default=str),
        fund_flow_json=json.dumps(fund_flow, ensure_ascii=False, default=str),
        score_json=json.dumps(score_view or {}, ensure_ascii=False, default=str),
    )

    out_root = _output_root()
    out_root.mkdir(parents=True, exist_ok=True)
    file_name = f"{code}-{snapshot.get('as_of', 'latest')}.html"
    out_path = out_root / file_name
    out_path.write_text(html, encoding="utf-8")
    return {
        "path": str(out_path),
        "url_path": f"/api/v1/report/output/{file_name}",
        "file_name": file_name,
    }
