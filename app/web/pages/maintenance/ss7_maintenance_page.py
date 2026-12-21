"""SS7维护页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class Ss7MaintenancePage(PBXPageBase):
    """SS7维护页（设备维护 → SS7维护）"""

    PAGE_URL = "/pbx/views/maintenanceManage/ss7Maintenance"
    PAGE_NAME = "SS7维护"
    MENU_PATH = ["设备维护", "SS7维护"]

    SELECTOR_PATH = ("maintenance", "ss7_maintenance")

    async def query(self) -> list[dict]:
        """查询SS7链路状态"""
        return await self._query_table(
            via_menu=True, default_query_btn="button:has-text('查询')"
        )

    async def reset_link(self, link_id: str) -> dict:
        """复位指定SS7链路"""
        await self.goto()
        await self._click_row_action_confirmed(
            link_id, "复位", label="reset link row not found"
        )
        logger.info(f"SS7 link reset: {link_id}")
        return {"link_id": link_id, "reset": True}

    async def block_link(self, link_id: str) -> dict:
        """闭塞指定SS7链路"""
        await self.goto()
        await self._click_row_action_confirmed(
            link_id, "闭塞", label="block link row not found"
        )
        logger.info(f"SS7 link blocked: {link_id}")
        return {"link_id": link_id, "blocked": True}

    async def unblock_link(self, link_id: str) -> dict:
        """解闭指定SS7链路"""
        await self.goto()
        await self._click_row_action_confirmed(
            link_id, "解闭", label="unblock link row not found"
        )
        logger.info(f"SS7 link unblocked: {link_id}")
        return {"link_id": link_id, "unblocked": True}
