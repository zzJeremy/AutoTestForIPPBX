"""定时器配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class TimerConfigPage(PBXPageBase):
    """定时器配置页（基本配置 → 定时器配置）"""

    PAGE_URL = "/pbx/views/baseConfig/timerConfig"
    PAGE_NAME = "定时器配置"
    MENU_PATH = ["基本配置", "定时器配置"]

    SELECTOR_PATH = ("base_config", "timer_config")

    async def set_timer(self, name: str, value: str) -> dict:
        """设置定时器值

        Args:
            name: 定时器名称
            value: 定时器值
        """
        await self.goto()
        await self.fill_form({name: str(value)})
        logger.info(f"Timer set: {name}={value}")
        return {"timer": name, "value": value, "set": True}

    async def query(self) -> dict:
        """查询定时器配置"""
        await self.goto()
        return await self._read_config_items(
            ".layui-card-body .info-item, .config-item, "
            ".layui-form-item .layui-form-label"
        )
