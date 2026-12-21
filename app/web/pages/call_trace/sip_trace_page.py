"""SIP追踪页面对象"""
import logging

from app.web.pages.call_trace.trace_base import TracePageBase

logger = logging.getLogger(__name__)


class SipTracePage(TracePageBase):
    """SIP追踪页（呼叫追踪 → SIP追踪）"""

    PAGE_URL = "/pbx/views/callTrace/sipTrace"
    PAGE_NAME = "SIP追踪"
    MENU_PATH = ["呼叫跟踪", "SIP消息跟踪"]
    FILTER_KEY = "filter"
    TRACE_NAME = "SIP trace"
    STOP_EXTENDED = True
    CLEAR_READ_INPUT_VALUE = True

    SELECTOR_PATH = ("call_trace", "sip_trace")

    async def start(self, filter: str = "") -> dict:
        """开始SIP追踪

        Args:
            filter: 过滤条件（如号码、IP）
        """
        return await self._start_trace(filter, "filter_input")

    async def stop(self) -> dict:
        """停止SIP追踪"""
        return await self._stop_trace()

    async def clear(self) -> dict:
        """清空SIP追踪数据"""
        return await self._clear_trace()
