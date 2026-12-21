"""告警日志页面对象"""
import logging

from app.web.layui.lay_form import LayForm
from app.web.page_base import PBXPageBase
from app.web.pages.logging.log_export import LogExportMixin

logger = logging.getLogger(__name__)


class AlarmLogPage(LogExportMixin, PBXPageBase):
    """告警日志页（日志查询 → 告警日志）"""

    PAGE_URL = "/pbx/views/logging/logAlarm"
    PAGE_NAME = "告警日志"
    MENU_PATH = ["日志记录", "告警日志"]

    SELECTOR_PATH = ("logging", "alarm_log")

    async def query(self, type: str = "", level: str = "",
                    start: str = "", end: str = "") -> list[dict]:
        """查询告警日志

        Args:
            type: 告警类型筛选
            level: 告警级别筛选
            start: 开始时间
            end: 结束时间
        """
        await self.goto(via_menu=False)
        has_filters = any([type, level, start, end])
        form = LayForm(self.page, self.common_sel)
        if type:
            await form.select_dropdown("alarmType", type)
        if level:
            await form.select_dropdown("alarmLevel", level)
        if start:
            await form.fill_input("startTime", start)
        if end:
            await form.fill_input("endTime", end)
        if has_filters:
            await self._apply_log_query_filter(networkidle_timeout=1200)
        logger.info(f"Alarm log queried: type={type}, level={level}")
        return await self.get_table_data()

    async def acknowledge(self, ids: list) -> dict:
        """确认指定告警

        Args:
            ids: 告警ID列表
        """
        await self.goto()
        # 勾选指定行
        for alarm_id in ids:
            try:
                cb = await self.page.query_selector(
                    f".layui-table-body tr:has-text('{alarm_id}') "
                    "input[type='checkbox']",
                    timeout=3000,
                )
                if cb and not await cb.is_checked():
                    await cb.click()
            except Exception as e:
                logger.warning(f"Alarm row not found for ack: {alarm_id} ({e})")
        # 点击确认告警
        await self.page.click(self.page_sel["acknowledge_btn"])
        await self.page.wait_for_load_state("networkidle")
        logger.info(f"Alarms acknowledged: count={len(ids)}")
        return {"acknowledged_ids": ids, "count": len(ids)}

    async def acknowledge_all(self) -> dict:
        """确认全部告警"""
        await self.goto()
        # 勾选表头全选复选框
        try:
            cb = await self.page.query_selector(
                ".layui-table-header input[type='checkbox']", timeout=3000
            )
            if cb and not await cb.is_checked():
                await cb.click()
        except Exception as e:
            logger.warning(f"Select-all checkbox not found: {e}")
        # 点击确认告警
        await self.page.click(self.page_sel["acknowledge_btn"])
        await self.page.wait_for_load_state("networkidle")
        logger.info("All alarms acknowledged")
        return {"acknowledged_all": True}

    async def export(self) -> str:
        """导出告警日志；没有浏览器下载时返回明确 UI 证据文件路径。"""
        return await self._export_log("alarm_log")
