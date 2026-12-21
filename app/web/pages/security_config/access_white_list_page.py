"""访问白名单页面对象"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.layui.lay_form import LayForm
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class AccessWhiteListPage(PBXPageBase):
    """访问白名单页（安全配置 → 访问白名单）"""

    PAGE_URL = "/pbx/views/securityConfig/sysAccessWhiteList"
    PAGE_NAME = "访问白名单"
    MENU_PATH = ["安全配置", "访问白名单"]

    SELECTOR_PATH = ("security_config", "access_white_list")

    async def add(self, ip_start: str, ip_end: str | None = None) -> dict:
        """添加白名单IP段

        2026-11-26 实机校准：弹层字段为 ipStart/ipEnd（旧实现的
        ipAddress 不存在）。只填起始地址时结束地址默认与之相同。

        Warning:
            白名单写操作可能锁定管理访问，只对测试环境使用。
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])

        # 填写表单（ipEnd 留空默认与 ipStart 相同）
        form = LayForm(self.page, self.common_sel)
        await form.fill_input("ipStart", ip_start)
        await form.fill_input("ipEnd", ip_end or ip_start)

        await self._save_layer()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(800)
        readback = await self._read_row(ip_start)
        logger.info("Whitelist IP add readback: ip=%s, found=%s", ip_start, readback["found"])
        return {"ip_start": ip_start, "ip_end": ip_end or ip_start,
                "added": readback["found"], "readback": readback}

    async def _read_row(self, ip: str) -> dict:
        rows = await self.query()
        row = self._find_table_row(rows, ip)
        return {"ip": ip, "found": row is not None, "row": row}

    async def _read_enabled(self) -> bool:
        selector = self.page_sel.get("enable_switch")
        if not selector:
            raise ElementNotFoundError(
                "enable_switch", "access whitelist selector not loaded"
            )
        element = await self.page.query_selector(selector)
        if element is None:
            raise ElementNotFoundError(selector, "access whitelist enable switch")
        return await element.is_checked()

    async def readback(self, ip: str | None = None) -> dict:
        """重新读取白名单记录与全局开关状态。"""
        row = (
            await self._read_row(ip)
            if ip is not None
            else {"ip": None, "found": None, "row": None}
        )
        return {**row, "enabled": await self._read_enabled()}

    async def delete(self, ip: str) -> dict:
        """删除指定白名单IP"""
        await self._click_row_action_confirmed(ip, "删除")
        readback = await self._read_row(ip)
        logger.info(
            "Whitelist IP delete readback: ip=%s, found=%s", ip, readback["found"]
        )
        return {
            "ip": ip,
            "deleted": not readback["found"],
            "readback": readback,
        }

    async def enable(self) -> dict:
        """启用白名单"""
        await self.goto()
        form = LayForm(self.page, self.common_sel)
        # 2026-11-26 实机校准：开关字段是 input[name='on']（旧实现用 enable）
        await form.toggle_switch("on", True)
        # 点击应用
        try:
            await self.page.click(self.common_sel["apply_btn"], timeout=10000)
        except Exception as e:
            raise ElementNotFoundError(
                self.common_sel["apply_btn"], "apply button"
            ) from e
        await self.page.wait_for_load_state("networkidle")
        readback = await self.readback()
        enabled = readback["enabled"]
        logger.info("Whitelist enable readback: enabled=%s", enabled)
        return {
            "enabled": enabled,
            "changed": enabled is True,
            "readback": readback,
        }

    async def disable(self) -> dict:
        """禁用白名单"""
        await self.goto()
        form = LayForm(self.page, self.common_sel)
        # 2026-11-26 实机校准：开关字段是 input[name='on']（旧实现用 enable）
        await form.toggle_switch("on", False)
        # 点击应用
        try:
            await self.page.click(self.common_sel["apply_btn"], timeout=10000)
        except Exception as e:
            raise ElementNotFoundError(
                self.common_sel["apply_btn"], "apply button"
            ) from e
        await self.page.wait_for_load_state("networkidle")
        readback = await self.readback()
        enabled = readback["enabled"]
        logger.info("Whitelist disable readback: enabled=%s", enabled)
        return {
            "disabled": enabled is False,
            "enabled": enabled,
            "changed": enabled is False,
            "readback": readback,
        }

    async def query(self) -> list[dict]:
        """查询所有白名单IP；直接导航以确保读到最新持久化页面。"""
        return await self._query_table(via_menu=False, wait_before_read=True)

    async def delete_all(self) -> dict:
        """删除所有白名单IP（清理场景）"""
        result = await self._delete_all_rows_by_cell()
        logger.info(f"All whitelist IPs deleted: count={result['deleted_count']}")
        return result
