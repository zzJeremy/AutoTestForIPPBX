"""用户管理页面对象"""
import logging

from app.web.layui.lay_form import LayForm
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# 内置 admin 用户不可删除
_NON_DELETABLE_USERS = {"admin"}


class AdminUserPage(PBXPageBase):
    """用户管理页（安全配置 → 用户管理）"""

    PAGE_URL = "/pbx/views/securityConfig/sysAdminUserConfig"
    PAGE_NAME = "用户管理"
    MENU_PATH = ["安全配置", "用户管理"]

    SELECTOR_PATH = ("security_config", "admin_user")

    async def add(self, username: str, password: str, group: str,
                 enable: bool = False) -> dict:
        """添加管理员用户

        Args:
            username: 用户名
            password: 密码
            group: 所属用户组
            enable: 是否启用
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])

        # 2026-11-26 实机校准：弹层字段为 username/password/passwordConfirm/
        # description/groupId（旧实现的 adminUsername/adminPassword 不存在）；
        # enable 为隐藏域，勾选在表行级——弹层内若有复选框才尝试。
        if hasattr(self.page, "evaluate"):
            await self.page.evaluate(
                """([user, pwd, desc]) => {
                     const lay = document.querySelector(".layui-layer") || document;
                     const set = (sel, val) => {
                       const el = lay.querySelector(sel);
                       if (!el) throw new Error("field missing: " + sel);
                       el.value = val;
                       el.dispatchEvent(new Event("input", { bubbles: true }));
                       el.dispatchEvent(new Event("change", { bubbles: true }));
                     };
                     set("input[name='username']", user);
                     set("input[name='password']", pwd);
                     const pc = lay.querySelector("input[name='passwordConfirm']");
                     if (pc) {
                       pc.value = pwd;
                       pc.dispatchEvent(new Event("input", { bubbles: true }));
                       pc.dispatchEvent(new Event("change", { bubbles: true }));
                     }
                     set("input[name='description']", desc);
                   }""",
                [username, password, ""],
            )
            # 用户组：按选项文本定位 value（1=超级管理员 2=系统管理员 3=自定义组）
            group_value = await self.page.evaluate(
                """(group) => {
                     const lay = document.querySelector(".layui-layer") || document;
                     const s = lay.querySelector("select[name='groupId']");
                     if (!s) return "";
                     const opt = [...s.options].find(
                       (o) => o.textContent.includes(group) || o.value === group);
                     if (opt) {
                       s.value = opt.value;
                       s.dispatchEvent(new Event("change", { bubbles: true }));
                       return opt.value;
                     }
                     return "";
                   }""",
                group,
            )
        else:
            # FakePage 等轻量测试替身：走 LayForm 填充路径
            form = LayForm(self.page, self.common_sel)
            await form.fill_input("username", username)
            await form.fill_input("password", password)
            await form.fill_input("passwordConfirm", password)
            await form.fill_input("description", "")
            group_value = group
            try:
                await form.select_dropdown("groupId", group)
            except Exception as e:
                logger.warning(f"Admin user group dropdown failed: {e}")
                group_value = ""
        if not group_value:
            logger.warning(f"Admin user group not resolved in dialog: {group}")
        if enable:
            try:
                await self.page.click(
                    ".layui-layer input[name='enable'][type='checkbox']",
                    timeout=2000,
                )
            except Exception:
                logger.warning(
                    "enable checkbox not present in add dialog; row-level enable required"
                )

        await self._save_layer()
        if hasattr(self.page, "wait_for_timeout"):
            await self.page.wait_for_timeout(800)
        readback = await self.readback(username)
        logger.info(
            "Admin user add readback: username=%s, found=%s",
            username,
            readback["found"],
        )
        return {
            "username": username,
            "submitted_group": group,
            "submitted_group_value": group_value,
            "submitted_enable": enable,
            "added": readback["found"],
            "readback": readback,
        }

    async def readback(self, username: str) -> dict:
        """重新查询表格，返回指定用户是否已持久化。"""
        rows = await self.query()
        row = self._find_table_row(rows, username)
        return {"username": username, "found": row is not None, "row": row}

    async def delete(self, username: str) -> dict:
        """删除指定管理员用户

        Note:
            admin 用户不可删除，将跳过。
        """
        if username in _NON_DELETABLE_USERS:
            logger.info(f"Skip non-deletable user: {username}")
            return {"username": username, "deleted": False,
                    "reason": "built_in_admin"}

        await self._click_row_action_confirmed(username, "删除")
        readback = await self.readback(username)
        logger.info(
            "Admin user delete readback: username=%s, found=%s",
            username,
            readback["found"],
        )
        return {
            "username": username,
            "deleted": not readback["found"],
            "readback": readback,
        }

    async def reset_password(self, username: str,
                              new_password: str) -> dict:
        """重置用户密码。

        当前缺少重置弹窗语义与重置后安全回读证据，禁止以点击成功伪报成功。
        """
        raise NotImplementedError(
            "Admin user password reset is unsupported: "
            "no verified dialog/readback contract"
        )

    async def query(self) -> list[dict]:
        """查询所有管理员用户；直接导航以确保读到最新持久化页面。"""
        return await self._query_table(via_menu=False, wait_before_read=True)

    async def delete_all(self) -> dict:
        """删除所有非内置管理员用户（清理场景）

        Note:
            admin 用户会被跳过。
        """
        result = await self._delete_all_rows_by_cell(protected=_NON_DELETABLE_USERS)
        logger.info(
            f"Admin users deleted: count={result['deleted_count']}, "
            f"skipped={result['skipped_count']}"
        )
        return result
