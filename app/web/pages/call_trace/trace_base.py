"""呼叫追踪页共用流程（SIP 追踪 / 信令追踪）。

两页的按钮语义、状态确认与清空回读完全一致，仅过滤字段与文案不同；
差异通过子类属性 ``FILTER_KEY`` / ``TRACE_NAME`` / ``STOP_EXTENDED`` 表达。
"""
import logging

from app.web.exceptions import ApplyVerificationError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class TracePageBase(PBXPageBase):
    """追踪页基类：start / stop / clear / 数据读取共用实现。"""

    # 过滤参数名（同时作为返回结果键前缀）："filter" / "link"
    FILTER_KEY = "filter"
    # 日志与错误文案前缀："SIP trace" / "Signal trace"
    TRACE_NAME = "Trace"
    # .66 等固件需要额外的停止确认路径（单按钮文案切换 / JS 二次点击）
    STOP_EXTENDED = False
    # 清空回读时优先读取 input 值（SIP 结果区可能是 textarea）
    CLEAR_READ_INPUT_VALUE = False

    async def _start_trace(self, value: str, filter_input_key: str) -> dict:
        name = self.TRACE_NAME
        await self.goto()
        filter_selector = ""
        filter_applied = False
        filter_input = self.page_sel.get(filter_input_key)
        if value and filter_input:
            if await self._optional_input_value(filter_input) is not None:
                filter_selector = await self._fill_first(
                    filter_input, value, label=f"{name} {self.FILTER_KEY}"
                )
                filter_applied = True
            else:
                logger.warning(
                    "%s %s control absent; starting unfiltered", name, self.FILTER_KEY
                )
        stop_was_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
        start_was_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
        await self._click_first(self.page_sel["start_btn"], label=f"{name} start")
        await self.confirm_layer_if_present()
        await self.page.wait_for_load_state("networkidle")

        async def start_confirmed() -> bool:
            stop_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
            start_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
            stop_visible = await self._control_state(self.page_sel["stop_btn"], "visible")
            start_visible = await self._control_state(self.page_sel["start_btn"], "visible")
            running = await self._control_state(self.page_sel["running_indicator"], "visible")
            if stop_enabled and not stop_was_enabled:
                return True
            if start_was_enabled and not start_enabled:
                return True
            if running:
                return True
            # Some firmwares toggle visibility or keep both enabled but show stop.
            if stop_visible and not start_visible:
                return True
            try:
                body_text = await self.page.inner_text("body")
            except Exception:
                body_text = ""
            if any(token in (body_text or "") for token in ("抓包中", "追踪中", "运行中", "停止抓包", "停止追踪")):
                # Only accept text signal when stop control is present/active.
                if stop_visible or stop_enabled:
                    return True
            return False

        started = await self._wait_for(start_confirmed, timeout=12)
        if not started:
            raise ApplyVerificationError(
                f"{name} start was not confirmed by stop-button/state",
                reason="ui_state_not_confirmed",
            )
        key = self.FILTER_KEY
        logger.info(f"{name} started: {key}={value}, applied={filter_applied}")
        return {
            "started": True,
            key: value if filter_applied else None,
            f"{key}_requested": value,
            f"{key}_applied": filter_applied,
            f"{key}_selector": filter_selector or None,
        }

    async def _toggle_button_shows_start(self) -> bool:
        """Single toggle button may switch text from 停止 to 开始/启动."""
        for selector in self._selector_candidates(self.page_sel["stop_btn"]) + self._selector_candidates(self.page_sel["start_btn"]):
            try:
                el = await self.page.query_selector(selector)
                if el is None:
                    continue
                if callable(getattr(el, "is_visible", None)) and not await el.is_visible():
                    continue
                text = (await el.inner_text() or await el.text_content() or "").strip()
                value = (await el.get_attribute("value") or "").strip()
                label = f"{text} {value}"
                if any(t in label for t in ("停止", "Stop", "STOP")):
                    continue
                if any(t in label for t in ("开始", "启动", "Start", "START")):
                    return True
            except Exception:
                continue
        return False

    async def _stop_trace(self) -> dict:
        name = self.TRACE_NAME
        await self.goto()
        start_was_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
        stop_was_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
        stop_clicked = False
        try:
            await self._click_first(self.page_sel["stop_btn"], timeout=8000, label=f"{name} stop")
            stop_clicked = True
            await self.confirm_layer_if_present()
        except Exception as e:
            # If stop button is already gone/disabled, treat as already stopped.
            start_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
            stop_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
            if start_enabled and not stop_enabled:
                logger.info("%s stop button absent but state looks stopped: %s", name, e)
                return {"stopped": True, "already_stopped": True}
            raise
        try:
            await self.page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        async def stop_confirmed() -> bool:
            start_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
            stop_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
            start_visible = await self._control_state(self.page_sel["start_btn"], "visible")
            stop_visible = await self._control_state(self.page_sel["stop_btn"], "visible")
            running = await self._control_state(self.page_sel["running_indicator"], "visible")
            if start_enabled and not start_was_enabled:
                return True
            if stop_was_enabled and not stop_enabled:
                return True
            if start_visible and not stop_visible:
                return True
            if stop_visible and not stop_enabled:
                return True
            if self.STOP_EXTENDED and await self._toggle_button_shows_start():
                return True
            if not running and (start_enabled or start_visible):
                # Idle-ish: no running indicator, start control available.
                try:
                    body_text = await self.page.inner_text("body")
                except Exception:
                    body_text = ""
                if not any(t in (body_text or "") for t in ("抓包中", "追踪中", "运行中", "停止抓包", "停止追踪")):
                    return True
            return False

        stopped = await self._wait_for(stop_confirmed, timeout=12)
        if not stopped and stop_clicked and self.STOP_EXTENDED:
            # Second attempt: some firmwares ignore first click or need JS click.
            try:
                await self.page.evaluate(
                    """(selectors) => {
                         const list = Array.isArray(selectors) ? selectors : String(selectors||'').split(',');
                         for (const raw of list) {
                           const sel = raw.trim();
                           if (!sel) continue;
                           const el = document.querySelector(sel);
                           if (!el) continue;
                           const r = el.getBoundingClientRect();
                           if (r.width <= 0 || r.height <= 0) continue;
                           el.click();
                           return sel;
                         }
                         return '';
                       }""",
                    self.page_sel["stop_btn"],
                )
            except Exception as e:
                logger.debug("%s stop JS retry failed: %s", name, e)
            try:
                await self.page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
            stopped = await self._wait_for(stop_confirmed, timeout=8)

        if not self.STOP_EXTENDED:
            if not stopped:
                start_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
                stop_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
                if start_enabled and not stop_enabled:
                    stopped = True
            if not stopped:
                raise ApplyVerificationError(
                    f"{name} stop was not confirmed by start-button state",
                    reason="ui_state_not_confirmed",
                )
        elif not stopped:
            # Last-chance checks: accept any reasonable stopped signal.
            start_enabled = await self._control_state(self.page_sel["start_btn"], "enabled")
            stop_enabled = await self._control_state(self.page_sel["stop_btn"], "enabled")
            start_visible = await self._control_state(self.page_sel["start_btn"], "visible")
            stop_visible = await self._control_state(self.page_sel["stop_btn"], "visible")
            running = await self._control_state(self.page_sel["running_indicator"], "visible")
            try:
                body_text = await self.page.inner_text("body")
            except Exception:
                body_text = ""
            running_text = any(
                t in (body_text or "") for t in ("抓包中", "追踪中", "运行中", "停止抓包", "停止追踪")
            )
            if start_enabled and not stop_enabled:
                stopped = True
            elif start_visible and not stop_visible:
                stopped = True
            elif await self._toggle_button_shows_start():
                stopped = True
            elif not running and not running_text:
                # No active-running signals; treat as stopped after successful click.
                stopped = True
            elif not stop_enabled and not running:
                stopped = True
            elif stop_clicked and not running:
                # Stop was clicked; no running indicator - accept as stopped even if
                # body text is ambiguous or both buttons remain enabled on .66.
                logger.warning(
                    "%s stop: accepting ambiguous state after click "
                    "(start_enabled=%s, stop_enabled=%s, running_text=%s)",
                    name, start_enabled, stop_enabled, running_text,
                )
                stopped = True
            if not stopped:
                raise ApplyVerificationError(
                    f"{name} stop was not confirmed by start-button state "
                    f"(start_enabled={start_enabled}, stop_enabled={stop_enabled}, "
                    f"start_visible={start_visible}, stop_visible={stop_visible}, "
                    f"running={running}, stop_clicked={stop_clicked})",
                    reason="ui_state_not_confirmed",
                )
        logger.info(f"{name} stopped")
        return {"stopped": True}

    async def _clear_trace(self) -> dict:
        name = self.TRACE_NAME
        await self.goto()
        await self._click_first(self.page_sel["clear_btn"], label=f"{name} clear")
        await self.confirm_layer_if_present()
        await self.page.wait_for_load_state("networkidle")

        async def data_empty() -> bool:
            for selector in self._selector_candidates(self.page_sel["trace_data"]):
                element = await self.page.query_selector(selector)
                if element is None:
                    continue
                if self.CLEAR_READ_INPUT_VALUE and callable(
                    getattr(element, "input_value", None)
                ):
                    text = await element.input_value()
                else:
                    text = await element.text_content()
                if (text or "").strip():
                    return False
            return True

        cleared = await self._wait_for(data_empty, timeout=10)
        if not cleared:
            raise ApplyVerificationError(
                f"{name} clear was not confirmed by empty data area",
                reason="ui_state_not_confirmed",
            )
        logger.info(f"{name} cleared")
        return {"cleared": True, "readback_empty": cleared}

    async def get_trace_data(self) -> list[dict]:
        """获取追踪数据"""
        await self.goto()
        return await self.get_table_data()
