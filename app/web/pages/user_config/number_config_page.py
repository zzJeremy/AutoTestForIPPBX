"""号码配置页面对象"""
import logging

from app.config import setting_or
from app.web.exceptions import ElementNotFoundError
from app.web.layui.lay_layer import LayLayer
from app.web.layui.lay_table import LayTable
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class NumberConfigPage(PBXPageBase):
    """号码配置页（用户配置 → 号码配置）"""

    PAGE_URL = "/pbx/views/userConfig/numberConfig"
    PAGE_NAME = "号码配置"
    MENU_PATH = ["用户配置", "号码配置"]

    SELECTOR_PATH = ("user_config", "number_config")

    async def add(self, phone: str, password: str | None = None,
                  user_type: str = "FXS", port: str = "",
                  enabled: bool = True) -> dict:
        """添加号码

        Args:
            phone: 电话号码
            password: 账户密码
            user_type: 用户类型（FXS/IP/IAD）
            port: 端口（FXS 时必填，如 "1-0"）
            enabled: 是否启用
        """
        password = setting_or(password, "provision_default_password")
        await self.goto(via_menu=False)
        await self.page.click(self.page_sel["add_btn"])

        # 填写表单（字段名以真实 PBX 页面为准）
        from app.web.layui.lay_form import LayForm

        LayForm(self.page, self.common_sel)
        fields: dict = {
            "number": phone,
            "passWord": password,
            "businessPwd": password if str(password).isdigit() else "ExampleSipPass01",
            "defaultRoutePlan": {"select": "0"},
            "firstRoutePlan": {"select": "1"},
            "secondRoutePlan": {"select": "2"},
            "fxsCidType": {"select": "1"},
            "fxsActPole": {"select": "0"},
            "isBlockd": {"select": "0" if enabled else "1"},
        }
        if port:
            fields["fxsPort"] = port
        else:
            # PBX requires at least one of FXS port or IP user count.
            fields["numberCount"] = "1"
        await self.fill_form(fields)
        # PBX requires IP account binding; ip1 may be hidden, set via JS.
        ip_account = str(phone)
        await self.page.evaluate(
            """(v) => {
              const el = document.querySelector("input[name='ip1']");
              if (el) { el.value = v; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }
            }""",
            ip_account,
        )

        # 点击保存（弹窗内确认按钮）
        layer = LayLayer(self.page, self.common_sel)
        save_sel = (
            ".layui-layer-content button:has-text('保存'), "
            ".layui-layer-content .layui-btn:has-text('确定'), "
            ".layui-layer-btn .layui-layer-btn0"
        )
        try:
            save_loc = self.page.locator(save_sel).first
            await save_loc.scroll_into_view_if_needed(timeout=5000)
            try:
                await save_loc.click(timeout=5000, force=True)
            except Exception:
                await save_loc.evaluate("el => el.click()")
        except Exception:
            await layer.handle("confirm")

        try:
            await self.page.wait_for_load_state("networkidle", timeout=1200)
        except Exception:
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass
        await self.page.wait_for_timeout(800)
        # 检查是否有错误提示（验证失败时弹窗仍在）
        err_text = None
        layer_open = False
        try:
            err = await self.page.evaluate(
                """() => {
                  const msgs = Array.from(document.querySelectorAll(
                    '.layui-layer-msg .layui-layer-content,.layui-layer-content.layui-layer-padding,.layui-layer-dialog .layui-layer-content'
                  )).map(e => e.innerText.trim()).filter(Boolean);
                  const errText = msgs.find(t => t && !/成功|success/i.test(t));
                  const layerOpen = !!document.querySelector('.layui-layer-page .layui-layer-content,.layui-layer-dialog');
                  return {errText: errText || null, layerOpen};
                }"""
            )
            err_text = err.get("errText")
            layer_open = bool(err.get("layerOpen"))
        except Exception:
            pass
        if err_text or layer_open:
            logger.warning(f"Number add may have failed: err={err_text!r} layer_open={layer_open}")
            # Best-effort close open dialog/layer to avoid blocking next actions.
            try:
                await self.page.locator(
                    ".layui-layer-dialog .layui-layer-btn .layui-layer-btn0, .layui-layer-close"
                ).first.click(timeout=2000)
                await self.page.wait_for_timeout(300)
            except Exception:
                pass
            try:
                await self.page.locator(".layui-layer-page .layui-layer-btn a:has-text('取消'), .layui-layer-page .layui-layer-close").first.click(timeout=2000)
                await self.page.wait_for_timeout(300)
            except Exception:
                pass
            # 2026-11-25 实机证据：PBX 对全新号码也可能弹“该号码已经存在”误报、
            # 或仅 layer_open 而无错误文本（err=None），但 num_list 行实际创建成功。
            # 以 query 实证兜底：号码当前存在即视为 add 生效。
            try:
                q = await self.query(phone)
                rows = q.get("rows", q) if isinstance(q, dict) else q
                if rows and phone in str(rows):
                    logger.warning(
                        f"Number add reported error but row exists; treat as added: {phone} err={err_text!r}"
                    )
                    return {
                        "phone": phone,
                        "added": True,
                        "error": err_text,
                        "layer_open": layer_open,
                        "note": "row_exists_after_error",
                    }
            except Exception as e:
                logger.warning(f"Post-error existence check failed: {e}")
            return {"phone": phone, "added": False, "error": err_text, "layer_open": layer_open}
        logger.info(f"Number added: {phone}")
        return {"phone": phone, "added": True}

    async def delete(self, phone: str) -> dict:
        """删除指定号码"""
        await self.goto(via_menu=False)
        # 先查询缩小范围
        try:
            await self.page.fill(self.page_sel["query_input"], phone)
            await self.page.click(self.page_sel["query_btn"])
            try:
                await self.page.wait_for_load_state("networkidle", timeout=1200)
            except Exception:
                await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
            await self.page.wait_for_timeout(800)
        except Exception:
            pass
        table = LayTable(self.page, self.common_sel)
        ok = await table.click_row_action(phone, "删除")
        if not ok:
            ok = await self.page.evaluate(
                """(phone) => {
                  const rows = document.querySelectorAll('tr');
                  for (const row of rows) {
                    if (!row.innerText.includes(phone)) continue;
                    const a = Array.from(row.querySelectorAll('a,button,[lay-event]'))
                      .find(x => (x.innerText || '').includes('删除')
                        || (x.getAttribute('title') || '').includes('删除')
                        || ['del','delete','btnDel'].includes(x.getAttribute('lay-event') || ''));
                    if (a) { a.click(); return true; }
                  }
                  return false;
                }""",
                phone,
            )
        if not ok:
            raise ElementNotFoundError(phone, "delete row not found")
        # 确认删除弹窗
        await self._confirm_layer()
        await self.page.wait_for_load_state("networkidle")
        logger.info(f"Number deleted: {phone}")
        return {"phone": phone, "deleted": True}

    async def query(self, phone: str = "") -> list[dict]:
        """查询号码；phone 为空时返回全部"""
        await self.goto(via_menu=False)
        if phone:
            await self.page.fill(self.page_sel["query_input"], phone)
        await self.page.click(self.page_sel["query_btn"])
        try:
            await self.page.wait_for_load_state("networkidle", timeout=1200)
        except Exception:
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass
        await self.page.wait_for_timeout(800)
        return await self.get_table_data()

    async def verify_exists(self, phone: str) -> bool:
        """校验号码是否存在"""
        rows = await self.query(phone)
        return any(
            r.get("号码") == phone or r.get("phoneNumber") == phone
            for r in rows
        )

    async def set_state(self, phone: str, enabled: bool) -> dict:
        """启用/闭塞号码"""
        await self.goto(via_menu=False)
        table = LayTable(self.page, self.common_sel)
        # 点击"编辑"
        ok = await table.click_row_action(phone, "编辑")
        if not ok:
            raise ElementNotFoundError(phone, "edit row not found")
        # 修改启用开关
        from app.web.layui.lay_form import LayForm

        form = LayForm(self.page, self.common_sel)
        await form.toggle_switch("state", enabled)
        # 保存
        await self._save_layer()
        return {"phone": phone, "enabled": enabled}

    async def delete_all(self) -> dict:
        """删除所有号码（清理场景）"""
        return await self._delete_all_rows_by_cell(via_menu=False)
