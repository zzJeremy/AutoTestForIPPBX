"""传真配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class FaxConfigPage(PBXPageBase):
    """传真配置页（基本配置 → 传真配置）"""

    PAGE_URL = "/pbx/views/baseConfig/faxConfig"
    PAGE_NAME = "传真配置"
    MENU_PATH = ["基本配置", "传真配置"]

    SELECTOR_PATH = ("base_config", "fax_config")

    async def set_mode(self, mode: str = "T38") -> dict:
        """设置传真模式

        Args:
            mode: 传真模式（T38/G711）
        """
        await self.goto()
        await self.fill_form({"faxMode": {"select": mode}})
        logger.info(f"Fax mode set: {mode}")
        return {"mode": mode, "set": True}

    async def set_baud_rate(self, rate: str) -> dict:
        """设置波特率

        Args:
            rate: 波特率，如 "9600"
        """
        await self.goto()
        await self.fill_form({"baudRate": {"select": str(rate)}})
        logger.info(f"Baud rate set: {rate}")
        return {"baud_rate": rate, "set": True}

    async def query(self) -> dict:
        """查询传真配置"""
        await self.goto()
        return await self._read_config_items()
