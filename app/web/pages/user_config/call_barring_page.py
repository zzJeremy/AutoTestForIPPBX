"""呼出限制页面对象

2026-11-26 按真实设备 DOM 校准：
- 弹层（标题「信息」）字段：numPrefix / numLevel（select，1/2/3，
  请选择号码级别）——旧实现的 prefix / description 字段不存在。
- 页面有两个区块（各含 添加/导入/导出/应用/清空所有数据），第一个
  「添加」按钮即第一区块。
- 行内锚点无 lay-event（实机 LAYEVENTS 为空）——删除按行内含"删除"
  文本/标题的锚点匹配（best-effort，找不到时返回 deleted=False 不抛）。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# 无 lay-event 的页面：按锚点文本/标题过滤删除入口。
_DELETE_TEXT_PATTERN = "删除|刪除"


class CallBarringPage(PBXPageBase):
    """呼出限制页（用户配置 → 呼出限制）"""

    PAGE_URL = "/pbx/views/userConfig/callBarring"
    PAGE_NAME = "呼出限制"
    MENU_PATH = ["用户配置", "呼出限制"]

    SELECTOR_PATH = ("user_config", "call_barring")

    async def add(self, prefix: str, level: str = "1") -> dict:
        """添加呼出限制

        Args:
            prefix: 限制号码前缀（实机字段 numPrefix）。
            level: 号码级别（"1"/"2"/"3"）。
        """
        await self.goto()
        if not await self._click_add_button_js():
            raise ElementNotFoundError("添加", "call barring add button not found")
        await self.page.wait_for_timeout(1200)
        await self.page.evaluate(
            """([pf, lv]) => {
                 const lay = document.querySelector(".layui-layer") || document;
                 const pfEl = lay.querySelector("input[name='numPrefix']");
                 if (!pfEl) throw new Error("numPrefix field missing");
                 pfEl.value = pf;
                 pfEl.dispatchEvent(new Event("input", { bubbles: true }));
                 pfEl.dispatchEvent(new Event("change", { bubbles: true }));
                 const lvEl = lay.querySelector("select[name='numLevel']");
                 if (lvEl && lv) {
                   lvEl.value = lv;
                   lvEl.dispatchEvent(new Event("change", { bubbles: true }));
                 }
               }""",
            [prefix, str(level)],
        )
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.query()
        row_present = any(prefix in str(row) for row in rows)
        added = ("成功" in (message or "")) or (row_present and "失败" not in (message or ""))
        logger.info(f"Call barring added: prefix={prefix}, level={level}, message={message}")
        return {"prefix": prefix, "level": level, "added": added, "message": message}

    async def delete(self, prefix: str) -> dict:
        """删除指定前缀的呼出限制（行锚点无 lay-event，best-effort）"""
        await self.goto()
        clicked = await self._click_delete_link(
            prefix, link_selector="tbody a", text_pattern=_DELETE_TEXT_PATTERN
        )
        if not clicked:
            logger.warning(f"Call barring row not found for delete: {prefix}")
            return {"prefix": prefix, "deleted": False, "reason": "notfound"}
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.query()
        gone = not any(prefix in str(row) for row in rows)
        logger.info(f"Call barring deleted: {prefix}, gone={gone}")
        return {"prefix": prefix, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询呼出限制（两区块表格）"""
        return await self._query_table(via_menu=True)

    async def delete_all(self) -> dict:
        """删除所有呼出限制条目（清理场景）"""
        return await self._delete_all_rows(
            link_selector="tbody a", text_pattern=_DELETE_TEXT_PATTERN
        )
