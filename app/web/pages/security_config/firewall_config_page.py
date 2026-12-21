"""防火墙配置页面对象"""
import logging

from app.web.exceptions import ApplyVerificationError, ElementNotFoundError
from app.web.layui.lay_layer import LayLayer
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class FirewallConfigPage(PBXPageBase):
    """防火墙配置页（安全配置 → 防火墙配置）"""

    PAGE_URL = "/pbx/views/securityConfig/sysFirewallConfig"
    PAGE_NAME = "防火墙配置"
    MENU_PATH = ["安全配置", "防火墙配置"]

    # 旧调用方兼容常量；优先使用 selectors.yaml 中的 .218 候选。
    _ENABLE_SWITCH = "input[name='firewallEnable'][type='checkbox']"
    _ADD_BTN = "button:has-text('添加'), button:has-text('添加规则')"
    _SAVE_BTN = (
        ".layui-layer-content button:has-text('保存'), "
        ".layui-layer-content .layui-btn:has-text('确定')"
    )
    _DELETE_ACTION = "删除"

    SELECTOR_PATH = ("security_config", "firewall_config")

    async def query(self) -> list[dict]:
        """查询防火墙规则列表"""
        await self.goto()
        await self.page.wait_for_load_state("networkidle")
        return await self.get_table_data()

    async def _set_enabled(self, enabled: bool) -> dict:
        await self.goto()
        selector, element = await self._first_control(self.page_sel["enable_switch"], label="firewall control")
        before = await element.is_checked()
        if before != enabled:
            if callable(getattr(self.page, "evaluate", None)):
                await self.page.evaluate(
                    """(selector) => {
                         const input = document.querySelector(selector);
                         (input.closest('.layui-form-switch') || input).click();
                       }""",
                    selector,
                )
            else:
                await self.page.click(selector)
        await self._click_first(self.common_sel["apply_btn"], label="firewall apply")
        await self.page.wait_for_load_state("networkidle")
        actual = await self._read_enabled()
        if actual is not enabled:
            raise ApplyVerificationError(
                f"Firewall readback mismatch: expected {enabled}, got {actual}",
                reason="readback_mismatch",
            )
        return {
            "enabled": actual,
            "changed": before is not actual,
            "readback": {"enabled": actual},
        }

    async def _read_enabled(self) -> bool:
        _, element = await self._first_control(self.page_sel["enable_switch"], label="firewall control")
        return await element.is_checked()

    async def enable(self) -> dict:
        """启用防火墙并回读开关。"""
        result = await self._set_enabled(True)
        logger.info("Firewall enabled")
        return result

    async def disable(self) -> dict:
        """禁用防火墙并回读开关。"""
        result = await self._set_enabled(False)
        logger.info("Firewall disabled")
        return {"disabled": True, **result}

    async def add_rule(self, rule_dict: dict) -> dict:
        """添加防火墙规则

        Args:
            rule_dict: 规则字段字典，键为表单字段名（如 name/protocol/port 等）
        """
        await self.goto()
        await self._click_first(self.page_sel.get("add_btn", self._ADD_BTN), label="firewall add")
        await self.fill_form(rule_dict)
        await self._click_first(
            self.page_sel.get("save_btn", self._SAVE_BTN), label="firewall rule save"
        )
        await self.page.wait_for_load_state("networkidle")
        identity = next(
            (str(value).strip() for value in rule_dict.values() if str(value).strip()),
            "",
        )
        if not identity:
            raise ValueError("firewall rule requires a non-empty readback value")
        readback = await self._wait_table_row(identity, present=True)
        added = readback["found"] and readback["confirmed"]
        logger.info(f"Firewall rule added: {rule_dict}, readback={added}")
        return {"rule": rule_dict, "added": added, "readback": readback}

    async def delete_rule(self, name: str) -> dict:
        """删除指定防火墙规则"""
        await self.goto()
        if not await self.click_row_action(name, self._DELETE_ACTION):
            raise ElementNotFoundError(name, "delete rule not found")
        layer = LayLayer(self.page, self.common_sel)
        await layer.handle("confirm")
        await self.page.wait_for_load_state("networkidle")
        readback = await self._wait_table_row(name, present=False)
        deleted = readback["confirmed"] and not readback["found"]
        logger.info(f"Firewall rule deleted: {name}, readback={deleted}")
        return {"name": name, "deleted": deleted, "readback": readback}
