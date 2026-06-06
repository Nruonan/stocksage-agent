"""
智能股票分析助手 — 数据库连接模块

使用 SQLAlchemy 异步引擎访问数据库。
默认使用 PostgreSQL + asyncpg。
"""

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
import sys
from pathlib import Path

# 确保能导入配置模块
_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "backend"))

from app.config import settings


# 将同步风格 PostgreSQL URL 转换为异步驱动 URL
def _build_async_url(url: str) -> str:
    """将 PostgreSQL DATABASE_URL 转为 SQLAlchemy async URL。"""
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


# 创建异步引擎
engine = create_async_engine(
    _build_async_url(settings.DATABASE_URL),
    echo=False,  # 开发时可设为True查看SQL日志
)

# 创建异步会话工厂
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# SQLAlchemy声明式基类
class Base(DeclarativeBase):
    pass


async def init_db():
    """初始化数据库，创建所有表"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db_session() -> AsyncSession:
    """获取数据库会话（FastAPI依赖注入用）"""
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()


async def close_db():
    """关闭数据库连接"""
    await engine.dispose()
