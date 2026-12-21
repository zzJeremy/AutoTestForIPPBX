"""路由配置页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层（标题「添加」）字段：routeName / callerRule / dialRule /
  gatewayId[0..2]（select，*:禁用）+ timeLimit[n] + callerTransform[n] +
  calleeTransform[n] + weightType + forwardCaller；确认按钮「确定」。
  旧实现的 prefix / trunkId / priority 字段不存在。
- 页面筛选条：routeName / callerRule / dialRule + 「筛选」按钮。
- 行内锚点：edit / delete（删除）。
"""
import asyncio
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class RouteConfigPage(PBXPageBase):
    """路由配置页（路由配置 → 路由）"""

    PAGE_URL = "/pbx/views/routeConfig/routeConfig"
    PAGE_NAME = "路由配置"
    MENU_PATH = ["路由配置", "路由配置"]

    SELECTOR_PATH = ("route_config", "route")

    async def add(
        self,
        name: str,
        caller_rule: str = "",
        dial_rule: str = "",
        gateway: str = "",
        time_limit: str = "",
        caller_transform: str = "",
        callee_transform: str = "",
    ) -> dict:
        """添加路由

        Args:
            name: 路由名称。
            caller_rule: 主叫规则。
            dial_rule: 拨号规则。
            gateway: 第一出局网关（gatewayId[0] 的 option value，
                如 "0"=内部网关、"1"/"3"/"4"=对应局向网关；空=不设置）。
            time_limit: 路由1限时（分钟）。
            caller_transform: 主叫变换1。
            callee_transform: 被叫变换1。
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.page.wait_for_timeout(1000)
        # 文本字段 JS 赋值 + 事件（部分字段可能被 layui 包裹）
        await self.page.evaluate(
            """(fields) => {
                 const lay = document.querySelector(".layui-layer") || document;
                 for (const [sel, val] of fields) {
                   if (val === "" || val == null) continue;
                   const el = lay.querySelector(sel);
                   if (!el) continue;
                   el.value = val;
                   el.dispatchEvent(new Event("input", { bubbles: true }));
                   el.dispatchEvent(new Event("change", { bubbles: true }));
                 }
               }""",
            [
                ["input[name='routeName']", name],
                ["input[name='callerRule']", caller_rule],
                ["input[name='dialRule']", dial_rule],
                ["input[name='timeLimit[0]']", time_limit],
                ["input[name='callerTransform[0]']", caller_transform],
                ["input[name='calleeTransform[0]']", callee_transform],
            ],
        )
        if gateway:
            await self.page.evaluate(
                """(gw) => { const s = document.querySelector(".layui-layer select[name='gatewayId[0]']");
                     if (!s) throw new Error("gatewayId[0] select missing");
                     s.value = gw;
                     s.dispatchEvent(new Event("change", { bubbles: true })); }""",
                str(gateway),
            )
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        await self.query(name)
        readback = await self._wait_table_row(name, present=True)
        row_present = readback["found"]
        added = row_present and readback["confirmed"] and "失败" not in (message or "")
        logger.info(f"Route add: {name}, message={message}, row_present={row_present}")
        return {
            "name": name,
            "added": added,
            "message": message,
            "row_present": row_present,
            "readback": readback,
        }

    async def delete(self, name: str) -> dict:
        """先按名称筛选，再定位行删除；以筛选后的表格回读确认消失。"""
        await self.query(name)
        target = name
        if not await self.click_row_action(target, "删除"):
            # Fallback: locate by relaxed match in visible rows (firmware may render
            # whitespace/case differently, or query filter may be flaky).
            try:
                rows = await asyncio.wait_for(self.get_table_data(max_pages=20), timeout=10)
            except Exception:
                rows = []
            candidates = []
            expected = str(name).strip().lower()
            for row in rows:
                for value in row.values():
                    cell = str(value).strip()
                    if not cell:
                        continue
                    low = cell.lower()
                    if low == expected or expected in low or low in expected:
                        candidates.append(cell)
            # Prefer exact case-insensitive match, then first contains.
            target = next((c for c in candidates if c.lower() == expected), None)
            if target is None and candidates:
                target = candidates[0]
            if not target or not await self.click_row_action(target, "删除"):
                # Last resort: reload full list and try again.
                await self.goto(via_menu=False)
                try:
                    rows = await asyncio.wait_for(self.get_table_data(max_pages=20), timeout=10)
                except Exception:
                    rows = []
                for row in rows:
                    for value in row.values():
                        cell = str(value).strip()
                        if cell and str(name).strip().lower() == cell.lower():
                            target = cell
                            break
                    if target and str(target).strip().lower() == str(name).strip().lower():
                        break
                if not target or not await self.click_row_action(target, "删除"):
                    await self.goto(via_menu=False)
                    try:
                        all_rows = await asyncio.wait_for(self.get_table_data(), timeout=15)
                    except Exception:
                        all_rows = []
                    expected = str(name).strip().lower()
                    still_present = any(
                        expected == str(v).strip().lower() or expected in str(v).strip().lower()
                        for r in all_rows
                        for v in r.values()
                    )
                    if not still_present:
                        logger.warning("Route %s not found in full table; treating as already deleted", name)
                        return {"name": name, "deleted": True, "not_found": True, "readback": {"found": False, "row": None, "confirmed": True}}
                    raise ElementNotFoundError(name, "route row not found")
        await self._confirm_delete_dialog()
        await self.query(name)
        readback = await self._wait_table_row(name, present=False)
        if not readback["confirmed"] and target != name:
            readback = await self._wait_table_row(target, present=False)
        gone = readback["confirmed"] and not readback["found"]
        if not gone:
            await self.goto(via_menu=False)
            try:
                all_rows = await asyncio.wait_for(self.get_table_data(), timeout=15)
            except Exception:
                all_rows = []
            expected = str(name).strip().lower()
            still_present = any(
                expected == str(v).strip().lower()
                for r in all_rows
                for v in r.values()
            )
            gone = not still_present
            readback = {"found": still_present, "row": None, "confirmed": True, "recheck": "full_table"}
        logger.info(f"Route deleted: {name}, target={target}, gone={gone}")
        return {"name": name, "deleted": gone, "readback": readback, "target": target}

    async def query(self, name: str = "") -> list[dict]:
        """查询路由；name 为空时返回全部（不点筛选，避免空筛选清结果）"""
        await self.goto(via_menu=False)
        if name:
            try:
                await self._fill_first(
                    self.page_sel.get("query_input", "input[name='routeName']"),
                    name,
                    label="route query",
                    timeout=5000,
                )
                await self._click_first(self.page_sel["query_btn"], label="route query button", timeout=5000)
                await self.page.wait_for_timeout(500)
            except Exception as e:
                logger.warning("Route query filter failed: %s", e)
        try:
            return await asyncio.wait_for(self.get_table_data(max_pages=20), timeout=15)
        except Exception as e:
            logger.warning("Route query table read bounded out: %s", e)
            return []

    async def delete_all(self) -> dict:
        """逐行删除并仅在回读确认后计数（清理场景）。"""
        return await self._delete_all_rows_via_delete()
