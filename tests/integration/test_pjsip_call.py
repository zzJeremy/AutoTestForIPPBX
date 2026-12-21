"""
PJSIP 真实协议栈 — 双向呼叫集成测试

测试通过 pjsua2 SWIG 绑定与真实 PBX 设备进行双向呼叫。

前置条件：
- pjsua2 SWIG 绑定已编译安装
- PBX 设备可达（默认取 IPPBX_SIP_REGISTRAR，回退 198.51.100.6:5060）
- PBX 上已配置测试账号

方案 A：使用共享 Endpoint 实例，避免 C++ 单例 abort。
"""

import asyncio
import logging
import os
import socket

import pytest

from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent
from tests.integration.conftest import _get_shared_endpoint

logger = logging.getLogger(__name__)

# PBX 配置 — 可通过环境变量覆盖
_registrar_raw = os.getenv("IPPBX_SIP_REGISTRAR", "")  # 逗号分隔多主机
PBX_HOST = os.getenv("PBX_HOST", (_registrar_raw.split(",")[0].strip() if _registrar_raw else "198.51.100.6"))
PBX_PORT = int(os.getenv("PBX_PORT", "5060"))
REGISTRAR = f"{PBX_HOST}:{PBX_PORT}"

# 测试账号配置
# account: 用于 REGISTER 注册
# number: 用于 INVITE 拨号
# 两者可能相同也可能不同，取决于 PBX 配置
CALLER_ACCOUNT = os.getenv("CALLER_ACCOUNT", "481000")
CALLER_NUMBER = os.getenv("CALLER_NUMBER", "481000")
CALLEE_ACCOUNT = os.getenv("CALLEE_ACCOUNT", "481001")
CALLEE_NUMBER = os.getenv("CALLEE_NUMBER", "481001")
PASSWORD = os.getenv("SIP_PASSWORD", "ExampleSipPass01")


def _pbx_reachable() -> bool:
    try:
        with socket.create_connection((PBX_HOST, PBX_PORT), timeout=1):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    os.getenv("IPPBX_RUN_LIVE_SIP_INTEGRATION") != "1" or not _pbx_reachable(),
    reason="set IPPBX_RUN_LIVE_SIP_INTEGRATION=1 and make the real PBX reachable",
)


# 事件收集辅助类
class EventCollector:
    """收集 UA 事件用于断言"""

    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def handler(self, event: str):
        def _handler(data: dict):
            self.events.append((event, data))

        return _handler

    def of_type(self, event_type: str) -> list[dict]:
        return [d for e, d in self.events if e == event_type]

    def has(self, event_type: str) -> bool:
        return any(e == event_type for e, _ in self.events)

    def last(self, event_type: str) -> dict | None:
        matches = self.of_type(event_type)
        return matches[-1] if matches else None


@pytest.fixture
async def ua_factory():
    """UA 工厂 fixture，自动管理生命周期

    使用共享 Endpoint 实例（方案 A），避免 C++ 单例 abort。
    """
    shared_ep = await _get_shared_endpoint()
    uas: list[SipUserAgent] = []

    def _create(ua_id: str, account: str) -> SipUserAgent:
        ua = SipUserAgent(
            SipUAConfig(
                ua_id=ua_id,
                username=account,
                password=PASSWORD,
                registrar=REGISTRAR,
            ),
            endpoint=shared_ep,
        )
        uas.append(ua)
        return ua

    yield _create

    # 清理：注销并销毁所有 UA
    for ua in uas:
        try:
            # 清除 GC 保护引用
            ua._pjsua_account_ref = None
            if ua.is_registered:
                await ua.unregister()
            # 清理 pjsua2 Account 引用，防止 GC 在非 pjsip 线程析构
            if ua._sip_account is not None:
                ua._sip_account._pjsua_account = None
        except Exception as e:
            logger.warning("Cleanup unregister error for %s: %s", ua.ua_id, e)
    # 等待 PJSIP 线程完成注销
    await asyncio.sleep(1)


@pytest.mark.asyncio
async def test_dual_registration(ua_factory):
    """两个 UA 同时注册到 PBX"""
    caller = ua_factory("caller", CALLER_ACCOUNT)
    callee = ua_factory("callee", CALLEE_ACCOUNT)

    caller_events = EventCollector()
    callee_events = EventCollector()
    caller.on("reg_state", caller_events.handler("reg_state"))
    callee.on("reg_state", callee_events.handler("reg_state"))

    await asyncio.gather(caller.start(), callee.start())

    if ua_factory is not None and hasattr(caller, 'mock_mode') and caller.mock_mode:
        pytest.skip("pjsua2 not available")

    # 同时注册
    r1, r2 = await asyncio.gather(
        caller.register(REGISTRAR, CALLER_ACCOUNT, PASSWORD),
        callee.register(REGISTRAR, CALLEE_ACCOUNT, PASSWORD),
    )
    await asyncio.sleep(3)

    assert r1 is True
    assert r2 is True
    assert caller.is_registered
    assert callee.is_registered

    # 验证注册回调
    caller_200 = [d for d in caller_events.of_type("reg_state") if d.get("code") == 200]
    callee_200 = [d for d in callee_events.of_type("reg_state") if d.get("code") == 200]
    assert (
        len(caller_200) >= 1
    ), f"Caller should have reg_state 200, got {caller_events.events}"
    assert (
        len(callee_200) >= 1
    ), f"Callee should have reg_state 200, got {callee_events.events}"


@pytest.mark.asyncio
async def test_outgoing_call(ua_factory):
    """caller 呼叫 callee，验证呼叫状态事件"""
    caller = ua_factory("caller", CALLER_ACCOUNT)
    callee = ua_factory("callee", CALLEE_ACCOUNT)

    caller_events = EventCollector()
    caller.on("call_state", caller_events.handler("call_state"))

    await asyncio.gather(caller.start(), callee.start())

    if ua_factory is not None and hasattr(caller, 'mock_mode') and caller.mock_mode:
        pytest.skip("pjsua2 not available")

    # 注册
    await asyncio.gather(
        caller.register(REGISTRAR, CALLER_ACCOUNT, PASSWORD),
        callee.register(REGISTRAR, CALLEE_ACCOUNT, PASSWORD),
    )
    await asyncio.sleep(3)

    # 呼叫：使用 callee 的号码（不是账号）
    target = f"sip:{CALLEE_NUMBER}@{PBX_HOST}"
    call_id = await caller.make_call(target)
    assert call_id is not None

    await asyncio.sleep(5)

    # 验证 caller 收到 call_state 事件
    assert caller_events.has(
        "call_state"
    ), f"Caller should have call_state events, got {caller_events.events}"

    first_state = caller_events.of_type("call_state")[0]
    assert first_state["state"] == "CALLING"
    assert first_state["ua_id"] == "caller"


@pytest.mark.asyncio
async def test_incoming_call(ua_factory):
    """caller 呼叫 callee，验证 callee 收到来电事件"""
    caller = ua_factory("caller", CALLER_ACCOUNT)
    callee = ua_factory("callee", CALLEE_ACCOUNT)

    callee_events = EventCollector()
    callee.on("incoming_call", callee_events.handler("incoming_call"))
    callee.on("call_state", callee_events.handler("call_state"))

    await asyncio.gather(caller.start(), callee.start())

    if ua_factory is not None and hasattr(caller, 'mock_mode') and caller.mock_mode:
        pytest.skip("pjsua2 not available")

    # 注册
    await asyncio.gather(
        caller.register(REGISTRAR, CALLER_ACCOUNT, PASSWORD),
        callee.register(REGISTRAR, CALLEE_ACCOUNT, PASSWORD),
    )
    await asyncio.sleep(3)

    # 呼叫
    target = f"sip:{CALLEE_NUMBER}@{PBX_HOST}"
    await caller.make_call(target)
    await asyncio.sleep(5)

    # 验证 callee 收到来电
    assert callee_events.has(
        "incoming_call"
    ), f"Callee should receive incoming_call, got {callee_events.events}"

    incoming = callee_events.last("incoming_call")
    assert incoming["ua_id"] == "callee"
    assert "call_id" in incoming


@pytest.mark.asyncio
async def test_full_call_flow(ua_factory):
    """完整呼叫流程：注册 → 呼叫 → 来电 → 挂断"""
    caller = ua_factory("caller", CALLER_ACCOUNT)
    callee = ua_factory("callee", CALLEE_ACCOUNT)

    caller_events = EventCollector()
    callee_events = EventCollector()
    caller.on("reg_state", caller_events.handler("reg_state"))
    caller.on("call_state", caller_events.handler("call_state"))
    callee.on("reg_state", callee_events.handler("reg_state"))
    callee.on("incoming_call", callee_events.handler("incoming_call"))
    callee.on("call_state", callee_events.handler("call_state"))

    # Step 1: 启动并注册
    await asyncio.gather(caller.start(), callee.start())

    if ua_factory is not None and hasattr(caller, 'mock_mode') and caller.mock_mode:
        pytest.skip("pjsua2 not available")

    r1, r2 = await asyncio.gather(
        caller.register(REGISTRAR, CALLER_ACCOUNT, PASSWORD),
        callee.register(REGISTRAR, CALLEE_ACCOUNT, PASSWORD),
    )
    await asyncio.sleep(3)
    assert r1 and r2
    assert caller.is_registered and callee.is_registered

    # Step 2: 呼叫
    target = f"sip:{CALLEE_NUMBER}@{PBX_HOST}"
    call_id = await caller.make_call(target)
    assert call_id is not None

    # Step 3: 等待呼叫事件
    await asyncio.sleep(5)

    # 验证 caller 呼叫状态
    assert caller_events.has(
        "call_state"
    ), f"Caller should have call_state, got {caller_events.events}"
    assert caller_events.of_type("call_state")[0]["state"] == "CALLING"

    # 验证 callee 来电
    assert callee_events.has(
        "incoming_call"
    ), f"Callee should have incoming_call, got {callee_events.events}"
    assert callee_events.last("incoming_call")["ua_id"] == "callee"

    # Step 4: 挂断
    await caller.hangup()
    await asyncio.sleep(2)

    # 验证挂断后 caller 的 call 被清理
    assert caller.call_id is None

    # 清理在 ua_factory fixture teardown 中统一处理


@pytest.mark.asyncio
async def test_unregister(ua_factory):
    """注册后注销，验证状态清理"""
    caller = ua_factory("caller", CALLER_ACCOUNT)

    events = EventCollector()
    caller.on("reg_state", events.handler("reg_state"))
    caller.on("registered", events.handler("registered"))
    caller.on("unregistered", events.handler("unregistered"))

    await caller.start()

    if ua_factory is not None and hasattr(caller, 'mock_mode') and caller.mock_mode:
        pytest.skip("pjsua2 not available")

    await caller.register(REGISTRAR, CALLER_ACCOUNT, PASSWORD)
    await asyncio.sleep(3)
    assert caller.is_registered

    await caller.unregister()
    await asyncio.sleep(2)

    assert not caller.is_registered
    assert events.has("unregistered")

    # 显式清理 pjsua2 Account 引用，防止 GC 在测试进程退出时析构
    caller._pjsua_account_ref = None
    if caller._sip_account is not None:
        caller._sip_account._pjsua_account = None
