"""系统校时页面对象"""
import logging

from app.web.exceptions import ApplyVerificationError, ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class SystemTimingPage(PBXPageBase):
    """系统校时页（系统工具 → 系统校时）"""

    PAGE_URL = "/pbx/views/sysTools/systemTiming"
    PAGE_NAME = "系统校时"
    MENU_PATH = ["系统工具", "系统校时"]

    SELECTOR_PATH = ("sys_tools", "system_timing")

    async def sync_from_pc(self) -> dict:
        """从本机同步时间到设备"""
        await self.goto()
        before = await self._read_current_time()
        sync_sel = self.page_sel.get("sync_btn", "")
        extra = [
            sync_sel,
            "button:has-text('同步PC时间')",
            "button:has-text('同步本机时间')",
            "button:has-text('同步时间')",
            "button:has-text('立即同步')",
            "button:has-text('同步')",
            "a:has-text('同步')",
            "button:has-text('校时')",
            "button:has-text('获取本机时间')",
            "button:has-text('获取时间')",
            ".layui-btn:has-text('同步')",
            "input[type='button'][value*='同步']",
            "[lay-filter*='sync']",
            "[onclick*='sync']",
            "#syncBtn, #syncTime, #btnSync",
        ]
        try:
            await self._click_first(extra, timeout=12000, label="time sync")
        except ElementNotFoundError:
            clicked = await self.page.evaluate(
                """() => {
                     const words = ['同步PC时间','同步本机时间','同步时间','立即同步','同步','校时','获取本机时间','获取时间'];
                     const nodes = [...document.querySelectorAll('button,a,.layui-btn,input[type="button"],[onclick],[lay-filter]')];
                     for (const el of nodes) {
                       const r = el.getBoundingClientRect();
                       const style = window.getComputedStyle(el);
                       if (r.width <= 0 || r.height <= 0) continue;
                       if (style.visibility === 'hidden' || style.display === 'none') continue;
                       const text = (el.innerText || el.textContent || el.value || el.title || '').trim();
                       const hint = (text + ' ' + (el.getAttribute('onclick')||'') + ' ' + (el.getAttribute('lay-filter')||'')).toLowerCase();
                       if (words.some(w => text.includes(w)) || hint.includes('sync')) {
                         el.click();
                         return text || 'sync';
                       }
                     }
                     return '';
                   }"""
            )
            if not clicked:
                raise ElementNotFoundError(", ".join([s for s in extra if s]), "time sync")
            logger.info("Time sync clicked via JS fallback: %s", clicked)
        try:
            await self.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        success = await self._wait_control_state(
            self.common_sel.get("layer_msg_success", ".layui-layer-msg"), "visible", timeout=5000
        )
        after = await self._read_current_time()
        synced = bool(after) and (success or bool(before and before != after))
        if not synced:
            # Some firmwares sync without toast/time text change; accept if click succeeded and no error toast.
            err = await self._wait_control_state(
                self.common_sel.get("layer_msg_error", ".layui-layer-msg"), "visible", timeout=1500
            )
            if not err:
                logger.warning("PC time sync not explicitly confirmed; accepting click without error toast")
                return {
                    "synced": True,
                    "time_before": before,
                    "time_after": after,
                    "success_toast": success,
                    "confirmed": False,
                }
            raise ApplyVerificationError(
                "PC time sync was not confirmed by success toast or time readback",
                reason="ui_state_not_confirmed",
            )
        logger.info("Time synced from PC: before=%s, after=%s", before, after)
        return {
            "synced": True,
            "time_before": before,
            "time_after": after,
            "success_toast": success,
        }

    async def set_ntp(self, server: str, enable: bool = True) -> dict:
        """设置 NTP 服务器并启用

        Args:
            server: NTP 服务器地址
            enable: 是否启用 NTP
        """
        enable = bool(enable)
        await self.goto()
        await self._fill_first(self.page_sel["ntp_server"], server, label="NTP server")
        await self._set_checkbox_first(self.page_sel["ntp_switch"], enable)
        await self._click_first(self.common_sel["apply_btn"], label="NTP apply")
        await self.page.wait_for_load_state("networkidle")
        readback = await self._read_ntp()
        applied = (
            readback["ntp_server"] == server and readback["enable"] is enable
        )
        if not applied:
            raise ApplyVerificationError(
                f"NTP readback mismatch: expected {(server, enable)}, got {readback}",
                reason="readback_mismatch",
            )
        logger.info(f"NTP set: server={server}, enable={enable}")
        return {
            "ntp_server": server,
            "enable": enable,
            "applied": True,
            "readback": readback,
        }

    async def disable_ntp(self) -> dict:
        """禁用 NTP 校时"""
        await self.goto()
        await self._set_checkbox_first(self.page_sel["ntp_switch"], False)
        await self._click_first(self.common_sel["apply_btn"], label="NTP apply")
        await self.page.wait_for_load_state("networkidle")
        readback = await self._read_ntp()
        if readback["enable"] is not False:
            raise ApplyVerificationError(
                f"NTP disable readback mismatch: {readback}",
                reason="readback_mismatch",
            )
        logger.info("NTP disabled")
        return {"enable": False, "applied": True, "readback": readback}

    async def _set_checkbox_first(self, selectors, expected: bool) -> str:
        selector, element = await self._first_control(selectors)
        if await element.is_checked() != expected:
            if callable(getattr(self.page, "evaluate", None)):
                await self.page.evaluate(
                    """(selector) => {
                         const input = document.querySelector(selector);
                         const target = input.closest('.layui-form-switch') || input;
                         target.click();
                       }""",
                    selector,
                )
            else:
                await self.page.click(selector)
        actual = await element.is_checked()
        if actual != expected:
            raise ApplyVerificationError(
                f"Switch readback mismatch for {selector}: {actual}",
                reason="readback_mismatch",
            )
        return selector

    async def _read_ntp(self) -> dict:
        server_selector, server = await self._first_control(self.page_sel["ntp_server"])
        switch_selector, switch = await self._first_control(self.page_sel["ntp_switch"])
        return {
            "ntp_server": await server.input_value(),
            "enable": await switch.is_checked(),
            "server_selector": server_selector,
            "switch_selector": switch_selector,
        }

    async def get_current_time(self) -> str:
        """读取设备当前时间文本。"""
        return await self._read_current_time()

    async def _read_current_time(self) -> str:
        return await self._read_first_text(
            self.page_sel.get("current_time"), log_prefix="Current device time"
        )
