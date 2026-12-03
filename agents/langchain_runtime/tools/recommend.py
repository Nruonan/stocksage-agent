"""Recommendation tool — thin wrapper over the backend recommend service.

快通道需要结构化候选（用于 `chat.recommendation` 事件），这里只做参数提取与调用，
筛选、打分、排序全部在后端 service 内完成。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_DIR = _PROJECT_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

_INDUSTRY_RE = re.compile(r"([\u4e00-\u9fa5]{2,8})(?:板块|行业|赛道)")
_PE_RE = re.compile(r"(?:市盈率|pe)[^0-9]{0,4}(\d+(?:\.\d+)?)", re.I)
_ROE_RE = re.compile(r"roe[^0-9]{0,4}(\d+(?:\.\d+)?)", re.I)


def recommend_query(message: str, *, limit: int = 5) -> dict:
    """从用户问题提取行业与条件，调用后端推荐引擎。"""
    from app.services import recommend_service

    text = message or ""
    industry = _INDUSTRY_RE.search(text)
    pe_match = _PE_RE.search(text)
    roe_match = _ROE_RE.search(text)
    return recommend_service.recommend_stocks(
        keyword=industry.group(0) if industry else "",
        pe_max=float(pe_match.group(1)) if pe_match else None,
        roe_min=float(roe_match.group(1)) if roe_match else None,
        limit=limit,
    )


def buy_advice_query(code: str, *, style: str = "稳健", horizon: str = "mid") -> dict:
    from app.services import recommend_service

    return recommend_service.build_buy_advice(code, style=style, horizon=horizon)
