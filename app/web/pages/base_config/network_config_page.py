"""网络配置页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class NetworkConfigPage(PBXPageBase):
    """网络配置页（基本配置 → 网络配置）"""

    PAGE_URL = "/pbx/views/baseConfig/networkConfig"
    PAGE_NAME = "网络配置"
    MENU_PATH = ["基本配置", "网络配置"]
    NEEDS_REBOOT = True

    SELECTOR_PATH = ("base_config", "network_config")

    async def set_wan(self, ip: str, mask: str = "255.255.255.0") -> dict:
        """设置WAN口IP和掩码

        Args:
            ip: WAN口IP地址
            mask: 子网掩码
        """
        await self.goto()
        await self.page.fill(self.page_sel["wan_ip"], ip)
        await self.page.fill(self.page_sel["wan_mask"], mask)
        logger.info(f"WAN set: ip={ip}, mask={mask}")
        return {"wan_ip": ip, "wan_mask": mask, "set": True}

    async def set_lan(self, ip: str, mask: str = "255.255.255.0") -> dict:
        """设置LAN口IP和掩码

        Args:
            ip: LAN口IP地址
            mask: 子网掩码
        """
        await self.goto()
        await self.page.fill(self.page_sel["lan_ip"], ip)
        await self.page.fill(self.page_sel["lan_mask"], mask)
        logger.info(f"LAN set: ip={ip}, mask={mask}")
        return {"lan_ip": ip, "lan_mask": mask, "set": True}

    async def set_oam(self, ip: str, mask: str = "255.255.255.0") -> dict:
        """设置OAM口IP和掩码

        Args:
            ip: OAM口IP地址
            mask: 子网掩码
        """
        await self.goto()
        await self.page.fill(self.page_sel["oam_ip"], ip)
        await self.page.fill(self.page_sel["oam_mask"], mask)
        logger.info(f"OAM set: ip={ip}, mask={mask}")
        return {"oam_ip": ip, "oam_mask": mask, "set": True}

    async def set_gateway(self, ip: str) -> dict:
        """设置默认网关

        Args:
            ip: 网关IP地址
        """
        await self.goto()
        gateway_input = self.page_sel.get(
            "gateway_input", "input[name='gateway']"
        )
        await self.page.fill(gateway_input, ip)
        logger.info(f"Gateway set: {ip}")
        return {"gateway": ip, "set": True}

    async def query(self) -> dict:
        """查询网络配置"""
        await self.goto()
        config: dict = {}
        field_map = {
            "wan_ip": "wan_ip",
            "wan_mask": "wan_mask",
            "lan_ip": "lan_ip",
            "lan_mask": "lan_mask",
            "oam_ip": "oam_ip",
            "oam_mask": "oam_mask",
        }
        for sel_key, out_key in field_map.items():
            sel = self.page_sel.get(sel_key)
            if not sel:
                continue
            try:
                elem = await self.page.query_selector(sel)
                if elem:
                    val = await elem.input_value()
                    config[out_key] = val
            except Exception:
                pass
        gateway_input = self.page_sel.get(
            "gateway_input", "input[name='gateway']"
        )
        try:
            elem = await self.page.query_selector(gateway_input)
            if elem:
                config["gateway"] = await elem.input_value()
        except Exception:
            pass
        return config

    async def apply(self, needs_reboot: bool = True) -> dict:
        """应用网络配置（默认需重启生效）"""
        return await super().apply(needs_reboot=needs_reboot)
