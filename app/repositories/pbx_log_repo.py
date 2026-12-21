"""PBX 日志模块 Repository。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pbx_log import UgLogBoard, UgLogEvent, UgLogFinding, UgLogSession
from app.repositories.base import BaseRepository


class UgLogBoardRepository(BaseRepository[UgLogBoard]):
    """单板日志配置快照。"""

    def __init__(self, session: AsyncSession):
        super().__init__(UgLogBoard, session)


class UgLogSessionRepository(BaseRepository[UgLogSession]):
    """采集会话。"""

    def __init__(self, session: AsyncSession):
        super().__init__(UgLogSession, session)


class UgLogEventRepository(BaseRepository[UgLogEvent]):
    """会话内逐行日志。"""

    def __init__(self, session: AsyncSession):
        super().__init__(UgLogEvent, session)


class UgLogFindingRepository(BaseRepository[UgLogFinding]):
    """分析结论。"""

    def __init__(self, session: AsyncSession):
        super().__init__(UgLogFinding, session)


__all__ = [
    "UgLogBoardRepository",
    "UgLogEventRepository",
    "UgLogFindingRepository",
    "UgLogSessionRepository",
]
