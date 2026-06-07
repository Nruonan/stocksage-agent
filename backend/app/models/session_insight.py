"""
会话洞察与投资记忆 ORM 模型。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, func

from app.models.database import Base


def _loads_list(value: str | None) -> list:
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except Exception:
        return []
    return parsed if isinstance(parsed, list) else []


class SessionInsight(Base):
    """用户长期会话洞察。"""

    __tablename__ = "session_insights"
    __table_args__ = (
        Index("ix_session_insights_user_updated", "user_id", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="洞察ID")
    user_id = Column(String(64), nullable=False, unique=True, index=True, comment="用户标识")
    summary = Column(Text, nullable=False, default="", comment="洞察摘要")
    focus_stocks = Column(Text, nullable=False, default="[]", comment="关注标的 JSON 数组")
    themes = Column(Text, nullable=False, default="[]", comment="关注主题 JSON 数组")
    risk_profile_signal = Column(String(32), nullable=False, default="unknown", comment="风险偏好线索")
    follow_up_questions = Column(Text, nullable=False, default="[]", comment="待跟踪问题 JSON 数组")
    source_ids = Column(Text, nullable=False, default="[]", comment="来源记录 ID JSON 数组")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    @staticmethod
    def dumps_list(value: list[Any] | None) -> str:
        return json.dumps(value or [], ensure_ascii=False, default=str)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "summary": self.summary,
            "focus_stocks": _loads_list(self.focus_stocks),
            "themes": _loads_list(self.themes),
            "risk_profile_signal": self.risk_profile_signal,
            "follow_up_questions": _loads_list(self.follow_up_questions),
            "source_ids": _loads_list(self.source_ids),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
