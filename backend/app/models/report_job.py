"""深度报告异步任务 ORM 模型（#37）。"""

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, func

from app.models.database import Base


class ReportJob(Base):
    """一次深度报告生成任务。"""

    __tablename__ = "report_jobs"
    __table_args__ = (Index("ix_report_jobs_user_created", "user_id", "created_at"),)
    __table_args__ = (Index("ix_report_jobs_user_started", "user_id", "started_at"),)
    id = Column(Integer, primary_key=True, autoincrement=True, comment="任务ID")
    user_id = Column(String(64), nullable=False, index=True, comment="用户标识")
    stock_code = Column(String(16), nullable=False, comment="股票代码")
    stock_name = Column(String(64), default="", comment="股票名称")
    style = Column(String(32), default="standard", comment="报告风格: standard=标准")
    status = Column(
        String(32),
        nullable=False,
        default="pending",
        comment="pending/collecting/rendering/succeeded/failed",
    )
    stage = Column(String(64), default="", comment="当前阶段描述")
    progress = Column(Integer, default=0, comment="进度 0~100")
    as_of = Column(String(16), default="", comment="报告数据时点 yyyy-mm-dd")
    html_path = Column(String(256), default="", comment="HTML 产物相对路径")
    error_message = Column(Text, nullable=True, comment="失败原因")
    started_at = Column(DateTime, server_default=func.now(), comment="开始时间")
    finished_at = Column(DateTime, nullable=True, comment="结束时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "style": self.style,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "as_of": self.as_of,
            "html_path": self.html_path,
            "error_message": self.error_message,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }
