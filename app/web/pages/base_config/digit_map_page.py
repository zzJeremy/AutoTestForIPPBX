"""数图配置页面对象

2026-11-26 按真实设备 DOM 校准：
- 添加按钮文本为「添加规则」（旧实现的"添加数图"不存在）。
- 弹层仅有 ``rules`` 输入框与 ``id`` 隐藏域，无名称字段；确认按钮「确定」。
"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class DigitMapPage(PBXPageBase):
    """数图配置页（基本配置 → 数图配置）"""

    PAGE_URL = "/pbx/views/baseConfig/callDigitMap"
    PAGE_NAME = "数图配置"
    MENU_PATH = ["基本配置", "数图"]

    SELECTOR_PATH = ("base_config", "digit_map")

    async def add_rule(self, rule: str, name: str = "") -> dict:
        """添加数图规则

        Args:
            rule: 数图规则串。
            name: 兼容旧签名保留；真实弹层无名称字段，仅记录日志。
        """
        if name:
            logger.info(f"Digit map rule name kept for records only: {name}")
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.page.fill(".layui-layer input[name='rules']", rule)
        await self.submit_dialog_confirm()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(1200)
        message = await self.read_layer_msg()
        rows = await self.get_table_data()
        row_present = any(rule in str(row) for row in rows)
        added = ("成功" in (message or "")) or (row_present and "失败" not in (message or ""))
        logger.info(f"Digit map rule add: rule={rule}, message={message}, row_present={row_present}")
        return {"rule": rule, "added": added, "message": message, "row_present": row_present}

    async def delete_rule(self, rule: str) -> dict:
        """删除指定数图规则（按行文本匹配，先过滤删除锚点再点行）"""
        await self.goto()
        if not await self._click_delete_link(rule):
            raise ElementNotFoundError(rule, "digit map rule row not found")
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        rows = await self.get_table_data()
        gone = not any(rule in str(row) for row in rows)
        logger.info(f"Digit map rule deleted: {rule}, gone={gone}")
        return {"rule": rule, "deleted": gone}

    async def query(self) -> list[dict]:
        """查询数图规则列表"""
        return await self._query_table(via_menu=True)

    async def delete_all(self) -> dict:
        """删除所有数图规则"""
        return await self._delete_all_rows(link_selector="tbody a[lay-event='delete']")
