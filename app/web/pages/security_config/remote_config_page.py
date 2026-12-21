"""远程管理页面对象"""
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.layui.lay_form import LayForm
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class RemoteConfigPage(PBXPageBase):
    """远程管理页（安全配置 → 远程管理）

    Note:
        本页所有写操作均需重启生效，NEEDS_REBOOT=True。
        当前选择器只覆盖 HTTP/HTTPS/SSH；WS/WSS 与登录超时仍缺少设备语义。
    """

    PAGE_URL = "/pbx/views/securityConfig/remoteConfig"
    PAGE_NAME = "远程管理"
    MENU_PATH = ["安全配置", "远程管理"]
    NEEDS_REBOOT = True

    SELECTOR_PATH = ("security_config", "remote_config")

    async def _fill_http_port(self, port: int) -> None:
        form = LayForm(self.page, self.common_sel)
        await form.fill_input("portHttp", str(port))

    async def _fill_https_port(self, port: int) -> None:
        form = LayForm(self.page, self.common_sel)
        await form.fill_input("portHttps", str(port))

    async def _fill_ssh(self, enable: bool, port: int) -> bool:
        form = LayForm(self.page, self.common_sel)
        ssh_switch = self.page_sel.get("ssh_switch")
        ssh_port = self.page_sel.get("ssh_port")
        if not ssh_switch or not ssh_port:
            logger.warning("Remote config SSH controls not present on page; skipping SSH set")
            return False
        if await self.page.query_selector(ssh_switch) is None or await self.page.query_selector(ssh_port) is None:
            logger.warning("Remote config SSH controls not found in DOM; skipping SSH set")
            return False
        await form.toggle_switch("sshEnable", enable)
        await form.fill_input("sshPort", str(port))
        return True

    async def set_access_config(
        self,
        http_port: int,
        https_port: int,
        ssh_enable: bool,
        ssh_port: int,
    ) -> dict:
        """一次填写 HTTP/HTTPS/SSH，应用后重新读取真实控件值。"""
        await self.goto()
        await self._fill_http_port(http_port)
        await self._fill_https_port(https_port)
        ssh_applied = await self._fill_ssh(ssh_enable, ssh_port)
        applied = await self.apply(needs_reboot=True)
        readback = await self.query()
        return {
            **readback,
            "applied": applied.get("applied") is True,
            "ssh_supported": ssh_applied,
            "readback": readback,
        }

    async def set_http_port(self, port: int) -> dict:
        """设置 HTTP 端口并回读。"""
        await self.goto()
        await self._fill_http_port(port)
        applied = await self.apply(needs_reboot=True)
        readback = await self.query()
        return {
            "http_port": readback["http_port"],
            "applied": applied.get("applied") is True,
            "readback": readback,
        }

    async def set_https_port(self, port: int) -> dict:
        """设置 HTTPS 端口并回读。"""
        await self.goto()
        await self._fill_https_port(port)
        applied = await self.apply(needs_reboot=True)
        readback = await self.query()
        return {
            "https_port": readback["https_port"],
            "applied": applied.get("applied") is True,
            "readback": readback,
        }

    async def set_ssh(self, enable: bool, port: int = 22) -> dict:
        """设置 SSH 开关与端口并回读。"""
        await self.goto()
        ssh_applied = await self._fill_ssh(enable, port)
        if not ssh_applied:
            readback = await self.query()
            return {
                "ssh_enable": readback.get("ssh_enable"),
                "ssh_port": readback.get("ssh_port"),
                "applied": False,
                "supported": False,
                "reason": "SSH controls not present on remote config page",
                "readback": readback,
            }
        applied = await self.apply(needs_reboot=True)
        readback = await self.query()
        return {
            "ssh_enable": readback["ssh_enable"],
            "ssh_port": readback["ssh_port"],
            "applied": applied.get("applied") is True,
            "supported": True,
            "readback": readback,
        }

    async def set_login_timeout(self, seconds: int) -> dict:
        """设置登录超时时间（秒）。

        该字段缺少已确认的选择器与回读证据，仍属于 unsupported 子项。
        """
        raise NotImplementedError(
            "Remote login timeout configuration is unsupported: "
            "no verified selector/readback contract"
        )

    async def _read_input(self, field: str, *, required: bool = True) -> int | None:
        selector = self.page_sel.get(field)
        if not selector:
            if required:
                raise ElementNotFoundError(field, "remote config selector not loaded")
            return None
        element = await self.page.query_selector(selector)
        if element is None:
            if required:
                raise ElementNotFoundError(selector, f"remote config {field}")
            return None
        raw_value = await element.input_value()
        try:
            return int(str(raw_value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Remote config {field} is not an integer: {raw_value!r}"
            ) from exc

    async def _read_switch(self, field: str, *, required: bool = True) -> bool | None:
        selector = self.page_sel.get(field)
        if not selector:
            if required:
                raise ElementNotFoundError(field, "remote config selector not loaded")
            return None
        element = await self.page.query_selector(selector)
        if element is None:
            if required:
                raise ElementNotFoundError(selector, f"remote config {field}")
            return None
        return await element.is_checked()

    async def query(self) -> dict:
        """查询当前远程管理配置；HTTP/HTTPS 必需，SSH 在页面不存在时返回 None。"""
        await self.goto(via_menu=False)
        result = {
            "http_port": await self._read_input("http_port"),
            "https_port": await self._read_input("https_port"),
            "ssh_enable": await self._read_switch("ssh_switch", required=False),
            "ssh_port": await self._read_input("ssh_port", required=False),
        }
        logger.info("Remote config readback: %s", result)
        return result

    async def apply(self, needs_reboot: bool = True) -> dict:
        """应用配置（默认触发重启）"""
        if not self.page_sel:
            raise ElementNotFoundError("remote_config", "selectors not loaded")
        return await super().apply(needs_reboot=needs_reboot)
