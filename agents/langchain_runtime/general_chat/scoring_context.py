"""Build a deterministic scoring block for the advisor prompt (#15r).

结构化数据在快通道里是 markdown 文本（`### 段 / #### 表 / | 字段 |`），
这里把它还原成 dict 后交给 scoring/valuation 算分，避免 advisor 只靠 prompt 猜。
"""

from __future__ import annotations

from agents.langchain_runtime.deep_research.scoring import (
    MIN_TIER_COVERAGE,
    compute_score_card,
    format_score_card,
)
from agents.langchain_runtime.deep_research.valuation import compute_price_targets, format_price_targets

_STRUCTURED_TOOLS = ("structured_market_data", "structured_stock_data")


def build_scoring_context(results) -> str:
    """返回确定性结论块；无结构化证据时返回空串，调用方按原逻辑继续。"""
    text = _structured_text(results)
    if not text:
        return ""
    quote = _first_row(text, "行情数据")
    metrics = _first_row(text, "财务指标")
    if not quote and not metrics:
        return ""

    financial = {"metrics": metrics} if metrics else None
    try:
        card = compute_score_card(financial=financial, quote=quote)
    except Exception as exc:
        return f"## 确定性结论块（由后端算分生成，不得与其结论冲突）\n\n评分卡不可用: {exc}"

    # 覆盖率不足时只有单一维度在起作用，没有资格约束 LLM 结论，降级为参考信息
    coverage = card.get("coverage_pct") or 0
    if coverage < MIN_TIER_COVERAGE:
        header = f"## 参考评分（数据覆盖仅 {coverage}%，仅供参照，不得据此推翻其它证据结论）"
    else:
        header = "## 确定性结论块（由后端算分生成，不得与其结论冲突）"

    parts = [header, format_score_card(card)]
    try:
        parts.append(format_price_targets(compute_price_targets(quote=quote, klines=[], financial=financial)))
    except Exception as exc:
        parts.append(f"目标价不可用: {exc}")
    return "\n\n".join(parts)


def _structured_text(results) -> str:
    for item in results or []:
        if getattr(item, "tool", "") in _STRUCTURED_TOOLS and getattr(item, "status", "") == "ok":
            return getattr(item, "output", "") or ""
    return ""


def _first_row(text: str, section: str) -> dict:
    rows = _section_rows(text, section)
    return rows[0] if rows else {}


def _section_rows(text: str, section: str) -> list[dict]:
    """解析指定 `### 段` 下的 markdown 表格，首行表头 + 后续数据行。"""
    rows: list[dict] = []
    header: list[str] | None = None
    inside = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("### "):
            inside = line[4:].strip() == section
            header = None
            continue
        if not inside:
            continue
        if line.startswith("#### ") or line.startswith("## "):
            header = None
            continue
        if not line.startswith("|") or "---" in line:
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if header is None:
            header = cells
            continue
        rows.append(dict(zip(header, cells)))
    return rows
