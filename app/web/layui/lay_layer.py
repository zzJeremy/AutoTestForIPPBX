"""LayUI 弹窗组件封装"""
import logging
from typing import Optional

from app.web.exceptions import ElementNotFoundError

logger = logging.getLogger(__name__)


class LayLayer:
    """LayUI 弹窗组件封装"""

    def __init__(self, page, common_selectors: dict):
        self.page = page
        self.sel = common_selectors

    async def wait_dialog(self, timeout: int = 10000) -> bool:
        """等待弹窗出现，返回是否出现"""
        try:
            await self.page.wait_for_selector(
                self.sel["layer_dialog"], timeout=timeout
            )
            return True
        except Exception:
            return False

    async def get_dialog_text(self) -> str:
        """读取弹窗正文"""
        elem = await self.page.query_selector(
            f"{self.sel['layer_dialog']} .layui-layer-content"
        )
        if not elem:
            return ""
        text = await elem.text_content()
        return text.strip() if text else ""

    async def handle(self, action: str = "confirm") -> Optional[str]:
        """
        等待弹窗 → 读取文本 → 点击 confirm/cancel/close
        返回弹窗文本；若弹窗未出现返回 None
        """
        if not await self.wait_dialog():
            return None
        text = await self.get_dialog_text()

        btn_map = {
            "confirm": self.sel["layer_confirm_btn"],
            "cancel": self.sel["layer_cancel_btn"],
            "close": self.sel["layer_close_btn"],
        }
        selector = btn_map.get(action, self.sel["layer_confirm_btn"])
        try:
            await self.page.click(selector, timeout=5000)
        except Exception as e:
            raise ElementNotFoundError(selector, f"layer {action}") from e
        logger.info(f"Layer dialog handled: action={action}, text={text!r}")
        return text

    async def wait_msg_disappear(self, timeout: int = 5000) -> None:
        """等待消息提示自动消失"""
        try:
            await self.page.wait_for_selector(
                ".layui-layer-msg", state="hidden", timeout=timeout
            )
        except Exception:
            pass

    async def close_all(self) -> int:
        """关闭当前所有弹窗，返回关闭数量"""
        count = 0
        while True:
            btn = await self.page.query_selector(self.sel["layer_close_btn"])
            if not btn:
                break
            try:
                await btn.click(timeout=2000)
                count += 1
            except Exception:
                break
        return count
