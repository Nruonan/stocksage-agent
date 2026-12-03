"""深度报告服务（#36 快照聚合 + #40 增量刷新）。

一次采集把行情/K线/指标/财务/报表/资金/股东/资讯等章节聚合成统一的 ReportSnapshot
结构并落盘 ``data/reports/{code}/{as_of}.json``；渲染与增量刷新共用同一份快照。

增量刷新策略（#40）：
- 行情/K线/指标/资讯/资金/龙虎榜/评级：按 as_of 判断，同日直接复用，跨日重拉；
- 财务摘要/概况/股东/三大报表/主营构成/分红/解禁/基金持仓：按季度（报告期）判断，
  报告期未变化不重拉，只更新 meta 时点。

数据获取全部委托 akshare_service 与 market_service（缓存与限速在下层），
本模块不做任何远端调用参数的拼装，只负责编排、落盘与增量判定。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional

from app.config import settings

logger = logging.getLogger(__name__)

# 一次性全量采集的章节顺序与展示标题
REPORT_BLOCKS: tuple[tuple[str, str], ...] = (
    ("macro", "宏观环境"),
    ("quote", "行情快照"),
    ("kline", "K线数据"),
    ("indicators", "技术指标"),
    ("financial", "财务摘要"),
    ("statements", "三大报表"),
    ("fund_flow", "资金流向"),
    ("holders", "股东研究"),
    ("main_business", "主营构成"),
    ("equity_events", "股权事件"),
    ("institution", "机构研究"),
    ("peers", "同业对比"),
    ("forecast", "业绩预告"),
    ("news", "资讯公告"),
)

# 季度级章节：报告期未变则不重拉（#40）
_QUARTERLY_BLOCKS = frozenset({
    "financial",
    "statements",
    "holders",
    "main_business",
    "equity_events",
    "institution",
})

# 快照根目录：data/reports
_REPORTS_DIR_LOCK = threading.Lock()


def _reports_root() -> Path:
    root = settings.DATA_DIR / "reports"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _snapshot_dir(code: str) -> Path:
    clean = (code or "").strip().upper()
    d = _reports_root() / clean
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot_dir(code: str) -> Path:
    """快照目录（AI 分析产物与快照同目录存放）。"""
    return _snapshot_dir(code)


def _today_text() -> str:
    return date.today().isoformat()


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 各章节采集器（失败返回 None，由 _collect 聚合时显式标注 error）
# ---------------------------------------------------------------------------

def _fetch_quote(code: str) -> dict:
    """行情快照：复用 market_service 的文件缓存主链路。"""
    from app.services import market_service

    result = market_service.get_stock_quote(code)
    if not result.get("success"):
        raise RuntimeError(result.get("error") or "行情查询失败")
    tables = result.get("tables") or []
    rows = tables[0].get("rows") or [] if tables else []
    return {"tables": tables, "rows": rows, "meta": result.get("_mx_meta") or {}}


def _fetch_kline(code: str, days: int = 60) -> dict:
    """K线数据：直接取 akshare 日线（60 根），报告内嵌 ECharts 用。"""
    from app.services import akshare_service, market_service

    end = date.today()
    # 日历日冗余 2 倍保证覆盖
    start = end.fromordinal(end.toordinal() - max(1, days) * 2)
    mc = market_service.parse_market_code(code)
    rows = akshare_service.stock_hist(
        mc.symbol, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), "qfq"
    )
    return {"rows": rows[-max(1, days):], "days": len(rows[-max(1, days):])}


def _fetch_indicators(code: str) -> dict:
    """技术指标 + 语义信号。"""
    from app.services import market_service

    result = market_service.get_stock_indicators(code, days=60)
    if not result.get("success"):
        raise RuntimeError(result.get("error") or "指标计算失败")
    return {
        "klines": result.get("klines") or [],
        "indicators": result.get("indicators") or [],
        "signals": result.get("signals") or [],
        "signal_summary": result.get("signal_summary") or "",
    }


def _fetch_financial(code: str) -> dict:
    """财务摘要（最新报告期）。"""
    from app.services import akshare_service

    payload = akshare_service.stock_financial_latest(code)
    return payload  # {period, metrics}


def _fetch_statements(code: str) -> dict:
    """三大报表（各取最近 4 个报告期）。"""
    from app.services import akshare_service

    out: dict[str, Any] = {}
    for name in ("资产负债表", "利润表", "现金流量表"):
        rows = akshare_service.stock_financial_statement(code, name)
        out[name] = rows[:4]
    return out


def _fetch_fund_flow(code: str) -> dict:
    """资金流向（近 30 日）。"""
    from app.services import akshare_service

    return {"rows": akshare_service.stock_fund_flow(code, days=30)}


def _fetch_holders(code: str) -> dict:
    """十大股东。"""
    from app.services import akshare_service

    return {"rows": akshare_service.stock_holders(code)}


def _fetch_main_business(code: str) -> dict:
    """主营构成（最新报告期 + 近 2 期）。"""
    from app.services import akshare_service

    rows = akshare_service.stock_main_business(code)
    periods = []
    for row in rows:
        p = str(row.get("报告日期") or "")
        if p and p not in periods:
            periods.append(p)
    periods = sorted(periods, reverse=True)[:2]
    return {
        "rows": [row for row in rows if str(row.get("报告日期") or "") in periods],
        "periods": periods,
    }


def _fetch_equity_events(code: str) -> dict:
    """股权事件：分红送转 / 限售解禁 / 董监高持股变动。"""
    from app.services import akshare_service

    out: dict[str, Any] = {}
    for key, fetch in (
        ("dividends", akshare_service.stock_dividend_detail),
        ("restricted", akshare_service.stock_restricted_release),
        ("hold_changes", akshare_service.stock_hold_change),
    ):
        try:
            out[key] = fetch(code)
        except Exception as exc:
            logger.warning("股权事件 %s 采集失败（%s），按空处理", key, exc)
            out[key] = []
    return out


def _fetch_institution(code: str) -> dict:
    """机构研究：机构评级 + 基金持仓 + 融资融券 + 龙虎榜。"""
    from app.services import akshare_service

    out: dict[str, Any] = {}
    try:
        out["ratings"] = akshare_service.stock_institute_recommend(code)[:10]
    except Exception as exc:
        logger.warning("机构评级采集失败（%s），按空处理", exc)
        out["ratings"] = []
    try:
        out["fund_hold"] = akshare_service.stock_fund_hold(code)
    except Exception as exc:
        logger.warning("基金持仓采集失败（%s），按空处理", exc)
        out["fund_hold"] = []
    try:
        margin = akshare_service.stock_margin_detail(code)
        out["margin"] = {"date": margin.get("date", ""), "rows": (margin.get("rows") or [])[:1]}
    except Exception as exc:
        logger.warning("融资融券采集失败（%s），按空处理", exc)
        out["margin"] = {"date": "", "rows": []}
    try:
        out["lhb"] = akshare_service.stock_lhb_detail(code, days=90)
    except Exception as exc:
        logger.warning("龙虎榜采集失败（%s），按空处理", exc)
        out["lhb"] = []
    return out


def _fetch_macro(code: str) -> dict:
    """宏观环境（与个股无关，24h 缓存；各指标独立容错）。"""
    from app.services import akshare_service

    return akshare_service.macro_snapshot()


def _fetch_peers(code: str) -> dict:
    """同业对比：行业成分股估值分布。行业名取自公司概况，缺失时抛错由上层标注。"""
    from app.services import akshare_service

    profile = akshare_service.stock_profile(code)
    industry = str(profile.get("行业") or "").strip()
    if not industry:
        raise RuntimeError("公司概况缺少行业字段，无法确定同业范围")
    return akshare_service.industry_peer_stats(industry, code)


def _fetch_forecast(code: str) -> dict:
    """业绩预告 + 业绩快报（无数据返回空列表，非错误）。"""
    from app.services import akshare_service

    out: dict[str, Any] = {}
    for key, fetch in (
        ("forecast", akshare_service.stock_earnings_forecast),
        ("express", akshare_service.stock_earnings_express),
    ):
        try:
            out[key] = fetch(code)
        except Exception as exc:
            logger.warning("业绩 %s 采集失败（%s），按空处理", key, exc)
            out[key] = []
    return out


def _fetch_news(code: str) -> dict:
    """资讯公告：个股新闻 + 公告 + 研报。"""
    from app.services import akshare_service

    out: dict[str, Any] = {}
    for key, fetch, limit in (
        ("news", akshare_service.stock_news, 15),
        ("notices", lambda c: akshare_service.stock_notices(c, days=180), 15),
        ("research", akshare_service.stock_research, 10),
    ):
        try:
            out[key] = fetch(code)[:limit]
        except Exception as exc:
            logger.warning("资讯 %s 采集失败（%s），按空处理", key, exc)
            out[key] = []
    return out


_FETCHERS: dict[str, Callable[[str], Any]] = {
    "macro": _fetch_macro,
    "quote": _fetch_quote,
    "kline": _fetch_kline,
    "indicators": _fetch_indicators,
    "financial": _fetch_financial,
    "statements": _fetch_statements,
    "fund_flow": _fetch_fund_flow,
    "holders": _fetch_holders,
    "main_business": _fetch_main_business,
    "equity_events": _fetch_equity_events,
    "institution": _fetch_institution,
    "peers": _fetch_peers,
    "forecast": _fetch_forecast,
    "news": _fetch_news,
}


# ---------------------------------------------------------------------------
# 增量判定（#40）
# ---------------------------------------------------------------------------

def _period_of(block: str, data: Any) -> str:
    """季度级章节的报告期标识：用于跨任务增量判定。"""
    if not isinstance(data, dict):
        return ""
    if block == "financial":
        return str(data.get("period") or "")
    if block == "statements":
        # 取资产负债表最新报告日
        rows = data.get("资产负债表") or []
        return str(rows[0].get("报告日") or "") if rows else ""
    if block == "holders":
        rows = data.get("rows") or []
        return str(rows[0].get("报告期") or "") if rows else ""
    if block == "main_business":
        periods = data.get("periods") or []
        return str(periods[0]) if periods else ""
    if block == "equity_events":
        # 股权事件用最新公告日期做标识
        events = data.get("dividends") or []
        return str(events[0].get("公告日期") or "") if events else ""
    if block == "institution":
        ratings = data.get("ratings") or []
        return str(ratings[0].get("评级日期") or "") if ratings else ""
    return ""


def _should_refresh(
    block: str, old_block: Optional[dict], old_as_of: str, today: str
) -> tuple[bool, str]:
    """返回 (是否需要重拉, 原因)。"""
    if not isinstance(old_block, dict) or old_block.get("error") or not old_block.get("data"):
        return True, "无旧数据或旧数据失败"
    if block not in _QUARTERLY_BLOCKS:
        if old_as_of != today:
            return True, f"行情类章节跨日（{old_as_of} → {today}）"
        return False, "当日已采集"
    old_period = str(old_block.get("period") or "")
    if not old_period:
        return True, "旧数据缺报告期"
    return False, f"报告期未变（{old_period}）"


# ---------------------------------------------------------------------------
# 快照读写
# ---------------------------------------------------------------------------

def _snapshot_path(code: str, as_of: str) -> Path:
    return _snapshot_dir(code) / f"{as_of}.json"


def load_snapshot(code: str, as_of: str) -> Optional[dict]:
    """读取指定时点快照；不存在返回 None。"""
    path = _snapshot_path(code, as_of)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("快照读取失败 %s: %s", path, exc)
        return None


def load_latest_snapshot(code: str) -> Optional[dict]:
    """读取最新一份快照（按文件名倒序）。"""
    snapshot_dir = _snapshot_dir(code)
    files = sorted(snapshot_dir.glob("*.json"), reverse=True)
    for path in files:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("快照读取失败 %s: %s", path, exc)
    return None


def _save_snapshot(snapshot: dict) -> Path:
    code = snapshot["code"]
    as_of = snapshot["as_of"]
    path = _snapshot_path(code, as_of)
    with _REPORTS_DIR_LOCK:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(path)
    return path


def _latest_quarter_key() -> str:
    """当前已过季末（yyyymmdd），用于季度级章节的跨任务判定缓存键。"""
    today = date.today()
    for month_day in ("1231", "0930", "0630", "0331"):
        candidate = f"{today.year}{month_day}"
        if candidate <= today.strftime("%Y%m%d"):
            return candidate
    return ""


# ---------------------------------------------------------------------------
# 聚合入口
# ---------------------------------------------------------------------------

def collect_snapshot(
    code: str,
    *,
    name: str = "",
    style: str = "standard",
    reuse: bool = True,
    progress_cb: Optional[Callable[[str, int, str], None]] = None,
) -> dict:
    """采集并聚合 ReportSnapshot。

    reuse=True 时启用 #40 增量刷新：行情类章节当日直接复用、季度级章节按报告期复用；
    reuse=False 强制全量重拉。progress_cb(stage, progress, detail) 用于任务进度上报。
    """
    target = (code or "").strip()
    if not target:
        raise ValueError("股票代码不能为空")
    today = _today_text()

    snapshot: dict[str, Any] = {
        "code": target,
        "name": name or "",
        "style": style,
        "as_of": today,
        "updated_at": _now_text(),
        "quarter_key": _latest_quarter_key(),
        "blocks": {},
    }

    old = load_snapshot(target, today) if reuse else None
    if old is None and reuse:
        # 当日无快照时，尝试继承最近一份快照的季度级章节（报告期未变即复用）
        old = load_latest_snapshot(target)

    old_blocks = (old or {}).get("blocks") or {}
    old_as_of = str((old or {}).get("as_of") or "")

    total = len(REPORT_BLOCKS)
    for idx, (block, label) in enumerate(REPORT_BLOCKS):
        if progress_cb:
            progress_cb(block, int(idx / total * 90), f"采集{label}")
        old_block = old_blocks.get(block) if isinstance(old_blocks, dict) else None
        # 季度级章节：报告期与当前已过季末一致即复用（跨任务也生效）
        if (
            reuse
            and block in _QUARTERLY_BLOCKS
            and isinstance(old_block, dict)
            and not old_block.get("error")
            and old_block.get("data")
            and str(old_block.get("quarter_key") or "") == snapshot["quarter_key"]
        ):
            snapshot["blocks"][block] = {**old_block, "reused": True}
            continue
        # 行情类章节：当日快照内直接复用
        if reuse and block not in _QUARTERLY_BLOCKS:
            if (
                isinstance(old_block, dict)
                and not old_block.get("error")
                and old_block.get("data")
                and old_as_of == today
            ):
                snapshot["blocks"][block] = {**old_block, "reused": True}
                continue
        try:
            data = _FETCHERS[block](target)
            entry: dict[str, Any] = {
                "label": label,
                "data": data,
                "fetched_at": _now_text(),
                "quarter_key": snapshot["quarter_key"] if block in _QUARTERLY_BLOCKS else "",
                "period": _period_of(block, data) if block in _QUARTERLY_BLOCKS else "",
            }
        except Exception as exc:
            logger.warning("报告章节 %s 采集失败: %s", block, exc)
            entry = {
                "label": label,
                "error": str(exc)[:300],
                "data": None,
                "fetched_at": _now_text(),
                "quarter_key": "",
                "period": "",
            }
        snapshot["blocks"][block] = entry

    if progress_cb:
        progress_cb("done", 95, "采集完成")
    path = _save_snapshot(snapshot)
    snapshot["snapshot_path"] = str(path)
    return snapshot


def block_summary(snapshot: dict) -> dict:
    """快照章节摘要（供任务状态接口展示）。"""
    blocks = snapshot.get("blocks") or {}
    ok, failed, reused = [], [], []
    for key, entry in blocks.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("error"):
            failed.append(key)
        elif entry.get("reused"):
            reused.append(key)
        else:
            ok.append(key)
    return {"ok": ok, "failed": failed, "reused": reused}
