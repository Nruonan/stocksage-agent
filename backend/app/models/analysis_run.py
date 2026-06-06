"""
分析任务、流式事件与产物 ORM 模型。

对应 database-records-design.md Phase 3。
"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, func

from app.models.database import Base


class AnalysisRun(Base):
    """一次 AI 分析任务。"""

    __tablename__ = "analysis_runs"
    __table_args__ = (
        Index("ix_analysis_runs_user_type_created", "user_id", "analysis_type", "created_at"),
        Index("ix_analysis_runs_stock_created", "stock_code", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="分析任务ID")
    user_id = Column(String(64), nullable=False, index=True, comment="用户标识")
    session_id = Column(
        Integer,
        ForeignKey("conversation_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="关联会话ID",
    )
    analysis_type = Column(String(32), nullable=False, index=True, comment="sentiment/data_analysis/buffett/chat/research")
    stock_code = Column(String(16), nullable=True, comment="股票代码")
    stock_name = Column(String(64), nullable=True, comment="股票名称")
    title = Column(String(256), nullable=False, comment="分析标题")
    status = Column(String(32), nullable=False, default="running", comment="running/succeeded/failed/cancelled")
    request_payload = Column(Text, nullable=True, comment="请求参数快照")
    error_message = Column(Text, nullable=True, comment="失败原因")
    started_at = Column(DateTime, server_default=func.now(), comment="开始时间")
    finished_at = Column(DateTime, nullable=True, comment="结束时间")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "analysis_type": self.analysis_type,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "title": self.title,
            "status": self.status,
            "request_payload": self.request_payload,
            "error_message": self.error_message,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AnalysisEvent(Base):
    """分析流式输出事件。"""

    __tablename__ = "analysis_events"
    __table_args__ = (Index("ix_analysis_events_run_event_index", "run_id", "event_index"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="事件ID")
    run_id = Column(
        Integer,
        ForeignKey("analysis_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属分析任务ID",
    )
    event_index = Column(Integer, nullable=False, comment="事件顺序")
    event_type = Column(String(32), nullable=False, comment="thinking/status/delta/summary/error/done")
    content = Column(Text, nullable=True, comment="事件内容")
    raw_event = Column(Text, nullable=True, comment="原始事件JSON")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "event_index": self.event_index,
            "event_type": self.event_type,
            "content": self.content,
            "raw_event": self.raw_event,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AnalysisArtifact(Base):
    """分析最终产物。"""

    __tablename__ = "analysis_artifacts"
    __table_args__ = (
        Index("ix_analysis_artifacts_run_type", "run_id", "artifact_type"),
        Index("ix_analysis_artifacts_created", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="产物ID")
    run_id = Column(
        Integer,
        ForeignKey("analysis_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属分析任务ID",
    )
    artifact_type = Column(String(32), nullable=False, comment="markdown/summary/json/download")
    title = Column(String(256), nullable=False, comment="产物标题")
    content = Column(Text, nullable=False, comment="产物正文")
    content_hash = Column(String(64), nullable=True, comment="内容hash")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "artifact_type": self.artifact_type,
            "title": self.title,
            "content": self.content,
            "content_hash": self.content_hash,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
