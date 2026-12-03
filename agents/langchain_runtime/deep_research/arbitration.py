"""Rule-based arbitration for deep research (#21).

数值冲突按 R1 reliability → R2 as_of → R3 结构化来源优先 → R4 保留首个裁决，
禁止 LLM 在两个数字之间"选一个"。结论冲突（判断类）不消解，显式呈现并降低置信度。
"""

from __future__ import annotations

from typing import Any

from .state import Conflict


_SOURCE_STRUCTURED = ("akshare", "local_calc")

_RULE_ORDER = ("R1_reliability", "R2_as_of", "R3_structured_source", "R4_first_kept")


def _reliability_rank(value: Any) -> int:
    grade = str(value or "").upper()
    return {"A": 3, "B": 2}.get(grade, 1)


def _is_structured(source: Any) -> bool:
    text = str(source or "")
    return any(text.startswith(prefix) for prefix in _SOURCE_STRUCTURED)


def resolve_conflict(conflict: Conflict) -> Conflict:
    """对单条数值冲突按四级规则裁决。"""
    values = list(conflict.values)
    if len(values) < 2:
        conflict.rule = "R4_first_kept"
        conflict.resolution = str(values[0].get("value")) if values else ""
        return conflict

    # R1: reliability 高者胜
    best = max(values, key=lambda v: _reliability_rank(v.get("reliability")))
    if _reliability_rank(best.get("reliability")) > _reliability_rank(values[0].get("reliability")) or any(
        _reliability_rank(v.get("reliability")) < _reliability_rank(best.get("reliability")) for v in values
    ):
        conflict.rule = "R1_reliability"
        conflict.resolution = best.get("value")
        return conflict

    # R2: 同级取 as_of 更新者
    dated = [v for v in values if v.get("as_of")]
    if dated:
        best = max(dated, key=lambda v: str(v.get("as_of")))
        conflict.rule = "R2_as_of"
        conflict.resolution = best.get("value")
        return conflict

    # R3: 结构化来源（akshare/local_calc）优先于文本
    structured = [v for v in values if _is_structured(v.get("source"))]
    if structured and len(structured) < len(values):
        conflict.rule = "R3_structured_source"
        conflict.resolution = structured[0].get("value")
        return conflict

    # R4: 全部相同 → 保留首个
    conflict.rule = "R4_first_kept"
    conflict.resolution = values[0].get("value")
    return conflict


def resolve_conflicts(conflicts: list[Conflict]) -> list[Conflict]:
    return [resolve_conflict(c) for c in conflicts]


def merge_conclusion_conflicts(results: list[Any]) -> dict:
    """结论类冲突（判断分歧）：不消解，输出"公开分歧"并降置信度。

    基本面看多 / 技术面看空 → 显式呈现；总置信度按分歧维数各降 0.1。
    """
    verdicts = [
        {"dim": r.agent, "verdict": r.verdict, "confidence": r.confidence}
        for r in results
        if getattr(r, "verdict", "")
    ]
    bullish_dims = [v for v in verdicts if any(t in v["verdict"] for t in ("偏多", "偏正面", "活跃", "强于大盘"))]
    bearish_dims = [v for v in verdicts if any(t in v["verdict"] for t in ("偏空", "偏负面", "清淡", "弱于大盘"))]
    divergence = bool(bullish_dims and bearish_dims)
    base_confidence = (
        sum(v["confidence"] for v in verdicts) / len(verdicts) if verdicts else 0.0
    )
    if divergence:
        base_confidence = max(0.0, base_confidence - 0.1)
    return {
        "divergence": divergence,
        "bullish_dims": [v["dim"] for v in bullish_dims],
        "bearish_dims": [v["dim"] for v in bearish_dims],
        "verdicts": verdicts,
        "confidence": round(base_confidence, 2),
    }
