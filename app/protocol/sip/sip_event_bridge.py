"""
SIP 事件桥接模块

把 PJSIP 回调（注册态、呼叫态、媒体态、DTMF）桥接到 asyncio 事件，
再发布到 Redis PubSub channel sip:events。

依据: ADR-003 M7 事件桥接
"""

import asyncio
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass
class SipEvent:
    """SIP 事件数据结构"""
    type: str          # "sip:reg_state", "sip:call_state", "sip:media_state", "sip:dtmf"
    ua_id: str
    call_id: str | None = None
    timestamp: datetime | None = None
    payload: dict | None = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now(timezone.utc)
        if self.payload is None:
            self.payload = {}


class SipEventBridge:
    """
    SIP 事件桥接器。

    职责:
    - 接收 SipAccount/SipCall 的状态变化事件
    - 分发给本地订阅者
    - 发布到 Redis PubSub（如果可用）

    依据: ADR-003 M7 事件桥接
    """

    def __init__(self, event_bus=None):
        """
        Args:
            event_bus: RedisEventBus 实例（可选，None 表示仅本地分发）
        """
        self._event_bus = event_bus
        self._subscribers: dict[str, list[Callable]] = {}
        self._redis_available = False
        self._started = False

    async def start(self) -> None:
        """启动事件桥接（连接 Redis 如果可用）

        幂等: 已启动时直接返回。
        """
        if self._started:
            return

        if self._event_bus is not None:
            try:
                await self._event_bus.connect()
                self._redis_available = True
                logger.info("SipEventBridge: Redis connected")
            except Exception as e:
                self._redis_available = False
                logger.warning(f"SipEventBridge: Redis unavailable, local-only mode: {e}")

        self._started = True
        logger.info("SipEventBridge started")

    async def stop(self) -> None:
        """停止事件桥接（断开 Redis）

        幂等: 未启动时直接返回。
        """
        if not self._started:
            return

        if self._event_bus is not None and self._redis_available:
            try:
                await self._event_bus.disconnect()
            except Exception as e:
                logger.error(f"SipEventBridge: Redis disconnect error: {e}")

        self._redis_available = False
        self._started = False
        logger.info("SipEventBridge stopped")

    async def publish(self, event: SipEvent) -> None:
        """发布事件到本地订阅者和 Redis

        本地订阅者异常不阻断其他订阅者。
        Redis 发布异常不阻断本地分发。
        """
        # 本地分发
        handlers = []
        # 精确匹配
        handlers.extend(self._subscribers.get(event.type, []))
        # 通配匹配 "sip:*"
        handlers.extend(self._subscribers.get("sip:*", []))

        for handler in handlers:
            try:
                result = handler(event)
                if asyncio.iscoroutine(result) or asyncio.isfuture(result):
                    await result
            except Exception as e:
                logger.error(f"SipEventBridge: subscriber error for {event.type}: {e}")

        # Redis 发布
        if self._redis_available and self._event_bus is not None:
            try:
                event_dict = asdict(event)
                # datetime 转为 ISO 字符串
                if event_dict.get("timestamp"):
                    event_dict["timestamp"] = event_dict["timestamp"].isoformat()
                await self._event_bus.publish("sip:events", event_dict)
            except Exception as e:
                logger.warning(f"SipEventBridge: Redis publish error: {e}")

    def subscribe(self, event_type: str, handler: Callable) -> None:
        """订阅事件

        Args:
            event_type: 事件类型（如 "sip:reg_state"）或 "sip:*" 通配
            handler: 回调函数（同步或异步）
        """
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        if handler not in self._subscribers[event_type]:
            self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: str, handler: Callable) -> None:
        """取消订阅

        Args:
            event_type: 事件类型
            handler: 要移除的回调函数
        """
        if event_type in self._subscribers:
            try:
                self._subscribers[event_type].remove(handler)
            except ValueError:
                pass  # handler 不存在，忽略
