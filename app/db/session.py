"""
API 进程的数据库 engine 与 session 工厂

从 app/main.py 抽出，消除 app.api.* → app.main 的反向依赖（循环导入）。
依赖方向：app.main / app.api / ... → app.db.session → app.config

注意：Celery worker 使用自己的 NullPool engine（见 app/workers/test_tasks.py
FUNC-031），不复用这里的连接池 engine。
"""

import logging
from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings

logger = logging.getLogger(__name__)

# 全局数据库引擎和 session 工厂（由 init_database() 在应用启动时初始化）
_engine: Optional[AsyncEngine] = None
_async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def get_async_session_factory() -> async_sessionmaker[AsyncSession]:
    """获取异步 session 工厂"""
    if _async_session_factory is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")
    return _async_session_factory


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖注入：获取数据库 session（正常退出 commit，异常 rollback）"""
    factory = get_async_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def init_database() -> None:
    """初始化数据库连接池"""
    global _engine, _async_session_factory
    settings = get_settings()
    if not settings.database_url:
        logger.warning("database_url not configured, database features disabled")
        return

    _engine = create_async_engine(
        settings.database_url,
        echo=settings.debug,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
    )
    _async_session_factory = async_sessionmaker(
        _engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    logger.info("Database connection pool initialized")


async def close_database() -> None:
    """关闭数据库连接池"""
    global _engine, _async_session_factory
    if _engine:
        await _engine.dispose()
        _engine = None
        _async_session_factory = None
        logger.info("Database connection pool closed")
