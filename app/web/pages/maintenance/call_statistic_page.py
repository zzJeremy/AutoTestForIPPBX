"""呼叫统计页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class CallStatisticPage(PBXPageBase):
    """呼叫统计页（设备维护 → 呼叫统计）"""

    PAGE_URL = "/pbx/views/maintenanceManage/callStatistic"
    PAGE_NAME = "呼叫统计"
    MENU_PATH = ["设备维护", "呼叫统计"]

    SELECTOR_PATH = ("maintenance", "call_statistic")

    async def query(self, start: str = "", end: str = "") -> list[dict]:
        """查询指定时间范围内的呼叫统计

        Args:
            start: 起始时间，如 "2026-01-01 00:00:00"
            end: 结束时间，如 "2026-01-31 23:59:59"
        """
        await self.goto()
        start_input = self.page_sel.get(
            "time_start", "input[name='startTime']"
        )
        end_input = self.page_sel.get(
            "time_end", "input[name='endTime']"
        )
        query_btn = self.page_sel.get(
            "query_btn", "button:has-text('查询')"
        )
        if start:
            await self.page.fill(start_input, start)
        if end:
            await self.page.fill(end_input, end)
        await self.page.click(query_btn)
        await self.page.wait_for_load_state("networkidle")
        logger.info(f"Call statistic queried: start={start}, end={end}")
        return await self.get_table_data()

    async def export(self) -> str:
        """导出呼叫统计数据，返回导出文件路径"""
        await self.goto()
        export_btn = self.page_sel.get(
            "export_btn", "button:has-text('导出')"
        )
        await self.page.click(export_btn)
        await self.page.wait_for_load_state("networkidle")
        # 导出文件路径通常在提示信息中
        file_path = await self._read_export_path()
        logger.info(f"Call statistic exported: {file_path}")
        return file_path

    async def _read_export_path(self) -> str:
        """读取导出文件路径提示"""
        try:
            elem = await self.page.query_selector(
                ".layui-layer-msg, .export-path, .result-tip"
            )
            if elem:
                text = await elem.text_content()
                return text.strip() if text else ""
        except Exception:
            pass
        return ""
