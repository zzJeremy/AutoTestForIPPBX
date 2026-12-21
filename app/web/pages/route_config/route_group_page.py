"""路由组页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层（标题「添加」）字段：groupName（旧实现的 routeGroupName 不存在）；
  确认按钮「确定」。组内路由在弹层表格中勾选（layTableCheckbox）。
- 页面筛选条：searchName / searchCaller / searchRule + 「筛选」按钮。
- 行内锚点：detail / edit / delete / copyGroup（lay-event，删除为图标无文本）。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class RouteGroupPage(PBXPageBase):
    """路由组页（路由配置 → 路由组）"""

    PAGE_URL = "/pbx/views/routeConfig/routeGroupConfig"
    PAGE_NAME = "路由组"
    MENU_PATH = ["路由配置", "路由组配置"]

    SELECTOR_PATH = ("route_config", "route_group")

    async def add(self, name: str, routes: list | None = None) -> dict:
        """添加路由组

        Args:
            name: 路由组名称。
            routes: 包含的路由名称列表（在弹层表格勾选；空则不勾选）。
        """
        await self.goto()
        await self._click_first(self.page_sel["add_btn"], label="route group add")
        await self.page.wait_for_timeout(1500)
        # 路由组名字段：groupName（试多种选择器，兼容不同固件/layui版本）
        name_selectors = [
            ".layui-layer input[name='groupName']",
            ".layui-layer-content input[name='groupName']",
            "input[name='groupName']",
            "input[name='routeGroupName']",
            ".layui-layer input[placeholder*='名称']",
            ".layui-layer input[placeholder*='路由组']",
            ".layui-layer .layui-form-item:first-child input[type='text']",
            ".layui-layer input[type='text']",
        ]
        name_filled = False
        for sel in name_selectors:
            try:
                filled = await self._fill_first(sel, name, label="route group name", timeout=1200)
                if filled:
                    name_filled = True
                    break
            except Exception:
                continue
        if not name_filled:
            # JS fallback: fill first visible text input in layui-layer
            try:
                name_filled = await self.page.evaluate(
                    """(val) => {
                         const layer = document.querySelector('.layui-layer-content, .layui-layer');
                         if (!layer) return false;
                         const inputs = [...layer.querySelectorAll('input[type="text"], input:not([type])')];
                         for (const el of inputs) {
                           const r = el.getBoundingClientRect();
                           const style = window.getComputedStyle(el);
                           if (r.width <= 0 || r.height <= 0) continue;
                           if (style.visibility === 'hidden' || style.display === 'none') continue;
                           if (el.disabled || el.readOnly) continue;
                           el.focus();
                           el.value = val;
                           el.dispatchEvent(new Event('input', {bubbles:true}));
                           el.dispatchEvent(new Event('change', {bubbles:true}));
                           return true;
                         }
                         return false;
                       }""",
                    name,
                )
            except Exception as e:
                logger.warning("Route group name JS fallback failed: %s", e)
                name_filled = False
        if not name_filled:
            raise ElementNotFoundError(
                ", ".join(name_selectors), "route group name field"
            )
        selected = 0
        for route in routes or []:
            try:
                await self.page.click(
                    ".layui-layer .layui-table-body tr:has-text("
                    f"'{route}') input[type='checkbox'][lay-skin='primary'], "
                    f".layui-layer .layui-table-body tr:has-text('{route}') input[type='checkbox']",
                    timeout=3000,
                )
                selected += 1
            except Exception:
                logger.warning(f"Route not found in group dialog: {route}")
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        await self.query(name)
        readback = await self._wait_table_row(name, present=True)
        added = readback["found"] and readback["confirmed"] and "失败" not in (message or "")
        logger.info(f"Route group add: {name}, selected_routes={selected}, message={message}")
        return {
            "name": name,
            "routes": routes,
            "routes_selected": selected,
            "added": added,
            "message": message,
            "readback": readback,
        }

    async def delete(self, name: str) -> dict:
        """先按名称筛选，再定位 icon-only 删除入口并回读确认。"""
        await self.query(name)
        if not await self.click_row_action(name, "删除"):
            raise ElementNotFoundError(name, "route group row not found")
        await self._confirm_delete_dialog()
        await self.query(name)
        readback = await self._wait_table_row(name, present=False)
        gone = readback["confirmed"] and not readback["found"]
        logger.info(f"Route group deleted: {name}, gone={gone}")
        return {"name": name, "deleted": gone, "readback": readback}

    async def query(self, name: str = "") -> list[dict]:
        """按名称筛选；空筛选会清空结果，因此空参数时直接读表。"""
        await self.goto(via_menu=False)
        if name:
            await self._fill_first(
                self.page_sel["query_input"], name, label="route group query"
            )
            await self._click_first(
                self.page_sel["query_btn"], label="route group query button"
            )
            await self.page.wait_for_timeout(1000)
        return await self.get_table_data()

    async def delete_all(self) -> dict:
        """逐行删除并仅在回读确认后计数（清理场景）。"""
        return await self._delete_all_rows_via_delete()
