"""媒体配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class MediaConfigPage(PBXPageBase):
    """媒体配置页（基本配置 → 媒体配置）"""

    PAGE_URL = "/pbx/views/baseConfig/mediaConfig"
    PAGE_NAME = "媒体配置"
    MENU_PATH = ["基本配置", "媒体配置"]

    SELECTOR_PATH = ("base_config", "media_config")

    async def set_codec(self, codec_list: list) -> dict:
        """设置编解码列表

        Args:
            codec_list: 编解码列表，如 ["G711A", "G711U", "G729"]
        """
        await self.goto()
        fields: dict = {}
        for codec in codec_list:
            fields[codec] = {"checkbox": True}
        await self.fill_form(fields)
        logger.info(f"Codec set: {codec_list}")
        return {"codec_list": codec_list, "set": True}

    async def set_vad(self, enable: bool) -> dict:
        """设置VAD（静音检测）

        Args:
            enable: 是否启用
        """
        await self.goto()
        await self.fill_form({"vad": {"switch": enable}})
        logger.info(f"VAD set: {enable}")
        return {"vad": enable, "set": True}

    async def set_jitter_buffer(self, size: int) -> dict:
        """设置抖动缓冲

        Args:
            size: 抖动缓冲大小（ms）
        """
        await self.goto()
        await self.fill_form({"jitterBuffer": str(size)})
        logger.info(f"Jitter buffer set: {size}")
        return {"jitter_buffer": size, "set": True}

    async def query(self) -> dict:
        """查询媒体配置"""
        await self.goto()
        return await self._read_config_items()
