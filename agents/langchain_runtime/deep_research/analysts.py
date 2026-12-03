"""Deep research analysts: deterministic data collection per dimension (#19/#20).

每个分析师不做自由推理，只做三件事：采集结构化数据 → 产出证据条目 →
给出一句话结论与置信度。评分/目标价/风险门由 scoring / valuation / synthesizer
模块代码算出，LLM 只在最后的 Synthesizer 里解释这些数字。

分析师之间零通信：互不 import、不共享中间变量，只通过 EvidenceBoard 交换结构化证据。
`capital`/`sentiment` 等维度数据源不可用时标 partial/failed，不影响其他维度。
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from agents.langchain_runtime.deep_research.state import AnalystResult
from agents.langchain_runtime.tools.structured_stock_data import _get_market_service


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _extract_code(text: str) -> str:
    match = re.search(r"(?<!\d)([0-9]{6})(?!\d)", text or "")
    return match.group(1) if match else ""


def _run_analyst(fn: Callable[[str, Any], dict], dim: str, code: str, ms: Any) -> AnalystResult:
    """统一封装：计时、异常→failed、返回结构化 AnalystResult。"""
    started = time.monotonic()
    try:
        payload = fn(code, ms)
        status = payload.pop("_status", "ok")
        result = AnalystResult(
            agent=dim,
            status=status,
            verdict=payload.pop("verdict", ""),
            confidence=payload.pop("confidence", 0.6),
            payload=payload,
            evidence=payload.pop("_evidence", []),  # type: ignore[call-arg]
        )
    except Exception as exc:  # 快速暴露但不拖垮整体
        result = AnalystResult(
            agent=dim,
            status="failed",
            verdict=f"{dim} 维度数据获取失败: {exc}",
            confidence=0.0,
            payload={},
            gaps=[f"{dim}: {exc}"],
        )
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result


# ---- fundamental：行情 + 财务摘要 + 概况 → 评分卡输入 ----
# ---- fundamental：行情 + 财务摘要 + 概况 → 评分卡输入 ----
def _financial_metrics(financial: dict) -> dict:
    """从财务 payload 提取指标 dict，兼容两种结构：

    - ``{"metrics": {...}}``（测试契约/akshare 层原始结构）
    - ``{"tables": [{"rows": [{"报告期": ..., 指标名: 值, ...}]}]}``
      （market_service._ak_payload 组装的实际输出，深通道真实走的是这份）
    """
    if not isinstance(financial, dict):
        return {}
    metrics = financial.get("metrics")
    if isinstance(metrics, dict) and metrics:
        return metrics
    tables = financial.get("tables") or []
    if tables:
        rows = tables[0].get("rows") or []
        if rows:
            return dict(rows[0])
    return {}


# 财务摘要指标名双口径：akshare 新缓存用全角括号「净资产收益率(ROE)」，
# mx 旧缓存/前端表格用「净资产收益率ROE(加权)」；统一归一到评分卡读取的标准键。
_FINANCIAL_KEY_ALIASES = {
    "净资产收益率ROE(加权)": "净资产收益率(ROE)",
    "净资产收益率ROE(摊薄)": "净资产收益率(ROE)",
    "净资产收益率(加权)": "净资产收益率(ROE)",
}


def _normalize_financial_metrics(metrics: dict) -> dict:
    if not metrics:
        return {}
    normalized = {}
    for key, value in metrics.items():
        normalized[_FINANCIAL_KEY_ALIASES.get(key, key)] = value
    return normalized


def _collect_fundamental(code: str, ms: Any) -> dict:
    quote = ms.get_stock_quote(code)
    financial = ms.get_stock_financial(code)
    profile = ms.get_stock_profile(code)
    ok = quote.get("success") or financial.get("success") or profile.get("success")
    metrics = _normalize_financial_metrics(_financial_metrics(financial))
    evidence: list[dict] = []
    if quote.get("success"):
        tables = quote.get("tables") or []
        row = (tables[0].get("rows") or [{}])[0] if tables else {}
        evidence.append({"field": "最新价", "value": _num(row.get("最新价")), "source": "akshare:spot", "reliability": "A", "category": "quote", "summary": f"最新价 {row.get('最新价')}"})
        evidence.append({"field": "pe_ttm", "value": _num(row.get("市盈率-动态")), "source": "akshare:spot", "reliability": "A", "category": "quote", "summary": f"动态PE {row.get('市盈率-动态')}"})
    if financial.get("success"):
        roe = _num(metrics.get("净资产收益率(ROE)"))
        evidence.append({"field": "roe", "value": roe, "source": "akshare:financial", "reliability": "A", "category": "financial", "summary": f"ROE {roe}"})
    if not ok:
        return {"_status": "failed", "verdict": "行情与财务数据均不可用", "confidence": 0.0, "_evidence": evidence}
    missing = [name for name, res in (("行情", quote), ("财务", financial), ("概况", profile)) if not res.get("success")]
    return {
        "_status": "partial" if missing else "ok",
        "verdict": "基本面数据已采集" + (f"（缺 {', '.join(missing)}）" if missing else ""),
        "confidence": 0.8 if not missing else 0.6,
        "_evidence": evidence,
        "quote": quote,
        "financial": financial,
        "metrics": metrics,
        "profile": profile,
        "gaps": [f"缺少{name}数据" for name in missing],
    }


# ---- technical：指标 + 语义信号 ----
def _collect_technical(code: str, ms: Any) -> dict:
    indicators = ms.get_stock_indicators(code, days=60)
    if not indicators.get("success"):
        return {"_status": "failed", "verdict": "技术指标不可用", "confidence": 0.0, "_evidence": []}
    signals = indicators.get("signals") or []
    latest = (indicators.get("indicators") or [{}])[-1]
    bullish = sum(1 for s in signals if s.get("type") == "bullish")
    bearish = sum(1 for s in signals if s.get("type") == "bearish")
    evidence = [
        {"field": "技术信号", "value": f"看多{bullish}/看空{bearish}", "source": "local_calc:indicators", "reliability": "A", "category": "technical", "summary": indicators.get("signal_summary", "")},
        {"field": "close", "value": _num(latest.get("收盘")), "source": "local_calc:indicators", "reliability": "A", "category": "technical", "summary": f"最新收盘 {latest.get('收盘')}"},
    ]
    if bearish > bullish:
        verdict = f"技术面偏空（看空 {bearish} vs 看多 {bullish}）"
        confidence = 0.7
    elif bullish > bearish:
        verdict = f"技术面偏多（看多 {bullish} vs 看空 {bearish}）"
        confidence = 0.7
    else:
        verdict = "技术面中性"
        confidence = 0.5
    return {
        "_status": "ok",
        "verdict": verdict,
        "confidence": confidence,
        "_evidence": evidence,
        "indicators": indicators,
        "signals": signals,
        "signal_summary": indicators.get("signal_summary", ""),
    }


# ---- capital：行情快照里的资金代理（换手/成交额/量比）----
def _collect_capital(code: str, ms: Any) -> dict:
    quote = ms.get_stock_quote(code)
    if not quote.get("success"):
        return {"_status": "failed", "verdict": "行情不可用，资金面无法评估", "confidence": 0.0, "_evidence": []}
    tables = quote.get("tables") or []
    row = (tables[0].get("rows") or [{}])[0] if tables else {}
    turnover = _num(row.get("换手率"))
    amount = _num(row.get("成交额"))
    volume_ratio = _num(row.get("量比"))
    evidence = [
        {"field": "换手率", "value": turnover, "source": "akshare:spot", "reliability": "A", "category": "capital", "summary": f"换手率 {turnover}%"},
        {"field": "成交额", "value": amount, "source": "akshare:spot", "reliability": "A", "category": "capital", "summary": f"成交额 {amount}"},
    ]
    if turnover is None:
        return {"_status": "partial", "verdict": "缺少换手率，资金面结论受限", "confidence": 0.3, "_evidence": evidence}
    if turnover >= 5:
        verdict, conf = "交投活跃（换手率 ≥5%），注意短线波动", 0.6
    elif turnover >= 1:
        verdict, conf = "交投正常", 0.6
    else:
        verdict, conf = "交投清淡（换手率 <1%），资金关注度低", 0.6
    return {
        "_status": "ok",
        "verdict": verdict,
        "confidence": conf,
        "_evidence": evidence,
        "quote": quote,
        "turnover": turnover,
        "amount": amount,
        "volume_ratio": volume_ratio,
    }


# ---- sentiment：新闻/公告/研报（akshare 主源，妙想兜底在 service 内部）----
def _collect_sentiment(code: str, ms: Any) -> dict:
    from agents.langchain_runtime.tools.mx_search import mx_search_query

    result_text = mx_search_query(f"target_type=single_stock;target={code};question=最近有什么重要新闻、公告与研报")
    if not result_text or "未获取" in result_text[:80] or "错误" in result_text[:80]:
        return {"_status": "failed", "verdict": "舆情数据不可用", "confidence": 0.0, "_evidence": []}
    evidence = [
        {"field": "舆情", "value": None, "source": "mx_search", "reliability": "B", "category": "news", "summary": result_text[:600]}
    ]
    positive = sum(result_text.count(t) for t in ("利好", "增长", "上涨", "超预期", "中标", "回购"))
    negative = sum(result_text.count(t) for t in ("利空", "下滑", "下跌", "亏损", "处罚", "减持", "质押"))
    if positive > negative + 1:
        verdict, conf = f"舆情偏正面（正/负词 {positive}/{negative}）", 0.5
    elif negative > positive + 1:
        verdict, conf = f"舆情偏负面（正/负词 {positive}/{negative}）", 0.5
    else:
        verdict, conf = "舆情中性", 0.4
    return {"_status": "ok", "verdict": verdict, "confidence": conf, "_evidence": evidence, "raw": result_text[:3000]}


# ---- industry：板块行情（产业热度代理）----
def _collect_industry(code: str, ms: Any) -> dict:
    quote = ms.get_stock_quote(code)
    if not quote.get("success"):
        return {"_status": "failed", "verdict": "行情不可用，产业热度无法评估", "confidence": 0.0, "_evidence": []}
    tables = quote.get("tables") or []
    row = (tables[0].get("rows") or [{}])[0] if tables else {}
    change = _num(row.get("涨跌幅"))
    evidence = [{"field": "当日涨跌幅", "value": change, "source": "akshare:spot", "reliability": "A", "category": "sector", "summary": f"当日涨跌幅 {change}%"}]
    if change is None:
        return {"_status": "partial", "verdict": "缺少涨跌幅，产业热度给中性判断", "confidence": 0.3, "_evidence": evidence}
    verdict = "标的当日强于大盘情绪" if change > 1 else ("标的当日弱于大盘情绪" if change < -1 else "与大盘情绪同步")
    return {"_status": "ok", "verdict": verdict, "confidence": 0.5, "_evidence": evidence, "sector_change": change}


_COLLECTORS: dict[str, Callable[[str, Any], dict]] = {
    "fundamental": _collect_fundamental,
    "technical": _collect_technical,
    "capital": _collect_capital,
    "sentiment": _collect_sentiment,
    "industry": _collect_industry,
}

ANALYST_LABELS = {"fundamental": "基本面", "technical": "技术面", "capital": "资金面", "sentiment": "舆情情绪", "industry": "产业链"}


def run_batch1_analysts(code: str, dims: list[str], max_workers: int = 3) -> list[AnalystResult]:
    """Batch 1 并行采集（受限并发 3，与限速队列共用，不另开池抢跑）。"""
    ms = _get_market_service()
    dims = [d for d in dims if d in _COLLECTORS]
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(dims) or 1))) as pool:
        return list(pool.map(lambda d: _run_analyst(_COLLECTORS[d], d, code, ms), dims))
