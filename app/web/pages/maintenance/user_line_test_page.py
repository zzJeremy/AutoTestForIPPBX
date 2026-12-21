"""用户线测试页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class UserLineTestPage(PBXPageBase):
    """用户线测试页（设备维护 → 用户线测试）"""

    PAGE_URL = "/pbx/views/maintenanceManage/userLineTest"
    PAGE_NAME = "用户线测试"
    MENU_PATH = ["设备维护", "用户线测试"]

    SELECTOR_PATH = ("maintenance", "user_line_test")

    async def test_line(self, port: str) -> dict:
        """测试指定端口的用户线

        Args:
            port: 端口编号，如 "1-0"
        """
        await self.goto()
        port_input = self.page_sel.get("port_input", "input[name='port']")
        test_btn = self.page_sel.get(
            "test_btn", "button:has-text('测试')"
        )
        await self.page.fill(port_input, port)
        await self.page.click(test_btn)
        await self.page.wait_for_load_state("networkidle")
        result = await self._read_test_result()
        logger.info(f"Line tested: port={port}, result={result}")
        return {"port": port, "result": result, "tested": True}

    async def _read_test_result(self) -> str:
        """读取测试结果文本"""
        result_sel = self.page_sel.get(
            "result_area", ".test-result, .layui-card-body .result"
        )
        try:
            elem = await self.page.wait_for_selector(result_sel, timeout=10000)
            text = await elem.text_content()
            return text.strip() if text else ""
        except Exception:
            return ""

    async def query(self) -> list[dict]:
        """查询用户线列表"""
        return await self._query_table(
            via_menu=True, default_query_btn="button:has-text('查询')"
        )
