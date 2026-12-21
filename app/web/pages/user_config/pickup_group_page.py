"""代答群页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层（标题「信息」）字段：name / description
  （旧实现的 pickupGroupName 不存在）；确认按钮「确定」。
- 成员选择在弹层内 layTransfer 转移框——逐个通过左侧搜索定位并勾选
  （best-effort，找不到成员时记 warning 不中断）。
- 行内锚点：edit / memberSelection / delete。
- 页面无「筛选」按钮——query() 不点击任何按钮直接读表。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class PickupGroupPage(PBXPageBase):
    """代答群页（用户配置 → 代答群）"""

    PAGE_URL = "/pbx/views/userConfig/callPickupGroupConfig"
    PAGE_NAME = "代答群"
    MENU_PATH = ["用户配置", "代接群配置"]

    SELECTOR_PATH = ("user_config", "pickup_group")

    async def add(self, name: str, description: str = "",
                  members: list | None = None) -> dict:
        """添加代答群

        Args:
            name: 代答群名称。
            description: 描述。
            members: 成员号码列表（弹层 layTransfer 内 best-effort 勾选）。
        """
        await self.goto()
        if not await self._click_add_button_js():
            raise ElementNotFoundError("添加", "pickup group add button not found")
        await self.page.wait_for_timeout(1200)
        await self.page.evaluate(
            """([nm, desc]) => {
                 const lay = document.querySelector(".layui-layer") || document;
                 const set = (sel, val) => {
                   const el = lay.querySelector(sel);
                   if (el) {
                     el.value = val;
                     el.dispatchEvent(new Event("input", { bubbles: true }));
                     el.dispatchEvent(new Event("change", { bubbles: true }));
                   }
                 };
                 set("input[name='name']", nm);
                 set("input[name='description']", desc);
               }""",
            [name, description or ""],
        )
        selected = 0
        for member in members or []:
            try:
                await self.page.click(
                    ".layui-layer .layui-table-body tr:has-text("
                    f"'{member}') input[type='checkbox']",
                    timeout=3000,
                )
                selected += 1
            except Exception:
                logger.warning(f"Member not found in pickup group dialog: {member}")
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.query()
        row_present = any(name in str(row) for row in rows)
        added = ("成功" in (message or "")) or (row_present and "失败" not in (message or ""))
        logger.info(f"Pickup group added: {name}, members_selected={selected}, message={message}")
        return {"name": name, "members": members,
                "members_selected": selected, "added": added, "message": message}

    async def delete(self, name: str) -> dict:
        """删除指定代答群（按 lay-event 匹配行文本）"""
        await self.goto()
        if not await self._click_delete_link(name):
            raise ElementNotFoundError(name, "pickup group row not found")
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.query()
        gone = not any(name in str(row) for row in rows)
        logger.info(f"Pickup group deleted: {name}, gone={gone}")
        return {"name": name, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询代答群；页面无筛选按钮，直接读表"""
        return await self._query_table(via_menu=True)

    async def delete_all(self) -> dict:
        """删除所有代答群（清理场景）"""
        return await self._delete_all_rows(link_selector="tbody a[lay-event='delete']")
