"""用户组管理页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# 默认用户组（系统内置，不可删除）
_DEFAULT_GROUPS = {"超级管理员", "系统管理员", "会议管理员"}


class AdminGroupPage(PBXPageBase):
    """用户组管理页（安全配置 → 用户组管理）"""

    PAGE_URL = "/pbx/views/securityConfig/sysAdminGroupConfig"
    PAGE_NAME = "用户组管理"
    MENU_PATH = ["安全配置", "用户组管理"]

    SELECTOR_PATH = ("security_config", "admin_group")

    async def add(self, name: str, menus: list | None = None) -> dict:
        """添加用户组

        Args:
            name: 用户组名称。
            menus: 授权菜单列表（2026-11-26 实机校准：添加弹层仅
                groupName 可见；菜单树若未渲染则跳过并如实标记）。
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])

        # 填写表单
        fields: dict = {
            "groupName": name,
        }
        await self.fill_form(fields)

        # 勾选授权菜单；菜单树不存在时如实记录，不伪报已授权。
        menus_applied = 0
        for menu in menus or []:
            try:
                await self.page.click(
                    f".menu-tree li:has-text('{menu}') input[type='checkbox']",
                    timeout=3000,
                )
                menus_applied += 1
            except Exception:
                logger.warning(f"Menu not found in group dialog: {menu}")

        await self._save_layer()
        readback = await self.readback(name)
        logger.info(
            "Admin group add readback: name=%s, found=%s", name, readback["found"]
        )
        return {
            "name": name,
            "submitted_menus": menus,
            "menus_applied": menus_applied,
            "added": readback["found"],
            "readback": readback,
        }

    async def readback(self, name: str) -> dict:
        """重新查询表格，返回指定用户组是否已持久化。"""
        rows = await self.query()
        row = self._find_table_row(rows, name)
        return {"name": name, "found": row is not None, "row": row}

    async def delete(self, name: str) -> dict:
        """删除指定用户组

        Note:
            默认用户组（超级管理员/系统管理员/会议管理员）不可删除，将跳过。
        """
        if name in _DEFAULT_GROUPS:
            logger.info(f"Skip default group (not deletable): {name}")
            return {"name": name, "deleted": False, "reason": "default_group"}

        await self._click_row_action_confirmed(name, "删除")
        readback = await self.readback(name)
        logger.info(
            "Admin group delete readback: name=%s, found=%s", name, readback["found"]
        )
        return {
            "name": name,
            "deleted": not readback["found"],
            "readback": readback,
        }

    async def query(self) -> list[dict]:
        """查询所有用户组；直接导航以确保读到最新持久化页面。"""
        return await self._query_table(via_menu=False, wait_before_read=True)

    async def delete_all(self) -> dict:
        """删除所有非默认用户组（清理场景）

        Note:
            默认用户组会被跳过。
        """
        result = await self._delete_all_rows_by_cell(protected=_DEFAULT_GROUPS)
        logger.info(
            f"Admin groups deleted: count={result['deleted_count']}, "
            f"skipped={result['skipped_count']}"
        )
        return result
