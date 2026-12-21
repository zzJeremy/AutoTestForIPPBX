"""
Redis 事件总线
用于进程间事件通知（SipManager → FastAPI/Celery Worker）

事件通道:
- sip:events — SIP UA 状态变更（注册、呼叫状态、DTMF 等）
- execution:progress — 测试执行进度更新
"""

import json
import logging
from typing import Awaitable, Callable, Optional

from redis.asyncio import Redis

logger = logging.getLogger(__name__)


class RedisEventBus:
    """
    Redis PubSub 事件总线

    使用方式:
        bus = RedisEventBus(redis_url="redis://localhost:6379/0")
        await bus.connect()

        # 发布事件
        await bus.publish("sip:events", {"type": "call_state", ...})

        # 订阅事件
        async for event in bus.subscribe("sip:events"):
            print(event)
    """

    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        self.redis_url = redis_url
        self._redis: Optional[Redis] = None
        self._pubsub = None

    async def connect(self):
        """建立 Redis 连接"""
        if self._redis is None:
            self._redis = Redis.from_url(self.redis_url, decode_responses=True)
            logger.info("RedisEventBus connected")

    async def disconnect(self):
        """断开 Redis 连接"""
        if self._pubsub:
            await self._pubsub.close()
            self._pubsub = None
        if self._redis:
            await self._redis.close()
            self._redis = None
        logger.info("RedisEventBus disconnected")

    async def publish(self, channel: str, event: dict):
        """发布事件到指定频道"""
        if not self._redis:
            await self.connect()
        try:
            await self._redis.publish(channel, json.dumps(event, ensure_ascii=False))
        except Exception as e:
            logger.error(f"Redis publish error (channel={channel}): {e}")

    async def subscribe(self, channel: str):
        """订阅频道，返回异步事件生成器"""
        if not self._redis:
            await self.connect()
        if self._pubsub is None:
            self._pubsub = self._redis.pubsub()
        await self._pubsub.subscribe(channel)
        logger.info(f"Subscribed to Redis channel: {channel}")
        try:
            async for message in self._pubsub.listen():
                if message["type"] == "message":
                    try:
                        yield json.loads(message["data"])
                    except json.JSONDecodeError as e:
                        logger.error(f"Invalid event JSON: {e}")
        finally:
            await self._pubsub.unsubscribe(channel)

    async def subscribe_with_handler(self, channel: str, handler: Callable[[dict], Awaitable[None]]):
        """订阅频道并用回调处理事件"""
        async for event in self.subscribe(channel):
            try:
                await handler(event)
            except Exception as e:
                logger.error(f"Event handler error (channel={channel}): {e}")


# 全局单例
_event_bus: Optional[RedisEventBus] = None


def get_event_bus() -> RedisEventBus:
    """获取全局事件总线实例"""
    global _event_bus
    if _event_bus is None:
        from app.config import get_settings
        settings = get_settings()
        _event_bus = RedisEventBus(redis_url=settings.redis_url)
    return _event_bus
