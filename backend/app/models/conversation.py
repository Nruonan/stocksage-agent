"""
对话会话与消息 ORM 模型。

对应 database-records-design.md Phase 2。
"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, func

from app.models.database import Base


class ConversationSession(Base):
    """一次用户对话会话。"""

    __tablename__ = "conversation_sessions"
    __table_args__ = (
        Index("ix_conversation_sessions_user_updated", "user_id", "updated_at"),
        Index("ix_conversation_sessions_user_stock_updated", "user_id", "stock_code", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="会话ID")
    user_id = Column(String(64), nullable=False, index=True, comment="用户标识")
    title = Column(String(256), nullable=False, comment="会话标题")
    stock_code = Column(String(16), nullable=True, comment="关联股票代码")
    stock_name = Column(String(64), nullable=True, comment="关联股票名称")
    status = Column(String(32), nullable=False, default="active", comment="active/archived")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class ConversationMessage(Base):
    """会话中的一条消息。"""

    __tablename__ = "conversation_messages"
    __table_args__ = (
        Index("ix_conversation_messages_session_created", "session_id", "created_at"),
        Index("ix_conversation_messages_user_created", "user_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="消息ID")
    session_id = Column(
        Integer,
        ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属会话ID",
    )
    user_id = Column(String(64), nullable=False, index=True, comment="用户标识")
    role = Column(String(32), nullable=False, comment="user/assistant/system")
    content = Column(Text, nullable=False, comment="消息正文")
    stock_code = Column(String(16), nullable=True, comment="关联股票代码")
    stock_name = Column(String(64), nullable=True, comment="关联股票名称")
    token_count = Column(Integer, nullable=True, comment="估算token数")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "role": self.role,
            "content": self.content,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "token_count": self.token_count,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
