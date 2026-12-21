"""呼叫服务器配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class CallServerConfigPage(PBXPageBase):
    """呼叫服务器配置页（基本配置 → 呼叫服务器配置）"""

    PAGE_URL = "/pbx/views/baseConfig/callServerConfig"
    PAGE_NAME = "呼叫服务器配置"
    MENU_PATH = ["基本配置", "呼叫服务器配置"]
    NEEDS_REBOOT = True

    SELECTOR_PATH = ("base_config", "call_server_config")

    async def set_global_ringtone(self, enable: bool, file: str = "") -> dict:
        """设置全局提示音

        Args:
            enable: 是否启用
            file: 提示音文件名（可选）
        """
        await self.goto()
        fields: dict = {"globalRingtone": {"switch": enable}}
        if file:
            fields["ringtoneFile"] = file
        await self.fill_form(fields)
        logger.info(f"Global ringtone set: enable={enable}, file={file}")
        return {"global_ringtone": enable, "file": file, "set": True}

    async def set_max_concurrent(self, n: int) -> dict:
        """设置最大并发数

        Args:
            n: 最大并发数
        """
        await self.goto()
        await self.fill_form({"maxConcurrent": str(n)})
        logger.info(f"Max concurrent set: {n}")
        return {"max_concurrent": n, "set": True}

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

    async def query(self) -> dict:
        """查询呼叫服务器配置"""
        await self.goto()
        return await self._read_config_items()

    async def apply(self, needs_reboot: bool = True) -> dict:
        """应用呼叫服务器配置（默认需重启生效）"""
        return await super().apply(needs_reboot=needs_reboot)
