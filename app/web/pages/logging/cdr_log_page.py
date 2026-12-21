"""话单日志页面对象"""
import asyncio
import logging

from app.web.page_base import PBXPageBase
from app.web.pages.logging.log_export import LogExportMixin

logger = logging.getLogger(__name__)


class CdrLogPage(LogExportMixin, PBXPageBase):
    """话单日志页（日志查询 → 话单日志）"""

    PAGE_URL = "/pbx/views/logging/callerCDRLog"
    PAGE_NAME = "话单日志"
    MENU_PATH = ["日志记录", "话单日志"]

    SELECTOR_PATH = ("logging", "cdr_log")

    async def query(self, caller: str = "", callee: str = "",
                    start: str = "", end: str = "") -> list[dict]:
        """查询话单日志

        Args:
            caller: 主叫号码筛选
            callee: 被叫号码筛选
            start: 开始时间
            end: 结束时间
        """
        try:
            await asyncio.wait_for(self.goto(via_menu=False), timeout=20)
        except Exception as e:
            logger.warning("CDR log goto slow/failed, continuing: %s", e)
            try:
                await self._ensure_session()
            except Exception:
                pass
        has_filters = any([caller, callee, start, end])
        if caller:
            await self._safe_fill_filter(
                self.page_sel.get("caller_input", "input[name='Caller'], input[name='caller']"),
                caller,
                "caller",
            )
        if callee:
            await self._safe_fill_filter(
                self.page_sel.get("callee_input", "input[name='Callee'], input[name='callee']"),
                callee,
                "callee",
            )
        if start:
            await self._safe_fill_filter(
                self.page_sel.get("time_start", "input[name='startTime']"),
                start,
                "start",
            )
        if end:
            await self._safe_fill_filter(
                self.page_sel.get("time_end", "input[name='endTime']"),
                end,
                "end",
            )
        if has_filters:
            await self._apply_log_query_filter(networkidle_timeout=1200)
        logger.info(f"CDR log queried: caller={caller}, callee={callee}")
        try:
            return await asyncio.wait_for(self.get_table_data(), timeout=25)
        except Exception as e:
            logger.warning("CDR log get_table_data timed out/failed: %s", e)
            return []

    async def _safe_fill_filter(self, selector: str, value: str, label: str) -> None:
        try:
            await asyncio.wait_for(self._fill_filter_field(selector, value), timeout=8)
        except Exception as e:
            logger.warning("CDR log fill %s skipped: %s", label, e)

    async def _fill_filter_field(self, selector: str, value: str) -> None:
        loc = self.page.locator(selector).first
        await loc.wait_for(state="visible", timeout=5000)
        await loc.fill(value)
        await loc.dispatch_event("input")
        await loc.dispatch_event("change")

    async def export(self) -> str:
        """导出话单日志。

        .218 页面没有导出控件时，明确记录 ``export_available=false`` 并返回
        表格快照证据路径；有控件时优先捕获真实 download。
        """
        return await self._export_log("cdr_log", allow_table_fallback=True)
