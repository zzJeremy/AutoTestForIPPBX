"""用户线特征页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class UserLineFeaturePage(PBXPageBase):
    """用户线特征页（基本配置 → 用户线特征）"""

    PAGE_URL = "/pbx/views/baseConfig/userLineFeature"
    PAGE_NAME = "用户线特征"
    MENU_PATH = ["基本配置", "用户线特征"]

    SELECTOR_PATH = ("base_config", "user_line_feature")

    async def set_feature(self, port: str, feature: str, value) -> dict:
        """设置指定端口用户线特征

        Args:
            port: 端口号，如 "1-0"
            feature: 特征字段名
            value: 特征值（字符串或布尔值）
        """
        await self.goto()
        port_input = self.page_sel.get(
            "port_input", "input[name='port']"
        )
        # 定位到指定端口行
        await self.page.fill(port_input, port)
        query_btn = self.page_sel.get(
            "query_btn", "button:has-text('查询')"
        )
        try:
            await self.page.click(query_btn, timeout=5000)
            await self.page.wait_for_load_state("networkidle")
        except Exception:
            pass
        # 设置特征值
        if isinstance(value, bool):
            await self.fill_form({feature: {"switch": value}})
        else:
            await self.fill_form({feature: str(value)})
        logger.info(
            f"User line feature set: port={port}, {feature}={value}"
        )
        return {"port": port, "feature": feature, "value": value, "set": True}

    async def query(self, port: str = "") -> list[dict]:
        """查询用户线特征；port 为空时返回全部

        Args:
            port: 端口号（可选）
        """
        await self.goto()
        if port:
            port_input = self.page_sel.get(
                "port_input", "input[name='port']"
            )
            await self.page.fill(port_input, port)
            query_btn = self.page_sel.get(
                "query_btn", "button:has-text('查询')"
            )
            try:
                await self.page.click(query_btn, timeout=5000)
                await self.page.wait_for_load_state("networkidle")
            except Exception:
                pass
        logger.info(f"User line feature queried: port={port}")
        return await self.get_table_data()
