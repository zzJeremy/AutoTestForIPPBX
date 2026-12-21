"""设备状态页面对象"""
import logging

from app.web.exceptions import LayUIRenderError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class DeviceStatusPage(PBXPageBase):
    """设备状态页（系统状态 → 设备状态）"""

    # 真实固件路由：/pbx/views/systemStatus/frame（deviceStatus 会 404）
    PAGE_URL = "/pbx/views/systemStatus/frame"
    # 部分旧固件仍使用 deviceStatus，保留只读直达兜底。
    LEGACY_PAGE_URL = "/pbx/views/systemStatus/deviceStatus"
    PAGE_NAME = "设备状态"
    MENU_PATH = ["系统状态", "设备状态"]

    SELECTOR_PATH = ("system_status", "device_status")

    async def goto(self, via_menu: bool = False) -> dict:
        """导航到设备状态页；frame 路由失败时回退到旧固件路由。"""
        try:
            return await super().goto(via_menu=via_menu)
        except LayUIRenderError as exc:
            if self.PAGE_URL == self.LEGACY_PAGE_URL:
                raise
            logger.warning(
                "Device status route %s failed (%s); retrying legacy route %s",
                self.PAGE_URL, exc, self.LEGACY_PAGE_URL,
            )
            original = self.PAGE_URL
            self.PAGE_URL = self.LEGACY_PAGE_URL
            try:
                return await super().goto(via_menu=False)
            finally:
                self.PAGE_URL = original

    async def refresh(self) -> dict:
        """刷新设备状态"""
        result = await self._refresh_page()
        logger.info("Device status refreshed")
        return result

    async def get_board_list(self) -> list[dict]:
        """获取单板列表。真实设备状态页为可视化槽位布局，非 layui 表格。"""
        await self.goto(via_menu=False)
        boards = await self.page.evaluate(
            """() => {
              const slots = Array.from(document.querySelectorAll('.layui-inline.slot, .slot'));
              return slots.map(el => {
                const cls = el.className || '';
                const header = el.querySelector('.slot-header');
                const footer = el.querySelector('.slot-footer');
                const board = header ? header.innerText.trim() : '';
                const slot = footer ? footer.innerText.trim() : '';
                let status = 'unknown';
                if (cls.includes('slot-no-use')) status = 'unused';
                else if (cls.includes('slot-offline')) status = 'offline';
                else if (cls.includes('slot-online-warning')) status = 'warning';
                else if (cls.includes('slot-online-block')) status = 'blocked';
                else if (cls.includes('slot-online')) status = 'online';
                const master = cls.includes('slot-master');
                return {slot, board, status, master, class: cls};
              }).filter(b => b.slot || b.board);
            }"""
        )
        logger.info("Device status boards: %s", boards)
        return boards

    async def get_call_status(self) -> dict:
        """获取呼叫状态信息"""
        await self.goto()
        return await self._extract_status_block("呼叫状态", "callStatus")

    async def get_clock_status(self) -> dict:
        """获取时钟状态信息"""
        await self.goto()
        return await self._extract_status_block("时钟状态", "clockStatus")

    async def _extract_status_block(self, label: str, field: str) -> dict:
        """从页面状态区块提取键值信息"""
        status = await self._read_config_items(
            ".layui-card-body .status-item, "
            f".status-block:has-text('{label}') .info-item, "
            ".info-item"
        )
        return status or {"label": label, "field": field}
