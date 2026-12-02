"""自选股 ORM 模型（本地存储，替代妙想 mx_zixuan 云端自选）。"""

from sqlalchemy import Column, DateTime, Integer, String, UniqueConstraint, func

from app.models.database import Base


class WatchlistItem(Base):
    """自选股条目：同一用户下代码唯一。"""

    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("user_id", "market", "code", name="uq_watchlist_user_market_code"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="记录ID")
    user_id = Column(String(64), nullable=False, default="default", index=True, comment="用户标识")
    code = Column(String(16), nullable=False, index=True, comment="股票代码")
    market = Column(String(8), nullable=False, default="cn", comment="市场: cn/hk/us")
    name = Column(String(64), nullable=False, default="", comment="股票名称")
    note = Column(String(255), nullable=True, comment="备注")
    sort_order = Column(Integer, nullable=False, default=0, comment="排序序号")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "code": self.code,
            "market": self.market,
            "name": self.name,
            "note": self.note or "",
            "sort_order": self.sort_order,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
