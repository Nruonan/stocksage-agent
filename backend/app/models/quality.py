"""数据质量检查记录 ORM 模型。"""

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, func

from app.models.database import Base


class QualityCheckResult(Base):
    """一次关键数据质量检查结果。"""

    __tablename__ = "quality_check_results"
    __table_args__ = (
        Index("ix_quality_results_stock_created", "stock_code", "created_at"),
        Index("ix_quality_results_data_type_created", "data_type", "created_at"),
        Index("ix_quality_results_source_created", "source", "created_at"),
        Index("ix_quality_results_level_created", "quality_level", "created_at"),
        Index("ix_quality_results_status_created", "status", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="质量检查记录ID")
    stock_code = Column(String(16), nullable=True, index=True, comment="股票代码")
    identifier = Column(String(128), nullable=True, index=True, comment="查询标识")
    data_type = Column(String(32), nullable=False, index=True, comment="数据类型")
    source = Column(String(64), nullable=False, index=True, comment="数据源")
    quality_score = Column(Integer, nullable=False, comment="质量分")
    quality_level = Column(String(16), nullable=False, index=True, comment="high/medium/low")
    status = Column(String(16), nullable=False, index=True, comment="usable/degraded/unusable")
    action = Column(String(32), nullable=False, comment="use/warn/fallback/block")
    severity = Column(String(16), nullable=False, comment="none/low/medium/high")
    warnings = Column(Text, nullable=True, comment="质量告警 JSON")
    missing_fields = Column(Text, nullable=True, comment="缺失字段 JSON")
    issue_codes = Column(Text, nullable=True, comment="结构化问题码 JSON")
    staleness = Column(Text, nullable=True, comment="时效信息 JSON")
    meta = Column(Text, nullable=True, comment="数据源元信息 JSON")
    created_at = Column(DateTime, server_default=func.now(), index=True, comment="创建时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "stock_code": self.stock_code,
            "identifier": self.identifier,
            "data_type": self.data_type,
            "source": self.source,
            "quality_score": self.quality_score,
            "quality_level": self.quality_level,
            "status": self.status,
            "action": self.action,
            "severity": self.severity,
            "warnings": self.warnings,
            "missing_fields": self.missing_fields,
            "issue_codes": self.issue_codes,
            "staleness": self.staleness,
            "meta": self.meta,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
