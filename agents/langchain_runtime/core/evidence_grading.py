"""Evidence grading: A/B/C tiers, freshness thresholds, and conflict detection.

Shared by core runtime evidence and general-chat pipeline evidence so both
speak the same contract:
- ``grade``: A（结构化行情/财务一手数据） / B（研报/公告/权威媒体） / C（一般网页/聚合）
- ``fresh``: 是否满足该类别默认时效阈值（行情 T+0、财务最新季、研报 ≤3 个月、网页 ≤7 天）
- ``conflicts``: 同一槽位内同级来源数值不一致时的显式标注（禁止 LLM 自选其一）
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

# 信源 → A/B/C 分级（越高越可信；未识别的信源按 C 处理）
GRADE_BY_SOURCE: dict[str, str] = {
    "structured_market_data": "A",
    "structured_stock_data": "A",
    "mx_data": "A",
    "current_time": "A",
    "mx_search": "B",
    "tavily_search": "C",
    "advisor": "C",
    "sentiment_ai": "C",
    "buffett": "C",
}

GRADE_LABELS: dict[str, str] = {
    "A": "A·一手结构化",
    "B": "B·公告研报",
    "C": "C·网页/推理",
}

# 类别 → 最大时效（秒）；超过即视为过期（fresh=False）
FRESHNESS_LIMITS: dict[str, float] = {
    "quote": 24 * 3600.0,          # 行情 T+0（按自然日兜底）
    "financial": 95 * 24 * 3600.0,  # 财务最新季（一季约 92 天，放宽到 95）
    "sentiment": 30 * 24 * 3600.0,  # 资讯/公告/研报 ≤3 个月
    "web": 7 * 24 * 3600.0,         # 网页 ≤7 天
    "time": 60.0,
}

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def grade_for_source(source: str, reliability: str = "") -> str:
    """信源 → A/B/C；high 可信度但未识别的信源最多 B。"""
    grade = GRADE_BY_SOURCE.get(source or "", "")
    if grade:
        return grade
    if reliability == "high":
        return "B"
    return "C"


def grade_label(grade: str) -> str:
    return GRADE_LABELS.get(grade, grade or "C")


def is_fresh(as_of: str, category: str) -> bool:
    """按类别时效阈值判断采集时点是否仍然新鲜；无法解析时点时按新鲜处理（不打罚）。"""
    limit = FRESHNESS_LIMITS.get(category or "", None)
    if limit is None or not as_of:
        return True
    try:
        text = str(as_of).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    except ValueError:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    return age <= limit


def extract_numbers(text: str) -> list[float]:
    """从证据摘录里抽数字（用于同槽位冲突比对；过滤过小的噪声值）。"""
    if not text:
        return []
    values = []
    for raw in _NUMBER_RE.findall(text):
        try:
            value = float(raw)
        except ValueError:
            continue
        if abs(value) >= 1.0:
            values.append(value)
    return values[:12]


def detect_conflicts(items: list[dict]) -> list[dict]:
    """同槽位内、同信源等级的数值型证据冲突检测。

    items 需含 slot / source / summary（或 raw_excerpt）。同一槽位内两家 A 级来源
    对同一量级数字（±10%）给出不同值 → 记一条 Conflict；跨等级差异视为正常引用，不标。
    """
    conflicts: list[dict] = []
    by_slot: dict[str, list[dict]] = {}
    for item in items or []:
        slot = str(item.get("slot") or "unknown")
        by_slot.setdefault(slot, []).append(item)

    for slot, group in by_slot.items():
        if len(group) < 2:
            continue
        # 只比较同等级来源（A 对 A / B 对 B），跨等级视为引用关系
        for grade in ("A", "B"):
            same_grade = [
                item for item in group if item.get("grade") == grade
            ]
            if len(same_grade) < 2:
                continue
            baseline = extract_numbers(str(same_grade[0].get("summary") or ""))
            if not baseline:
                continue
            for other in same_grade[1:]:
                numbers = extract_numbers(str(other.get("summary") or ""))
                if not numbers:
                    continue
                # 找量级相近但不相等的数字对（±10% 内且非同一值）
                for a in baseline[:4]:
                    for b in numbers[:4]:
                        if a == b:
                            continue
                        base = abs(a) or 1.0
                        if abs(b) <= 0 and abs(a) <= 0:
                            continue
                        denom = max(base, abs(b), 1e-9)
                        if abs(a - b) / denom <= 0.10 and min(abs(a), abs(b)) > 0:
                            conflicts.append(
                                {
                                    "slot": slot,
                                    "grade": grade,
                                    "left": {"source": same_grade[0].get("source"), "value": a},
                                    "right": {"source": other.get("source"), "value": b},
                                    "note": f"同槽位两家 {grade} 级来源数值不一致（{a} vs {b}），以更权威来源为准并在正文标注",
                                }
                            )
                            break
                    else:
                        continue
                    break
    return conflicts[:6]
