"""
SipEventBridge 单元测试

覆盖:
- publish 本地 subscriber 收到
- 通配 subscriber 收到所有事件
- Redis 不可用时降级
- subscriber 异常不阻断其他 subscriber
- start/stop 幂等
- unsubscribe 行为
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.protocol.sip.sip_event_bridge import SipEvent, SipEventBridge


@pytest.fixture
def bridge() -> SipEventBridge:
    """无 Redis 的 SipEventBridge"""
    return SipEventBridge(event_bus=None)


@pytest.fixture
def event() -> SipEvent:
    """测试用事件"""
    return SipEvent(
        type="sip:reg_state",
        ua_id="test-ua-001",
        payload={"code": 200, "reason": "OK"},
    )


class TestSipEvent:
    """SipEvent 数据结构测试"""

    def test_default_timestamp(self):
        ev = SipEvent(type="sip:test", ua_id="ua1")
        assert ev.timestamp is not None
        assert ev.payload == {}

    def test_custom_values(self):
        ev = SipEvent(
            type="sip:reg_state",
            ua_id="ua1",
            call_id="call1",
            payload={"code": 200},
        )
        assert ev.type == "sip:reg_state"
        assert ev.ua_id == "ua1"
        assert ev.call_id == "call1"
        assert ev.payload == {"code": 200}


class TestPublishSubscribe:
    """publish/subscribe 测试"""

    @pytest.mark.asyncio
    async def test_publish_to_subscriber(self, bridge, event):
        """subscriber 应收到 publish 的事件"""
        received = []
        bridge.subscribe("sip:reg_state", lambda ev: received.append(ev))

        await bridge.publish(event)

        assert len(received) == 1
        assert received[0].ua_id == "test-ua-001"

    @pytest.mark.asyncio
    async def test_wildcard_subscriber(self, bridge):
        """通配 subscriber 应收到所有事件"""
        received = []
        bridge.subscribe("sip:*", lambda ev: received.append(ev))

        await bridge.publish(SipEvent(type="sip:reg_state", ua_id="ua1"))
        await bridge.publish(SipEvent(type="sip:call_state", ua_id="ua1"))
        await bridge.publish(SipEvent(type="sip:dtmf", ua_id="ua1"))

        assert len(received) == 3

    @pytest.mark.asyncio
    async def test_no_subscriber_no_error(self, bridge, event):
        """无 subscriber 时 publish 不应报错"""
        await bridge.publish(event)  # 不应抛异常

    @pytest.mark.asyncio
    async def test_subscriber_error_does_not_block(self, bridge, event):
        """subscriber 异常不应阻断其他 subscriber"""
        received = []
        bridge.subscribe("sip:reg_state", lambda ev: 1 / 0)  # 会抛 ZeroDivisionError
        bridge.subscribe("sip:reg_state", lambda ev: received.append(ev))

        await bridge.publish(event)

        assert len(received) == 1

    @pytest.mark.asyncio
    async def test_async_subscriber(self, bridge, event):
        """异步 subscriber 应正常工作"""
        received = []

        async def handler(ev):
            received.append(ev)

        bridge.subscribe("sip:reg_state", handler)
        await bridge.publish(event)

        assert len(received) == 1

    @pytest.mark.asyncio
    async def test_duplicate_subscribe(self, bridge, event):
        """重复 subscribe 同一 handler 不应重复添加"""
        received = []

        def handler(ev):
            received.append(ev)

        bridge.subscribe("sip:reg_state", handler)
        bridge.subscribe("sip:reg_state", handler)  # 重复

        await bridge.publish(event)

        assert len(received) == 1  # 只触发一次


class TestUnsubscribe:
    """unsubscribe 测试"""

    @pytest.mark.asyncio
    async def test_unsubscribe(self, bridge, event):
        """unsubscribe 后不再收到事件"""
        received = []

        def handler(ev):
            received.append(ev)

        bridge.subscribe("sip:reg_state", handler)
        bridge.unsubscribe("sip:reg_state", handler)

        await bridge.publish(event)

        assert len(received) == 0

    @pytest.mark.asyncio
    async def test_unsubscribe_nonexistent(self, bridge):
        """unsubscribe 不存在的 handler 不应报错"""
        bridge.unsubscribe("sip:reg_state", lambda ev: None)  # 不应抛异常


class TestStartStop:
    """start/stop 测试"""

    @pytest.mark.asyncio
    async def test_start_stop_idempotent(self, bridge):
        """start/stop 应幂等"""
        await bridge.start()
        await bridge.start()  # 重复 start
        assert bridge._started is True

        await bridge.stop()
        await bridge.stop()  # 重复 stop
        assert bridge._started is False

    @pytest.mark.asyncio
    async def test_start_without_redis(self, bridge):
        """无 Redis 时 start 应正常（降级为本地模式）"""
        await bridge.start()
        assert bridge._started is True
        assert bridge._redis_available is False
        await bridge.stop()

    @pytest.mark.asyncio
    async def test_publish_with_redis_unavailable(self, bridge, event):
        """Redis 不可用时 publish 仍应触发本地 subscriber"""
        received = []
        bridge.subscribe("sip:reg_state", lambda ev: received.append(ev))

        # 模拟 Redis 不可用
        bridge._redis_available = True
        bridge._event_bus = MagicMock()
        bridge._event_bus.publish = AsyncMock(side_effect=ConnectionError("Redis down"))

        await bridge.publish(event)

        # 本地 subscriber 仍应收到
        assert len(received) == 1

    @pytest.mark.asyncio
    async def test_start_with_failing_redis(self):
        """Redis 连接失败时应降级为本地模式"""
        mock_bus = MagicMock()
        mock_bus.connect = AsyncMock(side_effect=ConnectionError("Redis down"))

        bridge = SipEventBridge(event_bus=mock_bus)
        await bridge.start()

        assert bridge._started is True
        assert bridge._redis_available is False
        await bridge.stop()
