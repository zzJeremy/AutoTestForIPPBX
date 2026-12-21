"""呼叫状态页面对象"""
import asyncio
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class CallStatusPage(PBXPageBase):
    """呼叫状态页（系统状态 → 呼叫状态）"""

    PAGE_URL = "/pbx/views/systemStatus/callStatus"
    PAGE_NAME = "呼叫状态"
    MENU_PATH = ["系统状态", "呼叫状态"]

    SELECTOR_PATH = ("system_status", "call_status")

    async def refresh(self) -> dict:
        """刷新呼叫状态"""
        result = await self._refresh_page(via_menu=False, wait_timeout=10000)
        logger.info("Call status refreshed")
        return result

    async def get_active_calls(self) -> list[dict]:
        """获取当前活跃呼叫列表"""
        await self.goto(via_menu=False)
        return await self.get_table_data()

    async def query(self, caller: str = "", callee: str = "") -> list[dict]:
        """按主叫/被叫查询呼叫状态（有界超时，适配 8s 步骤预算）。

        Args:
            caller: 主叫号码
            callee: 被叫号码
        """
        try:
            current = self.page.url or ""
        except Exception:
            current = ""
        if self.PAGE_URL not in current:
            try:
                await asyncio.wait_for(self.goto(via_menu=False), timeout=4)
            except Exception as e:
                logger.warning("Call status goto bounded out: %s", e)
                try:
                    await self._ensure_session()
                except Exception:
                    pass

        caller_selectors = [
            self.page_sel.get("caller_input", ""),
            "input[name='caller']",
            "input[name='callerNumber']",
            "input[name='caller_number']",
            "input[name='Caller']",
            "#caller",
        ]
        callee_selectors = [
            self.page_sel.get("callee_input", ""),
            "input[name='callee']",
            "input[name='calleeNumber']",
            "input[name='callee_number']",
            "input[name='Callee']",
            "#callee",
        ]
        query_selectors = [
            self.page_sel.get("query_btn", ""),
            "button:has-text('查询')",
            "button:has-text('搜索')",
            "button:has-text('筛选')",
            "#selectBtn",
            ".layui-btn:has-text('查询')",
        ]

        async def _fill_fast(selectors: list[str], value: str, label: str) -> None:
            for sel in selectors:
                if not str(sel).strip():
                    continue
                try:
                    await self._fill_first(sel, value, label=label, timeout=1200)
                    return
                except Exception:
                    continue

        if caller:
            try:
                await asyncio.wait_for(_fill_fast(caller_selectors, caller, "call status caller"), timeout=2)
            except Exception:
                logger.debug("Call status caller fill skipped")
        if callee:
            try:
                await asyncio.wait_for(_fill_fast(callee_selectors, callee, "call status callee"), timeout=2)
            except Exception:
                logger.debug("Call status callee fill skipped")

        try:
            await self._click_first(query_selectors, timeout=1500, label="call status query")
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=1500)
            except Exception:
                pass
        except Exception as e:
            logger.warning("Call status query click skipped: %s", e)

        logger.info(f"Call status queried: caller={caller}, callee={callee}")
        try:
            return await asyncio.wait_for(self.get_table_data(max_pages=1), timeout=4)
        except Exception as e:
            logger.warning("Call status table read bounded out: %s", e)
            try:
                return await asyncio.wait_for(self.get_table_data(max_pages=1), timeout=2)
            except Exception:
                return []
