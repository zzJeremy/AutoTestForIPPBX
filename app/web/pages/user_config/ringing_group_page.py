"""振铃组页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层（标题「信息」）字段：name / groupNumber / numIdText
  （旧实现的 ringingGroupName / strategy 字段不存在）；按钮
  「选择连选引示号」「确定」。
- 成员/策略等配置在弹层内表格与页面级字段（ringingType radio 等），
  简单添加只填弹层三字段；strategy 参数保留兼容但仅记录日志。
- 行内锚点：页面无 lay-events（振铃组行操作图标无 lay-event 属性）——
  删除按行内含"删除"文本/标题的锚点匹配。
- 页面无「筛选」按钮——query() 不点击任何按钮直接读表。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

_DELETE_TEXT_PATTERN = "删除|刪除"


class RingingGroupPage(PBXPageBase):
    """振铃组页（用户配置 → 振铃组）"""

    PAGE_URL = "/pbx/views/userConfig/callRingingGroupConfig"
    PAGE_NAME = "振铃组"
    MENU_PATH = ["用户配置", "振铃组"]

    SELECTOR_PATH = ("user_config", "ringing_group")

    async def add(self, name: str, group_number: str = "",
                  num_id_text: str = "", members: list | None = None,
                  strategy: str = "") -> dict:
        """添加振铃组

        Args:
            name: 振铃组名称。
            group_number: 组号码。
            num_id_text: 内部识别文本（实机字段）。
            members: 成员列表（真实弹层无成员勾选，仅记录）。
            strategy: 振铃策略（真实弹层无此字段，仅记录日志）。
        """
        if members:
            logger.info(f"Ringing group members noted (no dialog field): {members}")
        if strategy:
            logger.info(f"Ringing group strategy noted (no dialog field): {strategy}")
        await self.goto()
        if not await self._click_add_button_js():
            raise ElementNotFoundError("添加", "ringing group add button not found")
        await self.page.wait_for_timeout(1200)
        await self.page.evaluate(
            """([nm, gn, nid]) => {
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
                 set("input[name='groupNumber']", gn);
                 set("input[name='numIdText']", nid);
               }""",
            [name, group_number or "", num_id_text or ""],
        )
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.query()
        row_present = any(name in str(row) for row in rows)
        added = ("成功" in (message or "")) or (row_present and "失败" not in (message or ""))
        logger.info(f"Ringing group added: {name}, message={message}")
        return {"name": name, "group_number": group_number,
                "added": added, "message": message}

    async def delete(self, name: str) -> dict:
        """删除指定振铃组（行锚点无 lay-event，按文本/标题匹配含"删除"的锚点）"""
        await self.goto()
        if not await self._click_delete_link(
            name, link_selector="tbody a", text_pattern=_DELETE_TEXT_PATTERN
        ):
            raise ElementNotFoundError(name, "ringing group row not found")
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.query()
        gone = not any(name in str(row) for row in rows)
        logger.info(f"Ringing group deleted: {name}, gone={gone}")
        return {"name": name, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询振铃组；页面无筛选按钮，直接读表"""
        return await self._query_table(via_menu=True)

    async def delete_all(self) -> dict:
        """删除所有振铃组（清理场景）"""
        return await self._delete_all_rows(
            link_selector="tbody a", text_pattern=_DELETE_TEXT_PATTERN
        )
