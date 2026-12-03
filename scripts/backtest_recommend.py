"""推荐策略近似回测（#31 sanity check）。

局限（必须随结果一起阅读）：
- 无历史快照，推荐用的是**当前**财务/估值，收益取标的**过去** N 日表现，存在前视偏差；
- 未计手续费、滑点与涨跌停无法成交；
- 采样仅当前一次候选池，样本量小。
因此结果只能用于发现明显异常（如全线跑输），不能作为策略有效性的证据。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
for path in (_PROJECT_ROOT / "backend", _PROJECT_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

HORIZONS = (5, 10, 20)
BENCHMARK = "沪深300"


def main() -> int:
    parser = argparse.ArgumentParser(description="推荐策略近似回测")
    parser.add_argument("--limit", type=int, default=5, help="每次推荐取几只")
    parser.add_argument("--keyword", default="", help="行业/板块关键词")
    parser.add_argument("--save", action="store_true", help="把结果写入质量记录表")
    args = parser.parse_args()

    result = run_backtest(limit=args.limit, keyword=args.keyword)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.save:
        _save(result)
    return 0 if result.get("success") else 1


def run_backtest(*, limit: int = 5, keyword: str = "") -> dict:
    from app.services import market_service, recommend_service

    recommendation = recommend_service.recommend_stocks(keyword=keyword, limit=limit)
    candidates = recommendation.get("candidates") or []
    if not candidates:
        return {"success": False, "error": "推荐未返回候选", "as_of": date.today().isoformat()}

    benchmark_returns = _history_returns(market_service.get_index_history(BENCHMARK, days=30), HORIZONS)
    rows = []
    for item in candidates:
        returns = _history_returns(market_service.get_stock_history(item["code"], days=30), HORIZONS)
        rows.append(
            {
                "code": item["code"],
                "name": item["name"],
                "score": item["score"],
                "returns": returns,
                "excess": {
                    str(day): round(returns[str(day)] - benchmark_returns[str(day)], 2)
                    for day in HORIZONS
                    if returns.get(str(day)) is not None and benchmark_returns.get(str(day)) is not None
                },
            }
        )

    summary = {}
    for day in HORIZONS:
        values = [row["excess"].get(str(day)) for row in rows if row["excess"].get(str(day)) is not None]
        if not values:
            summary[str(day)] = {"samples": 0}
            continue
        wins = len([value for value in values if value > 0])
        summary[str(day)] = {
            "samples": len(values),
            "win_rate": round(wins / len(values) * 100, 1),
            "avg_excess_pct": round(sum(values) / len(values), 2),
        }

    return {
        "success": True,
        "as_of": date.today().isoformat(),
        "benchmark": BENCHMARK,
        "benchmark_returns": benchmark_returns,
        "candidates": rows,
        "summary": summary,
        "observation_period": any(
            summary[str(day)].get("win_rate", 0) < 50 for day in HORIZONS if summary[str(day)].get("samples")
        ),
        "limitations": [
            "无历史快照，存在前视偏差",
            "未计手续费与滑点",
            "样本量小，仅用于发现明显异常",
        ],
    }


def _history_returns(payload: dict, horizons: tuple[int, ...]) -> dict:
    rows = _rows(payload)
    closes = [_num(row.get("收盘")) for row in rows]
    closes = [value for value in closes if value is not None]
    if len(closes) < 2:
        return {str(day): None for day in horizons}
    latest = closes[-1]
    result = {}
    for day in horizons:
        if len(closes) <= day:
            result[str(day)] = None
            continue
        base = closes[-1 - day]
        result[str(day)] = round((latest - base) / base * 100, 2) if base else None
    return result


def _rows(payload: dict) -> list[dict]:
    if not isinstance(payload, dict) or not payload.get("success"):
        return []
    tables = payload.get("tables") or []
    return list(tables[0].get("rows") or []) if tables else []


def _num(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").replace("%", ""))
    except ValueError:
        return None


def _save(result: dict) -> None:
    from app.services import quality_record_service

    quality = {
        "identifier": "recommend_backtest",
        "data_type": "recommend",
        "source": "recommend_backtest",
        "quality_score": 100 if result.get("success") else 0,
        "quality_level": "high" if result.get("success") else "low",
        "status": "usable" if result.get("success") else "unusable",
        "issues": [],
    }
    outcome = quality_record_service.record_quality_check_safe(quality, payload_meta=result)
    print(f"质量记录写入: {outcome}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
