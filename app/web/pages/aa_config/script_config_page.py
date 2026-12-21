"""AA脚本配置页面对象"""
import logging

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.web.exceptions import ElementNotFoundError
from app.web.layui.lay_table import LayTable
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# add_node 支持的动作类型
_NODE_ACTIONS = {"greeting", "transfer", "jump", "exit", "replay"}


class ScriptConfigPage(PBXPageBase):
    """AA脚本配置页（AA配置 → AA脚本配置）"""

    PAGE_URL = "/pbx/views/aaConfig/scriptConfig"
    PAGE_NAME = "AA脚本配置"
    MENU_PATH = ["AA配置", "AA脚本配置"]

    SELECTOR_PATH = ("aa_config", "script_config")

    async def add(self, name: str) -> dict:
        """添加脚本，返回脚本信息（含 script_id/id/result 便于 capture）。

        Args:
            name: 脚本名称
        Returns:
            dict: {"script_id","id","result","name","added"}
        """
        await self.goto()
        try:
            await self.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        # selectors.yaml 的 add_btn 已覆盖「添加脚本/新建/新增/创建/增加」等候选；
        # 这里只补它未包含的工具条与 aria-label 变体。
        add_selectors = [
            self.page_sel.get("add_btn", ""),
            self.page_sel.get("add_btn_fallback", ""),
            "button:has-text('添加'), a:has-text('添加')",
            ".layui-card-header button, .layui-card-header .layui-btn",
            ".layui-table-tool .layui-btn, .layui-btn-group .layui-btn",
            "[aria-label='添加']",
        ]
        flat = [s for s in add_selectors if str(s).strip()]
        try:
            await self._click_first(flat, timeout=12000, label="script add button")
        except ElementNotFoundError:
            # Compat fallback for lightweight test doubles / unusual page shapes.
            for add_sel in flat:
                control = self.page.locator(add_sel).first
                try:
                    await control.wait_for(state="visible", timeout=3000)
                except PlaywrightTimeoutError:
                    continue
                except Exception:
                    continue
                try:
                    await control.click(timeout=5000)
                except Exception as e:
                    raise ElementNotFoundError(add_sel, "script add button") from e
                break
            else:
                clicked = ""
                try:
                    clicked = await self.page.evaluate(
                        """(selectors) => {
                             const words = ['添加脚本','添加','新建','新增','创建','增加'];
                             const nodes = [...document.querySelectorAll('button,a,.layui-btn,[lay-event],input[type="button"]')];
                             const visible = (el) => {
                               const r = el.getBoundingClientRect();
                               const style = window.getComputedStyle(el);
                               return r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                             };
                             for (const sel of selectors) {
                               try {
                                 const el = document.querySelector(sel);
                                 if (el && visible(el)) { el.click(); return 'selector:' + sel.slice(0,40); }
                               } catch (e) {}
                             }
                             for (const el of nodes) {
                               if (!visible(el)) continue;
                               const text = (el.innerText || el.textContent || el.value || el.title || '').trim();
                               const ev = (el.getAttribute('lay-event') || '').toLowerCase();
                               if (ev === 'add' || words.some(w => text.includes(w))) {
                                 el.click();
                                 return (text || ev || 'clicked').slice(0, 50);
                               }
                             }
                             return '';
                           }""",
                        flat,
                    )
                except Exception as e:
                    logger.warning("Script add JS fallback failed: %s", e)
                if not isinstance(clicked, str) or not clicked:
                    raise ElementNotFoundError(", ".join(flat), "script add button")
                logger.info("Script add clicked via JS fallback: %s", clicked)

        # 填写表单 - keep fill_form contract, but fall back for .66 field variants
        fields: dict = {"scriptName": name}
        try:
            await self.fill_form(fields)
        except Exception as e:
            logger.warning("Script fill_form failed, trying robust fallback: %s", e)
            name_selectors = [
                self.page_sel.get("name_input", ""),
                "input[name='scriptName']",
                "input[name='name']",
                "input[name='script_name']",
                "input[name='scriptname']",
                ".layui-layer input[name='scriptName']",
                ".layui-layer input[name='name']",
                ".layui-layer-content input[name='scriptName']",
                ".layui-layer-content input[name='name']",
                ".layui-layer input[type='text']",
                ".layui-layer-content input[type='text']",
            ]
            filled = False
            for sel in name_selectors:
                if not str(sel).strip():
                    continue
                try:
                    await self._fill_first(sel, name, label="script name", timeout=3000)
                    filled = True
                    break
                except Exception:
                    continue
            if not filled:
                try:
                    filled = bool(
                        await self.page.evaluate(
                            """(val) => {
                                 const layer = document.querySelector('.layui-layer-content, .layui-layer') || document;
                                 const inputs = [...layer.querySelectorAll('input[type="text"], input:not([type])')];
                                 for (const el of inputs) {
                                   const r = el.getBoundingClientRect();
                                   const style = window.getComputedStyle(el);
                                   if (r.width <= 0 || r.height <= 0) continue;
                                   if (style.visibility === 'hidden' || style.display === 'none') continue;
                                   if (el.disabled || el.readOnly) continue;
                                   el.focus();
                                   el.value = val;
                                   el.dispatchEvent(new Event('input', {bubbles:true}));
                                   el.dispatchEvent(new Event('change', {bubbles:true}));
                                   return true;
                                 }
                                 return false;
                               }""",
                            name,
                        )
                    )
                except Exception as e2:
                    logger.warning("Script name JS fallback failed: %s", e2)
                    filled = False
            if not filled:
                raise

        await self._save_layer(wait_timeout=8000)
        # 尝试从表格中定位刚创建的脚本，读取其ID
        script_id = await self._lookup_script_id(name)
        if not script_id:
            # Fallback: reload and scan rows by name for any id-like field.
            try:
                await self.goto(via_menu=False)
                rows = await self.get_table_data()
            except Exception:
                rows = []
            for row in rows:
                row_name = str(row.get("脚本名称") or row.get("名称") or row.get("name") or "").strip()
                if row_name != str(name).strip():
                    continue
                script_id = str(
                    row.get("脚本ID") or row.get("scriptId") or row.get("ID") or row.get("id") or ""
                ).strip()
                if script_id:
                    break
        logger.info(f"Script added: name={name}, id={script_id}")
        return {
            "script_id": script_id,
            "id": script_id,
            "result": script_id,
            "name": name,
            "added": bool(script_id),
        }

    async def _lookup_script_id(self, name: str) -> str:
        """从表格中根据脚本名称查找脚本ID"""
        table = LayTable(self.page, self.common_sel)
        row = await table.find_row("脚本名称", name)
        if not row:
            # 回退：尝试用 "name" 字段名
            row = await table.find_row("名称", name)
        if not row:
            return ""
        return row.get("脚本ID") or row.get("scriptId") or row.get("ID") or ""

    async def add_node(self, script_id: str, action: str,
                       params: dict) -> dict:
        """为脚本添加节点

        Args:
            script_id: 脚本ID
            action: 节点动作（greeting/transfer/jump/exit/replay）
            params: 动作参数字典
        """
        if action not in _NODE_ACTIONS:
            raise ValueError(
                f"Unsupported node action: {action}, "
                f"expected one of {_NODE_ACTIONS}"
            )
        await self.goto()
        table = LayTable(self.page, self.common_sel)
        # 点击对应脚本的"编辑节点"
        ok = await table.click_row_action(script_id, "编辑节点")
        if not ok:
            # 回退尝试"编辑"
            ok = await table.click_row_action(script_id, "编辑")
        if not ok:
            raise ElementNotFoundError(script_id, "script row not found")

        # 选择动作并填写参数
        fields: dict = {"nodeAction": {"select": action}}
        for k, v in params.items():
            fields[k] = v
        await self.fill_form(fields)

        await self._save_layer(wait_timeout=8000)
        logger.info(f"Node added: script_id={script_id}, action={action}")
        return {"script_id": script_id, "action": action,
                "params": params, "added": True}

    async def delete(self, script_id: str = "", name: str = "") -> dict:
        """删除指定脚本。script_id 为空时尝试按 name 定位；仍无标识则跳过。"""
        script_id = str(script_id or "").strip()
        name = str(name or "").strip()
        if not script_id and not name:
            logger.warning("Script delete skipped: empty script_id/name")
            return {"script_id": script_id, "name": name, "deleted": False, "skipped": True, "reason": "empty_identifier"}

        await self.goto()
        table = LayTable(self.page, self.common_sel)
        target = script_id or name
        ok = False
        if script_id:
            ok = await table.click_row_action(script_id, "删除")
        if not ok and name:
            ok = await table.click_row_action(name, "删除")
            if ok:
                target = name
        if not ok:
            # Fallback: scan rows for identifier/name in any cell
            try:
                rows = await self.get_table_data()
            except Exception:
                rows = []
            for row in rows:
                values = [str(v).strip() for v in row.values() if str(v).strip()]
                if script_id and any(script_id == v or script_id in v for v in values):
                    target = script_id
                    ok = await table.click_row_action(target, "删除")
                elif name and any(name == v or name in v for v in values):
                    # prefer clicking by name-like cell
                    target = name if name in values else values[0]
                    ok = await table.click_row_action(target, "删除")
                if ok:
                    break
        if not ok:
            logger.warning("Script delete target not found: script_id=%s name=%s", script_id, name)
            return {
                "script_id": script_id,
                "name": name,
                "deleted": False,
                "skipped": True,
                "reason": "not_found",
            }

        await self._confirm_layer(ignore_errors=True)
        await self._wait_networkidle(8000)
        logger.info(f"Script deleted: {script_id or name}")
        return {"script_id": script_id, "name": name, "deleted": True, "target": target}

    async def query(self) -> list[dict]:
        """查询所有脚本"""
        await self.goto()
        await self._wait_networkidle(8000)
        return await self.get_table_data()

    async def delete_all(self) -> dict:
        """删除所有脚本（清理场景）"""
        result = await self._delete_all_rows_by_cell(wait_timeout=8000)
        logger.info(f"All scripts deleted: count={result['deleted_count']}")
        return result
