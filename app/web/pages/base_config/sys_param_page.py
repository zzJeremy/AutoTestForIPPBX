"""系统参数页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class SysParamPage(PBXPageBase):
    """系统参数页（基本配置 → 系统参数）"""

    PAGE_URL = "/pbx/views/baseConfig/sysParam"
    PAGE_NAME = "系统参数"
    MENU_PATH = ["基本配置", "系统参数"]
    NEEDS_REBOOT = True

    SELECTOR_PATH = ("base_config", "sys_param")

    async def set_unified_mgmt(self, enable: bool, url: str = "") -> dict:
        """设置统一管理

        Args:
            enable: 是否启用
            url: 统一管理URL（可选）
        """
        await self.goto()
        fields: dict = {"unifiedMgmt": {"switch": enable}}
        if url:
            fields["mgmtUrl"] = url
        await self.fill_form(fields)
        logger.info(f"Unified mgmt set: enable={enable}, url={url}")
        return {"unified_mgmt": enable, "url": url, "set": True}

    async def set_func_code(self, code: str, value: str) -> dict:
        """设置功能码

        Args:
            code: 功能码名称
            value: 功能码值
        """
        await self.goto()
        await self.fill_form({code: str(value)})
        logger.info(f"Func code set: {code}={value}")
        return {"code": code, "value": value, "set": True}

    async def set_call_limit(self, n: int) -> dict:
        """设置呼叫限制数

        Args:
            n: 呼叫限制数
        """
        await self.goto()
        await self.fill_form({"callLimit": str(n)})
        logger.info(f"Call limit set: {n}")
        return {"call_limit": n, "set": True}

    async def query(self) -> dict:
        """查询系统参数"""
        await self.goto()
        return await self._read_config_items()

    async def apply(self, needs_reboot: bool = True) -> dict:
        """应用系统参数配置（默认需重启生效）"""
        return await super().apply(needs_reboot=needs_reboot)
