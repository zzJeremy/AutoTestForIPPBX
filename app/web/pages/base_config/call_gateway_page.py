"""信令网关页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class CallGatewayPage(PBXPageBase):
    """信令网关页（基本配置 → 信令网关）"""

    PAGE_URL = "/pbx/views/baseConfig/callGateway"
    PAGE_NAME = "信令网关"
    MENU_PATH = ["基本配置", "信令网关"]

    SELECTOR_PATH = ("base_config", "call_gateway")

    async def _add_gateway(self, fields: dict) -> None:
        """三种网关共用：打开添加弹层 → 填表 → 保存。"""
        await self.goto()
        add_btn = self.page_sel.get("add_btn", "button:has-text('添加')")
        await self.page.click(add_btn)
        await self.fill_form(fields)
        await self._save_layer()

    async def setup_default_gateway(self) -> dict:
        """配置默认信令网关"""
        await self.goto()
        default_btn = self.page_sel.get(
            "default_btn", "button:has-text('默认配置')"
        )
        try:
            await self.page.click(default_btn, timeout=5000)
            await self.handle_layer_dialog("confirm")
            await self.page.wait_for_load_state("networkidle")
        except Exception:
            pass
        logger.info("Default gateway set up")
        return {"default_gateway": True}

    async def add_ims_gateway(
        self, name: str, server: str, port: int = 5060
    ) -> dict:
        """添加IMS网关

        Args:
            name: 网关名称
            server: 服务器地址
            port: 端口号
        """
        await self._add_gateway({
            "name": name,
            "server": server,
            "port": str(port),
            "type": {"select": "IMS"},
        })
        logger.info(f"IMS gateway added: name={name}, server={server}")
        return {"name": name, "server": server, "port": port, "added": True}

    async def add_dt_gateway(self, name: str, type: str) -> dict:
        """添加数字中继网关

        Args:
            name: 网关名称
            type: 中继类型
        """
        await self._add_gateway({"name": name, "type": {"select": type}})
        logger.info(f"DT gateway added: name={name}, type={type}")
        return {"name": name, "type": type, "added": True}

    async def add_peer_trunk_gateway(
        self, name: str, ip: str, port: int
    ) -> dict:
        """添加对端中继网关

        Args:
            name: 网关名称
            ip: 对端IP地址
            port: 对端端口
        """
        await self._add_gateway({
            "name": name,
            "ip": ip,
            "port": str(port),
            "type": {"select": "PeerTrunk"},
        })
        logger.info(
            f"Peer trunk gateway added: name={name}, ip={ip}, port={port}"
        )
        return {"name": name, "ip": ip, "port": port, "added": True}

    async def query(self) -> list[dict]:
        """查询信令网关列表"""
        return await self._query_table(via_menu=True)

    async def delete(self, name: str) -> dict:
        """删除指定信令网关"""
        await self._click_row_action_confirmed(name, "删除")
        logger.info(f"Gateway deleted: {name}")
        return {"name": name, "deleted": True}

    async def delete_all(self) -> dict:
        """删除所有信令网关"""
        return await self._delete_all_rows_by_cell()
