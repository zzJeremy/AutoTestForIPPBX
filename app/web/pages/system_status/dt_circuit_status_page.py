"""数字中继电路状态页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class DtCircuitStatusPage(PBXPageBase):
    """数字中继电路状态页（系统状态 → 数字中继电路状态）"""

    PAGE_URL = "/pbx/views/systemStatus/digitalTrkCirStatus"
    PAGE_NAME = "数字中继电路状态"
    MENU_PATH = ["系统状态", "数字中继电路状态"]

    SELECTOR_PATH = ("system_status", "dt_circuit_status")

    async def refresh(self) -> dict:
        """刷新数字中继电路状态"""
        result = await self._refresh_page()
        logger.info("DT circuit status refreshed")
        return result

    async def query(self, board: str = "", port: str = "") -> list[dict]:
        """按单板/端口查询数字中继电路状态

        Args:
            board: 单板编号
            port: 端口编号
        """
        await self.goto()
        board_input = self.page_sel.get(
            "board_input", "input[name='board']"
        )
        port_input = self.page_sel.get(
            "port_input", "input[name='port']"
        )
        query_btn = self.page_sel.get(
            "query_btn", "button:has-text('查询')"
        )
        if board:
            await self.page.fill(board_input, board)
        if port:
            await self.page.fill(port_input, port)
        try:
            await self.page.click(query_btn, timeout=5000)
            await self.page.wait_for_load_state("networkidle")
        except Exception:
            pass
        logger.info(f"DT circuit status queried: board={board}, port={port}")
        return await self.get_table_data()
