"""
PJSIP 真实协议栈 — conftest
共享 fixture 和 skip 条件

方案 A：消除探测 + 共享 Fixture（复用 tests/protocol/sip/conftest.py 模式）
"""

import asyncio
import inspect

import pytest

# ---- 共享状态容器 ----
# pjsua2 C++ Endpoint 是进程级单例，不支持重建。
# 一旦创建就复用，所有 integration 测试共享同一个实例。
_shared_state = {
    "endpoint": None,  # 共享 SipEndpoint 实例
}


async def _get_shared_endpoint():
    """获取或创建共享的 SipEndpoint 实例

    pjsua2 不支持同一进程内多次构造 Endpoint（C++ 层 crash），
    因此一旦创建就复用，不检查 state。
    同时确保当前线程已向 pjlib 注册。
    """
    if _shared_state["endpoint"] is not None:
        from app.protocol.sip.sip_endpoint import SipEndpoint

        ep = _shared_state["endpoint"]
        SipEndpoint._instance = ep
        return ep

    from app.protocol.sip.sip_endpoint import EndpointConfig, SipEndpoint

    _shared_state["endpoint"] = await SipEndpoint.get_instance(EndpointConfig())
    return _shared_state["endpoint"]


# 是否可导入 pjsua2
pjsua2_available = False
try:
    import pjsua2  # noqa: F401

    pjsua2_available = True
except ImportError:
    pass

requires_pjsua2 = pytest.mark.skipif(
    not pjsua2_available,
    reason="pjsua2 not available",
)


@pytest.fixture(autouse=True)
def reset_sip_endpoint_singleton():
    """每个测试后重置 SipEndpoint 单例，防止跨测试污染

    注意：不重置 _shared_state["endpoint"]，pjsua2 不支持重建
    """
    yield
    from app.protocol.sip.sip_endpoint import SipEndpoint

    SipEndpoint._instance = None


@pytest.fixture(scope="session", autouse=True)
async def shutdown_shared_endpoint():
    """session 结束时显式销毁 pjsua2 Endpoint（2026-11-25 segfault 修复）

    不显式 stop() 时，进程退出阶段 GC 以任意顺序析构模块级对象，
    pjsip worker 线程仍活着 → 解释器退出时段错误（exit 139）。
    stop() 会按 libStopWorkerThreads → 排空 executor → libDestroy
    → thisown=0 → 清理线程注册的顺序安全关闭。
    """
    yield
    ep = _shared_state["endpoint"]
    if ep is not None and getattr(ep, "state", None) is not None:
        from app.protocol.sip.sip_endpoint import EndpointState

        if ep.state == EndpointState.RUNNING:
            try:
                await ep.stop()
            except Exception as e:
                import logging

                logging.getLogger(__name__).warning(
                    "Shared SipEndpoint stop failed at session teardown: %s", e
                )
    _shared_state["endpoint"] = None


@pytest.fixture
def event_loop():
    """提供统一的 event loop"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
async def shared_endpoint():
    """共享 pjsua2 Endpoint 实例（供需要真实 Endpoint 的测试使用）"""
    return await _get_shared_endpoint()


def pytest_collection_modifyitems(config, items):
    """给集成测试添加 asyncio 和 integration marker"""
    for item in items:
        if "integration" in str(item.fspath):
            if inspect.iscoroutinefunction(getattr(item, "obj", None)):
                item.add_marker(pytest.mark.asyncio)
            item.add_marker(pytest.mark.integration)


def pytest_configure(config):
    """IPPBX_GC_DEBUG=1 时，在每次 GC 前盘点仍持有 thisown=1 的
    pjsua2 Account/Call 包装——这是 GC 线程触发 C++ 析构 segfault 的
    直接风险源（2026-11-25 集成测试间歇 exit 139 排查）。"""
    import os

    if os.getenv("IPPBX_GC_DEBUG") != "1":
        return
    import gc

    def _gc_probe(phase, info):
        if phase != "start":
            return
        try:
            from pjsua2 import Account, Call

            risky = []
            for obj in gc.get_objects():
                if type(obj).__name__ in ("Account", "Call", "_MyCall"):
                    pass
                if isinstance(obj, (Account, Call)):
                    if getattr(obj, "thisown", 0):
                        risky.append(type(obj).__name__)
            if risky:
                print(f"\n[PJSUA2-GC-RISK] thisown=1 objects: {risky}", flush=True)
        except Exception:
            pass

    gc.callbacks.append(_gc_probe)
