"""LayUI 表单组件封装"""
import logging

from app.web.exceptions import ElementNotFoundError

logger = logging.getLogger(__name__)


class LayForm:
    """LayUI 表单组件封装"""

    def __init__(self, page, common_selectors: dict):
        self.page = page
        self.sel = common_selectors

    async def _fill(self, selector: str, value: str, timeout: int, label: str) -> None:
        """填写字段并触发 input/change 事件让 LayUI 更新内部状态。"""
        try:
            await self.page.wait_for_selector(selector, timeout=timeout)
            await self.page.fill(selector, str(value))
            await self.page.dispatch_event(selector, "input")
            await self.page.dispatch_event(selector, "change")
        except Exception as e:
            raise ElementNotFoundError(selector, label) from e

    async def fill_input(self, name: str, value: str, timeout: int = 10000) -> None:
        """填写普通 input，并触发 input/change 事件让 LayUI 更新内部状态"""
        await self._fill(f"input[name='{name}']", value, timeout, f"fill_input {name}")

    async def fill_textarea(self, name: str, value: str, timeout: int = 10000) -> None:
        """填写 textarea"""
        await self._fill(f"textarea[name='{name}']", value, timeout, f"fill_textarea {name}")

    async def select_dropdown(self, name: str, value: str) -> None:
        """LayUI 下拉：点击 .layui-form-select 触发 → 点击 dd[lay-value]"""
        # Skip if already selected (real Playwright page)
        if hasattr(self.page, "evaluate"):
            try:
                current = await self.page.evaluate(
                    "(name) => { const s = document.querySelector(`select[name='${name}']`); return s ? s.value : null; }",
                    name,
                )
                if current is not None and str(current) == str(value):
                    return
            except Exception:
                pass

        trigger_sel = (
            f"select[name='{name}'] + .layui-form-select, "
            f"input[name='{name}'] + .layui-form-select, "
            f".layui-form-select:has(select[name='{name}']), "
            f".layui-form-select:has(input[name='{name}'])"
        )

        # Real Playwright locator path (handles sibling wrapper / scoped options)
        if hasattr(self.page, "locator"):
            trigger = self.page.locator(trigger_sel).first
            try:
                await trigger.wait_for(state="visible", timeout=10000)
                await trigger.click(timeout=10000)
            except Exception as e:
                raise ElementNotFoundError(
                    f"layui-form-select for {name}",
                    f"select_dropdown trigger {name}",
                ) from e

            option = trigger.locator(f"dl dd[lay-value='{value}']").first
            try:
                await option.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            try:
                await option.click(timeout=5000)
            except Exception as e:
                raise ElementNotFoundError(
                    f"dd[lay-value='{value}'] for {name}",
                    f"select_dropdown option {name}",
                ) from e
            return

        # Fallback for lightweight test doubles
        await self.page.click(trigger_sel)
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(300)
        await self.page.click(f"dd[lay-value='{value}']")

    async def _checkbox(self, name: str, label: str):
        selector = f"input[name='{name}'][type='checkbox']"
        try:
            return selector, await self.page.wait_for_selector(selector, timeout=5000)
        except Exception as e:
            raise ElementNotFoundError(selector, label) from e

    async def toggle_switch(self, name: str, on: bool = True) -> None:
        """切换 LayUI switch（input[type=checkbox] 父级 .layui-form-switch）"""
        _, checkbox = await self._checkbox(name, "toggle_switch")
        if await checkbox.is_checked() != on:
            # LayUI switch 是点击其父 .layui-form-switch
            switch = f".layui-form-switch:has(input[name='{name}'])"
            try:
                await self.page.click(switch, timeout=5000)
            except Exception as e:
                raise ElementNotFoundError(switch, "toggle_switch click") from e

    async def check_checkbox(self, name: str, checked: bool = True) -> None:
        """勾选/取消 checkbox"""
        _, cb = await self._checkbox(name, "check_checkbox")
        if await cb.is_checked() != checked:
            await cb.click()

    async def fill_form(self, fields: dict) -> None:
        """
        批量填写表单
        fields 三种 spec 形式：
            {"phoneNumber": "633000"}                       # 普通 input
            {"phoneNumber": {"input": "633000"}}            # 显式 input
            {"userType": {"select": "FXS"}}                 # 下拉框
            {"state": {"switch": True}}                     # 开关
            {"remark": {"textarea": "xxx"}}                 # 文本域
            {"agree": {"checkbox": True}}                   # 复选框
        """
        for name, spec in fields.items():
            if isinstance(spec, dict):
                if "select" in spec:
                    await self.select_dropdown(name, str(spec["select"]))
                elif "switch" in spec:
                    await self.toggle_switch(name, bool(spec["switch"]))
                elif "checkbox" in spec:
                    await self.check_checkbox(name, bool(spec["checkbox"]))
                elif "textarea" in spec:
                    await self.fill_textarea(name, str(spec["textarea"]))
                elif "input" in spec:
                    await self.fill_input(name, str(spec["input"]))
                else:
                    # 兜底：取第一个值作为 input
                    first_val = next(iter(spec.values()))
                    await self.fill_input(name, str(first_val))
            else:
                await self.fill_input(name, str(spec))
