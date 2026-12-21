"""操作日志页面对象"""
import logging

from app.web.layui.lay_form import LayForm
from app.web.page_base import PBXPageBase
from app.web.pages.logging.log_export import LogExportMixin

logger = logging.getLogger(__name__)


class OperationLogPage(LogExportMixin, PBXPageBase):
    """操作日志页（日志查询 → 操作日志）"""

    PAGE_URL = "/pbx/views/logging/operationLog"
    PAGE_NAME = "操作日志"
    MENU_PATH = ["日志记录", "操作日志"]

    SELECTOR_PATH = ("logging", "operation_log")

    async def query(self, operator: str = "", start: str = "",
                    end: str = "") -> list[dict]:
        """查询操作日志

        Args:
            operator: 操作人筛选
            start: 开始时间
            end: 结束时间
        """
        await self.goto(via_menu=False)
        has_filters = any([operator, start, end])
        form = LayForm(self.page, self.common_sel)
        if operator:
            user_sel = self.page_sel.get(
                "user_select", "select[name='operator'], input[name='operator']"
            )
            try:
                loc = self.page.locator(user_sel).first
                tag = await loc.evaluate("el => el.tagName.toLowerCase()")
                if tag == "select":
                    await form.select_dropdown("operator", operator)
                else:
                    await loc.fill(operator)
                    await loc.dispatch_event("input")
                    await loc.dispatch_event("change")
            except Exception:
                logger.warning("Operation log operator filter not applied: %s", operator)

        if start or end:
            await self._fill_time_filter(start, end)

        if has_filters:
            await self._apply_log_query_filter()
        logger.info(f"Operation log queried: operator={operator}")
        return await self.get_table_data()

    async def _fill_time_filter(self, start: str, end: str) -> None:
        """Fill time filter; supports single range field (mcuTime) or start/end pair."""
        start_sel = self.page_sel.get(
            "time_start", "input[name='mcuTime'], input[name='startTime'], input[name='createTimes']"
        )
        end_sel = self.page_sel.get(
            "time_end", "input[name='endTime'], input[name='createTimee']"
        )
        start_loc = self.page.locator(start_sel).first
        try:
            await start_loc.wait_for(state="visible", timeout=5000)
        except Exception:
            logger.warning("Operation log time start field not found")
            return

        name = ""
        try:
            name = await start_loc.evaluate("el => el.name || el.id || ''")
        except Exception:
            pass

        # Single range field (e.g. mcuTime): combine start/end.
        if name in {"mcuTime", "createTimes"} and (start or end):
            value = ""
            if start and end:
                value = f"{start} - {end}"
            else:
                value = start or end
            await start_loc.fill(value)
            await start_loc.dispatch_event("input")
            await start_loc.dispatch_event("change")
            return

        if start:
            await self._fill_time_field(start_sel, start)
        if end:
            try:
                end_loc = self.page.locator(end_sel).first
                await end_loc.wait_for(state="visible", timeout=3000)
                await end_loc.fill(end)
                await end_loc.dispatch_event("input")
                await end_loc.dispatch_event("change")
            except Exception:
                # No separate end field; try combining into start field.
                if start:
                    try:
                        await start_loc.fill(f"{start} - {end}")
                        await start_loc.dispatch_event("input")
                        await start_loc.dispatch_event("change")
                    except Exception:
                        logger.warning("Operation log end time not applied: %s", end)

    async def _fill_time_field(self, selector: str, value: str) -> None:
        """Fill a time/date input using a selector with fallbacks."""
        loc = self.page.locator(selector).first
        await loc.wait_for(state="visible", timeout=10000)
        await loc.fill(value)
        await loc.dispatch_event("input")
        await loc.dispatch_event("change")

    async def export(self) -> str:
        """导出操作日志；没有浏览器下载时返回明确 UI 证据文件路径。"""
        return await self._export_log("operation_log")
