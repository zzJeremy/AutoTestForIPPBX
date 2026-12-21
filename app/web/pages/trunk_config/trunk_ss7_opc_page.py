"""SS7信令点页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class TrunkSs7OpcPage(PBXPageBase):
    """SS7信令点页（中继配置 → SS7信令点）"""

    PAGE_URL = "/pbx/views/trunkConfig/trunkSs7Opc"
    PAGE_NAME = "SS7信令点"
    MENU_PATH = ["中继配置", "SS7本端信令点码"]

    SELECTOR_PATH = ("trunk_config", "trunk_ss7_opc")

    async def add(self, opc: str, dpc: str, linkset: str) -> dict:
        """添加 SS7 信令点

        Args:
            opc: 源信令点编码
            dpc: 目的信令点编码
            linkset: 链路集名称
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.fill_form({
            "opc": opc,
            "dpc": dpc,
            "linkset": {"select": linkset},
        })
        await self._save_layer()
        logger.info(f"SS7 OPC added: opc={opc}, dpc={dpc}")
        return {"opc": opc, "dpc": dpc, "linkset": linkset, "added": True}

    async def delete(self, opc: str) -> dict:
        """删除指定 SS7 信令点"""
        await self._click_row_action_confirmed(opc, "删除")
        logger.info(f"SS7 OPC deleted: {opc}")
        return {"opc": opc, "deleted": True}

    async def query(self) -> list[dict]:
        """查询 SS7 信令点"""
        return await self._query_table(via_menu=False)

    async def delete_all(self) -> dict:
        """删除所有 SS7 信令点（清理场景）"""
        return await self._delete_all_rows_by_cell()
