"""AA总机配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class AaConfigPage(PBXPageBase):
    """AA总机配置页（AA配置 → AA总机配置）"""

    PAGE_URL = "/pbx/views/aaConfig/aaConfig"
    PAGE_NAME = "AA总机配置"
    MENU_PATH = ["AA配置", "AA总机配置"]

    SELECTOR_PATH = ("aa_config", "aa_config")

    async def add(self, aa_number: str, script_id: str,
                  time_strategy: str = "workday") -> dict:
        """添加AA总机

        Args:
            aa_number: AA号码
            script_id: 脚本ID
            time_strategy: 时间策略（workday/holiday）
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.fill_form({
            "aaNumber": aa_number,
            "scriptId": {"select": script_id},
            "timeStrategy": {"select": time_strategy},
        })
        await self._save_layer()
        logger.info(f"AA config added: {aa_number} -> script {script_id}")
        return {"aa_number": aa_number, "script_id": script_id,
                "time_strategy": time_strategy, "added": True}

    async def delete(self, aa_number: str) -> dict:
        """删除指定AA总机"""
        await self._click_row_action_confirmed(aa_number, "删除")
        logger.info(f"AA config deleted: {aa_number}")
        return {"aa_number": aa_number, "deleted": True}

    async def query(self) -> list[dict]:
        """查询所有AA总机"""
        return await self._query_table(via_menu=True, wait_before_read=True)

    async def delete_all(self) -> dict:
        """删除所有AA总机（清理场景）"""
        return await self._delete_all_rows_by_cell()
