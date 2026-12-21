"""信令链路状态页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class SignalLinkStatusPage(PBXPageBase):
    """信令链路状态页（系统状态 → 信令链路状态）"""

    PAGE_URL = "/pbx/views/systemStatus/signalLinkStatus"
    PAGE_NAME = "信令链路状态"
    MENU_PATH = ["系统状态", "信令链路状态"]

    SELECTOR_PATH = ("system_status", "signal_link_status")

    async def refresh(self) -> dict:
        """刷新信令链路状态"""
        result = await self._refresh_page()
        logger.info("Signal link status refreshed")
        return result

    async def query(self) -> list[dict]:
        """查询信令链路状态列表"""
        rows = await self._query_table(
            via_menu=True, default_query_btn="button:has-text('查询')"
        )
        logger.info("Signal link status queried")
        return rows
