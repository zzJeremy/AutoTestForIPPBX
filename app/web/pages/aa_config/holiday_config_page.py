"""假期配置页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层字段 holidayName / startDate / endDate 与旧实现一致；
  但 startDate/endDate 是 laydate 日期控件（readonly），fill 直接填入会被
  浏览器拒绝或 layui 不感知——统一用 JS 赋值 + change 事件。
- 行内锚点：edit / delete（删除）。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class HolidayConfigPage(PBXPageBase):
    """假期配置页（AA配置 → 假期配置）"""

    PAGE_URL = "/pbx/views/aaConfig/holidayConfig"
    PAGE_NAME = "假期配置"
    MENU_PATH = ["AA配置", "假期配置"]

    SELECTOR_PATH = ("aa_config", "holiday")

    async def add(self, name: str, start_date: str, end_date: str) -> dict:
        """添加假期

        Args:
            name: 假期名称
            start_date: 开始日期（如 "2026-01-01"）
            end_date: 结束日期（如 "2026-01-03"）
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.page.wait_for_timeout(1000)
        await self.page.evaluate(
            """([nm, sd, ed]) => {
                 const lay = document.querySelector(".layui-layer") || document;
                 const set = (sel, val) => {
                   const el = lay.querySelector(sel);
                   if (!el) throw new Error("field missing: " + sel);
                   el.value = val;
                   el.dispatchEvent(new Event("input", { bubbles: true }));
                   el.dispatchEvent(new Event("change", { bubbles: true }));
                 };
                 set("input[name='holidayName']", nm);
                 set("input[name='startDate']", sd);
                 set("input[name='endDate']", ed);
               }""",
            [name, start_date, end_date],
        )
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.get_table_data()
        row_present = any(name in str(row) for row in rows)
        added = ("成功" in (message or "")) or (row_present and "失败" not in (message or ""))
        logger.info(f"Holiday add: {name} ({start_date} ~ {end_date}), message={message}")
        return {"name": name, "start_date": start_date, "end_date": end_date,
                "added": added, "message": message}

    async def delete(self, name: str) -> dict:
        """删除指定假期（按行文本匹配删除锚点）"""
        await self.goto()
        if not await self._click_delete_link(name):
            raise ElementNotFoundError(name, "holiday row not found")
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.get_table_data()
        gone = not any(name in str(row) for row in rows)
        logger.info(f"Holiday deleted: {name}, gone={gone}")
        return {"name": name, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询所有假期"""
        return await self._query_table(via_menu=True, wait_before_read=True)

    async def delete_all(self) -> dict:
        """删除所有假期（清理场景）"""
        return await self._delete_all_rows(link_selector="tbody a[lay-event='delete']")
