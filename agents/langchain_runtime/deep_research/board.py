"""EvidenceBoard: shared blackboard for deep research analysts (#19).

Analysts never talk to each other — they only write structured evidence here
and read read-only snapshots. Conflicts (same slot, different numbers) are
detected on write and resolved later by arbitration (never by the LLM).
"""

from __future__ import annotations

import threading
from typing import Any

from .state import Conflict, ResearchBrief


class EvidenceBoard:
    def __init__(self, brief: ResearchBrief) -> None:
        self.brief = brief
        self._items: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def write(self, dim: str, evidence: list[dict[str, Any]]) -> list[str]:
        """写入一个分析师的证据，返回分配的证据 id（E1, E2...）。"""
        with self._lock:
            ids: list[str] = []
            for item in evidence:
                self._items.append(
                    {
                        **item,
                        "id": f"E{len(self._items) + 1}",
                        "producer": dim,
                    }
                )
                ids.append(f"E{len(self._items)}")
            return ids

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._items]

    def coverage(self, results: list[Any]) -> dict[str, str]:
        """dim -> ok / partial / missing（partial 也可接受，missing 不可）。"""
        coverage: dict[str, str] = {}
        for dim in [*self.brief.required_dims, *self.brief.optional_dims]:
            matched = [r for r in results if getattr(r, "agent", "") == dim]
            if not matched:
                coverage[dim] = "missing"
            else:
                coverage[dim] = matched[0].status or "partial"
        return coverage

    def detect_conflicts(self) -> list[Conflict]:
        """同槽位数值冲突（±10% 内不同值）：留给仲裁裁决，不让 LLM 选数。"""
        by_field: dict[str, list[dict[str, Any]]] = {}
        for item in self._items:
            field = item.get("field") or ""
            if field and item.get("value") is not None:
                by_field.setdefault(field, []).append(item)

        conflicts: list[Conflict] = []
        for field, group in by_field.items():
            if len(group) < 2:
                continue
            numbers: list[tuple[dict[str, Any], float]] = []
            for item in group:
                try:
                    numbers.append((item, abs(float(item["value"]))))
                except (TypeError, ValueError):
                    continue
            if len(numbers) < 2:
                continue
            base = numbers[0][1]
            divergent = [item for item, val in numbers[1:] if base > 0 and abs(val - base) / base > 0.10]
            if divergent:
                conflicts.append(
                    Conflict(
                        field=field,
                        values=[
                            {
                                "producer": item.get("producer", ""),
                                "value": item.get("value"),
                                "reliability": item.get("reliability", "C"),
                                "as_of": item.get("as_of", ""),
                                "source": item.get("source", ""),
                            }
                            for item in group
                        ],
                    )
                )
        return conflicts
