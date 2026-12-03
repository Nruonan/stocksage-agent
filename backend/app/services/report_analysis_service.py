"""深度报告 AI 分析层（Step 0-8 + 第 9 章）。

模板研报只陈列数据，本模块负责「把数据写成研报」：把快照 + 评分卡 + 目标价 +
风险门打包成分章节证据包，逐章调用 LLM 生成正文，每章独立失败、独立降级。

边界：
- LLM 只写分析，不改分数/目标价/风险结论——这些由 scoring / valuation /
  synthesizer 代码算出后作为事实喂入；
- 单章失败只记入 failed 列表，不影响其它章；全部失败返回 None，报告降级为数据版；
- 结果按 {code}/{as_of}.analysis.json 落盘，重新渲染不必重跑 LLM。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from app.services.report_prompts import BASE_RULES, SECTION_SPECS

logger = logging.getLogger(__name__)

# 单个数据块喂给 LLM 的字符上限：控制单章 prompt 体积
MAX_BLOCK_CHARS = 1600
# 单章 LLM 调用上限（秒）：超过即判该章失败，不拖垮整个任务
SECTION_TIMEOUT_SECONDS = 240
# 章节正文生成上限 token。推理模型（deepseek-v4.1-flash 等）会先用思考链消耗
# token，上限给小了会出现「content 为空、finish_reason=length」（2200 时 10 章挂 5 章）。
# 上限只约束「最多能生成多少」，不会增加实际计费，故直接给到 10 万，留足思考余量。
SECTION_MAX_TOKENS = 100_000


# ---------------------------------------------------------------------------
# 证据包：把快照块转成 LLM 可读的紧凑文本
# ---------------------------------------------------------------------------

def _clip(text: str, limit: int = MAX_BLOCK_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…（已截断）"


def _rows(block: Optional[dict], limit: int = 10) -> list[dict]:
    data = (block or {}).get("data") or {}
    rows = data.get("rows") if isinstance(data, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)][:limit]


def _num(value: Any) -> Optional[float]:
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _fmt_rows(rows: list[dict], fields: tuple[str, ...], limit: int = 10) -> str:
    """行列表 → 竖线分隔的紧凑表（比 JSON 省一半 token）。"""
    if not rows:
        return "无数据"
    lines = [" | ".join(fields)]
    for row in rows[:limit]:
        lines.append(" | ".join(str(row.get(f, "")) for f in fields))
    return "\n".join(lines)


def _quote_text(block: Optional[dict]) -> str:
    rows = _rows(block, 1)
    if not rows:
        return "无数据"
    row = rows[0]
    fields = ("最新价", "涨跌幅", "换手率", "量比", "市盈率-动态", "市净率", "总市值", "60日涨跌幅")
    parts = [f"{f}={row.get(f)}" for f in fields if row.get(f) not in (None, "", "--")]
    return "，".join(parts) or "无数据"


def _kline_text(block: Optional[dict]) -> str:
    rows = _rows(block, 500)
    if not rows:
        return "无数据"
    closes = [c for c in (_num(r.get("收盘")) for r in rows) if c is not None]
    highs = [h for h in (_num(r.get("最高")) for r in rows) if h is not None]
    lows = [lo for lo in (_num(r.get("最低")) for r in rows) if lo is not None]
    if not closes:
        return "无数据"
    recent = rows[-5:]
    return (
        f"近 {len(rows)} 根日K：区间最高 {max(highs) if highs else '-'}，最低 {min(lows) if lows else '-'}，"
        f"最新收盘 {closes[-1]}；最近 5 日收盘 " + "、".join(str(c) for c in closes[-5:]) + "\n"
        + _fmt_rows(recent, ("日期", "开盘", "收盘", "最高", "最低", "成交量"), 5)
    )


def _financial_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    metrics = data.get("metrics") or {}
    if not metrics:
        return "无数据"
    keys = (
        "净资产收益率(ROE)", "毛利率", "销售净利率", "资产负债率", "营业总收入",
        "归母净利润", "扣非净利润", "经营现金流量净额", "营业总收入增长率",
        "归属母公司净利润增长率", "基本每股收益", "每股净资产",
    )
    lines = [f"报告期 {data.get('period') or '-'}"]
    lines += [f"{k}={metrics.get(k)}" for k in keys if metrics.get(k) not in (None, "", "--")]
    return "\n".join(lines)


def _statements_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    income = data.get("利润表") or []
    cash = data.get("现金流量表") or []
    if not income and not cash:
        return "无数据"
    parts = []
    if income:
        parts.append("利润表：\n" + _fmt_rows(income, ("报告日", "营业总收入", "营业利润", "净利润"), 4))
    if cash:
        parts.append("现金流量表：\n" + _fmt_rows(cash, ("报告日", "经营活动产生的现金流量净额"), 4))
    return "\n".join(parts)


def _fund_flow_text(block: Optional[dict]) -> str:
    entry = block or {}
    if entry.get("error"):
        return f"本节缺失：{entry['error']}"
    rows = _rows(entry, 30)
    if not rows:
        return "无数据"
    pcts = [p for p in (_num(r.get("主力净流入-净占比")) for r in rows) if p is not None]
    if not pcts:
        return "无数据"
    return (
        f"近 {len(pcts)} 日主力净流入净占比：均值 {sum(pcts) / len(pcts):.2f}%，"
        f"净流入 {sum(1 for p in pcts if p > 0)} 天；最近 5 日 "
        + "、".join(f"{p:.2f}%" for p in pcts[-5:])
    )


def _holders_text(block: Optional[dict]) -> str:
    return _fmt_rows(_rows(block, 10), ("股东名称", "股份类型", "持股数量", "持股比例"), 10)


def _main_business_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    rows = data.get("rows") or []
    if not rows:
        return "无数据"
    return _fmt_rows(rows, ("报告日期", "主营构成", "主营收入", "收入比例", "毛利率"), 12)


def _equity_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    parts = []
    if data.get("dividends"):
        parts.append("分红：\n" + _fmt_rows(data["dividends"], ("公告日期", "分红方案说明"), 4))
    if data.get("restricted"):
        parts.append("限售解禁：\n" + _fmt_rows(data["restricted"], ("解禁时间", "解禁数量", "解禁股份类型"), 4))
    if data.get("hold_changes"):
        parts.append("董监高持股变动：\n" + _fmt_rows(data["hold_changes"], ("变动日期", "变动人", "变动股数"), 4))
    return "\n".join(parts) or "无数据"


def _institution_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    parts = []
    if data.get("ratings"):
        parts.append("机构评级：\n" + _fmt_rows(data["ratings"], ("评级日期", "评级机构", "最新评级", "目标价"), 8))
    if data.get("fund_hold"):
        parts.append("基金持仓：\n" + _fmt_rows(data["fund_hold"], ("持有基金家数", "持股总数", "持股变化", "持股变动比例"), 3))
    margin = data.get("margin") or {}
    if margin.get("rows"):
        parts.append("融资融券：\n" + _fmt_rows(margin["rows"], ("信用交易日期", "融资余额", "融资买入额", "融券余量"), 3))
    if data.get("lhb"):
        parts.append("龙虎榜：\n" + _fmt_rows(data["lhb"], ("上榜日", "解读", "龙虎榜净买额", "上榜原因"), 5))
    else:
        parts.append("龙虎榜：近期未上榜")
    return "\n".join(parts)


def _peers_text(block: Optional[dict]) -> str:
    entry = block or {}
    if entry.get("error"):
        return f"本节缺失：{entry['error']}"
    data = entry.get("data") or {}
    stats = data.get("stats") or {}
    if not stats:
        return "无数据"
    head = (
        f"行业 {data.get('industry') or '-'}，样本 {stats.get('count')} 家："
        f"PE 中位 {stats.get('pe_median')}（P25 {stats.get('pe_p25')} / P75 {stats.get('pe_p75')}），"
        f"PB 中位 {stats.get('pb_median')}，本股 PE 分位 {stats.get('self_pe_percentile')}%"
    )
    return head + "\n" + _fmt_rows(data.get("peers") or [], ("代码", "名称", "市盈率-动态", "市净率", "总市值", "涨跌幅"), 8)


def _forecast_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    parts = []
    if data.get("forecast"):
        parts.append("业绩预告：\n" + _fmt_rows(data["forecast"], ("报告期", "预测指标", "业绩变动", "业绩变动幅度"), 4))
    if data.get("express"):
        parts.append("业绩快报：\n" + _fmt_rows(data["express"], ("报告期", "营业收入", "净利润", "每股收益"), 4))
    return "\n".join(parts) or "无数据"


def _news_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    parts = []
    for key, label, field, limit in (
        ("news", "个股新闻", "新闻标题", 8),
        ("notices", "公告", "公告标题", 8),
        ("research", "研报", "报告名称", 5),
    ):
        rows = data.get(key) or []
        if not rows:
            continue
        titles = [str(r.get(field) or r.get("标题") or "").strip() for r in rows[:limit]]
        parts.append(f"{label}：" + "；".join(t for t in titles if t))
    return "\n".join(parts) or "无数据"


def _macro_text(block: Optional[dict]) -> str:
    data = (block or {}).get("data") or {}
    indicators = data.get("indicators") or {}
    if not indicators:
        return "无数据"
    lines = []
    for item in indicators.values():
        series = item.get("series") or []
        points = "、".join(f"{p.get('period')}={p.get('value')}" for p in series[-3:])
        lines.append(f"{item.get('label')}：{points}")
    if data.get("missing"):
        lines.append("缺失指标：" + "、".join(data["missing"]))
    return "\n".join(lines)


def _signals_text(snapshot: dict) -> str:
    data = ((snapshot.get("blocks") or {}).get("indicators") or {}).get("data") or {}
    signals = data.get("signals") or []
    if not signals:
        return "无数据"
    return "；".join(f"{s.get('date')} {s.get('name')}（{s.get('type')}）{s.get('detail', '')}" for s in signals[:8])


def _targets_text(targets: dict) -> str:
    if not targets.get("available"):
        return "目标价不可计算（缺少K线或现价）"
    lines = [f"现价 {targets.get('current_price')}，止损位 {targets.get('stop_loss')}（{targets.get('stop_basis', '')}）"]
    for item in targets.get("targets") or []:
        lines.append(
            f"{item.get('tier')}目标 {item.get('price')}（上行 {item.get('upside_pct')}%，盈亏比 {item.get('reward_risk')}）"
        )
    return "\n".join(lines)


def build_evidence(
    snapshot: dict,
    *,
    score_card: dict,
    targets: dict,
    risk: dict,
    score_card_text: str,
    risk_text: str,
) -> dict[str, str]:
    """把快照与代码算出的结论整理成按块索引的文本，供各章节按需取用。"""
    blocks = snapshot.get("blocks") or {}

    def block(key: str) -> Optional[dict]:
        return blocks.get(key) if isinstance(blocks.get(key), dict) else None

    return {
        "quote": _quote_text(block("quote")),
        "kline": _kline_text(block("kline")),
        "financial": _financial_text(block("financial")),
        "statements": _statements_text(block("statements")),
        "fund_flow": _fund_flow_text(block("fund_flow")),
        "holders": _holders_text(block("holders")),
        "main_business": _main_business_text(block("main_business")),
        "equity": _equity_text(block("equity_events")),
        "institution": _institution_text(block("institution")),
        "peers": _peers_text(block("peers")),
        "forecast": _forecast_text(block("forecast")),
        "news": _news_text(block("news")),
        "macro": _macro_text(block("macro")),
        "signals": _signals_text(snapshot),
        "score_card": score_card_text,
        "targets": _targets_text(targets),
        "risk": risk_text,
    }


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------

_BLOCK_LABELS = {
    "quote": "行情快照",
    "kline": "K线",
    "financial": "财务摘要",
    "statements": "三大报表",
    "fund_flow": "资金流向",
    "holders": "十大股东",
    "main_business": "主营构成",
    "equity": "股权事件",
    "institution": "机构研究",
    "peers": "同业对比",
    "forecast": "业绩预告",
    "news": "资讯公告",
    "macro": "宏观环境",
    "signals": "技术信号",
    "score_card": "评分卡（代码计算，不可修改）",
    "targets": "目标价与止损（代码计算，不可修改）",
    "risk": "风险门（代码计算，不可修改）",
}


def _build_prompt(section: dict, evidence: dict[str, str], brief: dict, *, can_buy: bool) -> str:
    chunks = []
    for key in section["blocks"]:
        label = _BLOCK_LABELS.get(key, key)
        chunks.append(f"## {label}\n{_clip(evidence.get(key) or '无数据')}")
    gate_rule = ""
    if not can_buy:
        gate_rule = (
            "\n6. 风险门未放行：禁止出现「建议买入」「可以买入」「强烈推荐」等表述，"
            "只能给观察类建议与触发条件。"
        )
    header = BASE_RULES.format(name=brief.get("name") or brief.get("code"), code=brief.get("code"), words=section["words"])
    return (
        f"{header}{gate_rule}\n\n"
        f"【章节任务】{section['title']}\n{section['task']}\n\n"
        f"【数据】\n" + "\n\n".join(chunks)
    )


def _invoke_llm(prompt: str) -> str:
    """流式累积正文：非流式 invoke 在推理模型上容易拿到空 content（思考链吃光 token）。"""
    from agents.langchain_runtime.llm_factory import create_chat_model

    llm = create_chat_model(max_tokens=SECTION_MAX_TOKENS, temperature=0.4, streaming=True)
    parts: list[str] = []
    for chunk in llm.stream(prompt):
        text = getattr(chunk, "content", "") or ""
        if isinstance(text, list):  # 部分兼容层返回 content block 列表
            text = "".join(str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in text)
        if text:
            parts.append(str(text))
    return "".join(parts).strip()


def analyze_report(
    snapshot: dict,
    *,
    score_card: dict,
    targets: dict,
    risk: dict,
    score_card_text: str,
    risk_text: str,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Optional[dict]:
    """逐章生成 AI 分析正文。

    progress_cb(done, total, title) 用于任务进度上报。
    返回 {"sections": [...], "failed": [...], "generated_at": ...}；全部章节失败返回 None。
    """
    code = str(snapshot.get("code") or "")
    brief = {"code": code, "name": snapshot.get("name") or ""}
    evidence = build_evidence(
        snapshot,
        score_card=score_card,
        targets=targets,
        risk=risk,
        score_card_text=score_card_text,
        risk_text=risk_text,
    )
    can_buy = bool(risk.get("can_buy"))

    sections: list[dict] = []
    failed: list[dict] = []
    total = len(SECTION_SPECS)
    for index, section in enumerate(SECTION_SPECS, start=1):
        if progress_cb:
            progress_cb(index - 1, total, section["title"])
        started = time.monotonic()
        try:
            prompt = _build_prompt(section, evidence, brief, can_buy=can_buy)
            markdown = _invoke_llm(prompt)
            if not markdown:
                # 额度已给到 10 万，空正文多为上游瞬时异常：同额度重试一次即可
                logger.info("章节「%s」首次返回空正文，重试一次", section["title"])
                markdown = _invoke_llm(prompt)
            if not markdown:
                raise RuntimeError("模型返回空正文")
            sections.append(
                {
                    "id": section["id"],
                    "title": section["title"],
                    "markdown": markdown,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            )
        except Exception as exc:
            logger.warning("报告章节 %s 生成失败: %s", section["title"], exc)
            failed.append({"id": section["id"], "title": section["title"], "error": str(exc)[:200]})
        if progress_cb:
            progress_cb(index, total, section["title"])

    if not sections:
        return None
    return {
        "sections": sections,
        "failed": failed,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "model_sections": total,
    }


# ---------------------------------------------------------------------------
# 落盘 / 读取（重新渲染不必重跑 LLM）
# ---------------------------------------------------------------------------

def analysis_path(code: str, as_of: str) -> Path:
    from app.services.report_service import snapshot_dir

    return snapshot_dir(code) / f"{as_of}.analysis.json"


def save_analysis(code: str, as_of: str, payload: dict) -> Path:
    path = analysis_path(code, as_of)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_analysis(code: str, as_of: str) -> Optional[dict]:
    path = analysis_path(code, as_of)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("AI 分析读取失败 %s: %s", path, exc)
        return None
