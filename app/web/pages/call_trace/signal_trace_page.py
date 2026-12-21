"""信令追踪页面对象"""
import logging

from app.web.pages.call_trace.trace_base import TracePageBase

logger = logging.getLogger(__name__)


class SignalTracePage(TracePageBase):
    """信令追踪页（呼叫追踪 → 信令追踪）"""

    PAGE_URL = "/pbx/views/callTrace/signalTrace"
    PAGE_NAME = "信令追踪"
    MENU_PATH = ["呼叫跟踪", "中继信令跟踪"]
    FILTER_KEY = "link"
    TRACE_NAME = "Signal trace"

    SELECTOR_PATH = ("call_trace", "signal_trace")

    async def start(self, link: str = "") -> dict:
        """开始信令追踪

        Args:
            link: 链路标识过滤条件
        """
        return await self._start_trace(link, "link_input")

    async def stop(self) -> dict:
        """停止信令追踪"""
        return await self._stop_trace()

    async def clear(self) -> dict:
        """清空信令追踪数据"""
        return await self._clear_trace()
