"""部件配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class ComponentConfigPage(PBXPageBase):
    """部件配置页（基本配置 → 部件配置）"""

    PAGE_URL = "/pbx/views/baseConfig/componentConfig"
    PAGE_NAME = "部件配置"
    MENU_PATH = ["基本配置", "部件配置"]

    SELECTOR_PATH = ("base_config", "component_config")

    async def set_chassis(self, chassis_type: str) -> dict:
        """设置机箱类型

        Args:
            chassis_type: 机箱类型
        """
        await self.goto()
        await self.fill_form({"chassisType": {"select": chassis_type}})
        logger.info(f"Chassis type set: {chassis_type}")
        return {"chassis_type": chassis_type, "set": True}

    async def add_board(self, slot: str, board_type: str) -> dict:
        """添加单板

        Args:
            slot: 槽位号
            board_type: 单板类型
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        fields: dict = {
            "slot": slot,
            "boardType": {"select": board_type},
        }
        await self.fill_form(fields)
        await self._save_layer()
        logger.info(f"Board added: slot={slot}, type={board_type}")
        return {"slot": slot, "board_type": board_type, "added": True}

    async def set_clock_source(self, source: str, port: str = "") -> dict:
        """设置时钟源

        Args:
            source: 时钟源
            port: 端口（可选）
        """
        await self.goto()
        fields: dict = {"clockSource": {"select": source}}
        if port:
            fields["clockPort"] = port
        await self.fill_form(fields)
        logger.info(f"Clock source set: source={source}, port={port}")
        return {"source": source, "port": port, "set": True}

    async def query(self) -> list[dict]:
        """查询单板列表"""
        await self.goto()
        return await self.get_table_data()
