"""
信令跟踪 Repository
"""

from typing import List

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.signaling_trace import SignalingTrace
from app.repositories.base import BaseRepository


class SignalingTraceRepository(BaseRepository[SignalingTrace]):

    def __init__(self, session: AsyncSession):
        super().__init__(SignalingTrace, session)

    async def list_by_execution(self, execution_id: int) -> List[SignalingTrace]:
        items, _ = await self.list(page=1, page_size=500, execution_id=execution_id)
        return items

    async def list_by_result(self, result_id: int) -> List[SignalingTrace]:
        items, _ = await self.list(page=1, page_size=500, result_id=result_id)
        return items
