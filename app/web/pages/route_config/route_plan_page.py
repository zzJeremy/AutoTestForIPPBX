"""路由计划页面对象

2026-11-26 按真实设备 DOM 校准：
- 两步弹层：第一步（标题「信息」）仅 ``name`` + 「确定」；
  确认后出现第二步详情弹层：routeGroup select / dateType radio /
  startDate / startWeekday / startTime / endDate / endWeekday / endTime。
- 旧实现的 routePlanName 字段与"勾选路由组行"都不存在。
- 页面无「筛选」按钮——query() 不点击任何按钮直接读表。
- 行内锚点：edit / delete（lay-event）。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class RoutePlanPage(PBXPageBase):
    """路由计划页（路由配置 → 路由计划）"""

    PAGE_URL = "/pbx/views/routeConfig/routePlanConfig"
    PAGE_NAME = "路由计划"
    MENU_PATH = ["路由配置", "路由计划配置"]

    SELECTOR_PATH = ("route_config", "route_plan")

    async def add(
        self,
        name: str,
        route_group: str = "",
        date_type: str = "",
        start_date: str = "",
        start_weekday: str = "",
        start_time: str = "",
        end_date: str = "",
        end_weekday: str = "",
        end_time: str = "",
    ) -> dict:
        """添加路由计划（两步弹层）

        Args:
            name: 路由计划名称。
            route_group: 第二步 routeGroup select 的 value（如 "1"=出局路由组
                "2"=入局路由组；留空则不设置）。
            date_type: dateType radio 的 value（留空不设置）。
            start_date/start_weekday/start_time/end_date/end_weekday/end_time:
                第二步对应字段（留空不设置）。
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.page.wait_for_timeout(1200)
        await self.page.fill(".layui-layer input[name='name']", name)
        # 第一步确认
        await self.submit_dialog_confirm()
        await self.page.wait_for_timeout(2000)
        # 第二步详情弹层（若出现）
        detail_done = await self.page.evaluate(
            """([rg, dt, sd, sw, st, ed, ew, et]) => {
                 const lay = document.querySelector(".layui-layer");
                 if (!lay) return false;
                 const set = (sel, val) => {
                   if (val === "" || val == null) return;
                   const el = lay.querySelector(sel);
                   if (el) {
                     el.value = val;
                     el.dispatchEvent(new Event("input", { bubbles: true }));
                     el.dispatchEvent(new Event("change", { bubbles: true }));
                   }
                 };
                 set("select[name='routeGroup']", rg);
                 if (dt) {
                   const r = lay.querySelector(
                     `input[name='dateType'][value='${dt}']`);
                   if (r) { r.checked = true; r.click(); }
                 }
                 set("input[name='startDate']", sd);
                 set("input[name='startWeekday']", sw);
                 set("input[name='startTime']", st);
                 set("input[name='endDate']", ed);
                 set("input[name='endWeekday']", ew);
                 set("input[name='endTime']", et);
                 const btn = [...lay.querySelectorAll(".layui-btn, button")]
                   .find((b) => /确定/.test((b.innerText || "").trim()));
                 if (btn) { btn.click(); return true; }
                 return false;
               }""",
            [route_group, date_type, start_date, start_weekday,
             start_time, end_date, end_weekday, end_time],
        )
        if detail_done:
            await self.page.wait_for_load_state("networkidle")
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.query()
        row_present = any(name in str(row) for row in rows)
        added = row_present and "失败" not in (message or "")
        if not added:
            logger.warning(f"Route plan add may have failed: {message}")
        else:
            logger.info(f"Route plan added: {name}, detail_step={detail_done}, message={message}")
        return {"name": name, "added": added, "message": message,
                "detail_step": detail_done}

    async def delete(self, name: str) -> dict:
        """删除指定路由计划（按行文本匹配删除锚点）"""
        await self.goto()
        if not await self._click_delete_link(name):
            raise ElementNotFoundError(name, "route plan row not found")
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.query()
        gone = not any(name in str(row) for row in rows)
        logger.info(f"Route plan deleted: {name}, gone={gone}")
        return {"name": name, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询路由计划；页面无筛选按钮，直接读表"""
        return await self._query_table(via_menu=True)

    async def delete_all(self) -> dict:
        """删除所有路由计划（清理场景）"""
        return await self._delete_all_rows(
            link_selector="tbody a[lay-event='delete']"
        )
