"""中继电路群页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class TrunkCicGroupPage(PBXPageBase):
    """中继电路群页（中继配置 → 中继电路群）"""

    PAGE_URL = "/pbx/views/trunkConfig/trunkCicGroup"
    PAGE_NAME = "中继电路群"
    MENU_PATH = ["中继配置", "数字局向电路群"]

    SELECTOR_PATH = ("trunk_config", "trunk_cic_group")

    async def add(self, name: str, signalling: str, range_start: str,
                  range_end: str) -> dict:
        """添加中继电路群

        Args:
            name: 电路群名称
            signalling: 信令类型
            range_start: 起始电路号
            range_end: 结束电路号
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.fill_form({
            "cicGroupName": name,
            "signalling": {"select": signalling},
            "rangeStart": range_start,
            "rangeEnd": range_end,
        })
        await self._save_layer()
        logger.info(f"CIC group added: {name}")
        return {
            "name": name,
            "signalling": signalling,
            "range_start": range_start,
            "range_end": range_end,
            "added": True,
        }

    async def delete(self, name: str) -> dict:
        """删除指定中继电路群"""
        await self._click_row_action_confirmed(name, "删除")
        logger.info(f"CIC group deleted: {name}")
        return {"name": name, "deleted": True}

    async def query(self) -> list[dict]:
        """查询中继电路群"""
        return await self._query_table(via_menu=False)

    async def delete_all(self) -> dict:
        """删除所有中继电路群（清理场景）"""
        return await self._delete_all_rows_by_cell()
