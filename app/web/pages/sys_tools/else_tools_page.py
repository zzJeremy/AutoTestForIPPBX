"""其他工具页面对象"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.layui.lay_layer import LayLayer
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class ElseToolsPage(PBXPageBase):
    """其他工具页（系统工具 → 其他工具）"""

    PAGE_URL = "/pbx/views/sysTools/Else"
    PAGE_NAME = "其他工具"
    MENU_PATH = ["系统工具", "其他"]

    SELECTOR_PATH = ("sys_tools", "else_tools")

    async def query(self) -> list[dict]:
        """查询当前工具列表/状态"""
        await self.goto()
        await self.page.wait_for_load_state("networkidle")
        return await self.get_table_data()

    async def reboot_system(self) -> dict:
        """触发系统重启

        Note:
            点击"重启系统"按钮并确认弹窗；实际重启等待由调用方或会话层处理。
        """
        await self.goto()
        reboot_sel = "button:has-text('重启系统'), button:has-text('重启')"
        try:
            await self.page.click(reboot_sel, timeout=10000)
        except Exception as e:
            raise ElementNotFoundError(
                reboot_sel, "reboot system button"
            ) from e
        # 确认重启弹窗
        layer = LayLayer(self.page, self.common_sel)
        await layer.handle("confirm")
        logger.info("System reboot triggered")
        return {"reboot_triggered": True}
