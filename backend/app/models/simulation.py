"""模拟交易 ORM 模型（本地撮合，替代妙想 mockTrading 云端接口）。

四张表：
- simulation_accounts   账户资金（每用户一条）
- simulation_positions  持仓
- simulation_orders     委托
- simulation_trades     成交流水
"""

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)

from app.models.database import Base


class SimulationAccount(Base):
    """模拟账户（现金与冻结资金）。"""

    __tablename__ = "simulation_accounts"
    __table_args__ = (UniqueConstraint("user_id", name="uq_simulation_account_user"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="账户ID")
    user_id = Column(String(64), nullable=False, default="default", index=True, comment="用户标识")
    initial_cash = Column(Float, nullable=False, default=1000000.0, comment="初始资金")
    cash = Column(Float, nullable=False, default=1000000.0, comment="可用资金")
    frozen_cash = Column(Float, nullable=False, default=0.0, comment="冻结资金")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class SimulationPosition(Base):
    """持仓：同一用户同一代码唯一。"""

    __tablename__ = "simulation_positions"
    __table_args__ = (UniqueConstraint("user_id", "market", "code", name="uq_simulation_position_user_market_code"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="持仓ID")
    user_id = Column(String(64), nullable=False, default="default", index=True, comment="用户标识")
    code = Column(String(16), nullable=False, index=True, comment="股票代码")
    market = Column(String(8), nullable=False, default="cn", comment="市场: cn/hk/us")
    name = Column(String(64), nullable=False, default="", comment="股票名称")
    quantity = Column(Integer, nullable=False, default=0, comment="持仓数量")
    available = Column(Integer, nullable=False, default=0, comment="可卖数量")
    avg_cost = Column(Float, nullable=False, default=0.0, comment="持仓均价")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class SimulationOrder(Base):
    """委托单。status: pending 待成交 / done 已成交 / cancelled 已撤单 / rejected 废单。"""

    __tablename__ = "simulation_orders"
    __table_args__ = (Index("ix_simulation_orders_user_created", "user_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="委托ID")
    order_id = Column(String(32), nullable=False, unique=True, index=True, comment="委托编号")
    user_id = Column(String(64), nullable=False, default="default", index=True, comment="用户标识")
    code = Column(String(16), nullable=False, index=True, comment="股票代码")
    market = Column(String(8), nullable=False, default="cn", comment="市场: cn/hk/us")
    name = Column(String(64), nullable=False, default="", comment="股票名称")
    side = Column(String(8), nullable=False, comment="buy 买入 / sell 卖出")
    price = Column(Float, nullable=False, default=0.0, comment="委托价格")
    filled_price = Column(Float, nullable=True, comment="成交价格")
    quantity = Column(Integer, nullable=False, default=0, comment="委托数量")
    filled_qty = Column(Integer, nullable=False, default=0, comment="成交数量")
    status = Column(String(16), nullable=False, default="pending", index=True, comment="委托状态")
    message = Column(String(255), nullable=True, comment="状态说明")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    filled_at = Column(DateTime, nullable=True, comment="成交时间")


class SimulationTrade(Base):
    """成交流水。"""

    __tablename__ = "simulation_trades"
    __table_args__ = (Index("ix_simulation_trades_user_traded", "user_id", "traded_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True, comment="成交ID")
    order_id = Column(
        String(32),
        ForeignKey("simulation_orders.order_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属委托编号",
    )
    user_id = Column(String(64), nullable=False, default="default", index=True, comment="用户标识")
    code = Column(String(16), nullable=False, comment="股票代码")
    market = Column(String(8), nullable=False, default="cn", comment="市场: cn/hk/us")
    side = Column(String(8), nullable=False, comment="buy / sell")
    price = Column(Float, nullable=False, comment="成交价")
    quantity = Column(Integer, nullable=False, comment="成交数量")
    amount = Column(Float, nullable=False, comment="成交金额")
    traded_at = Column(DateTime, server_default=func.now(), comment="成交时间")
