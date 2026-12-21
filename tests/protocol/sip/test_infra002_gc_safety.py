"""
INFRA-002 回归测试：SipManager pjsua2 线程断言崩溃（GC 安全 / teardown 临界区）

根因：pjsua2 C++ 包装对象（Call / Account / Endpoint）在 pjlib 未知线程
（通常是 asyncio 事件循环线程）上被 Python GC 析构，或 Endpoint.stop()
在 libDestroy 后立刻清空线程注册表导致迟到回调在 "unknown" 线程触碰 pjlib，
触发 os_core_unix.c:975 / pjsua_call.c:2739 断言 → SIGABRT / core-dump。

这些测试不依赖真实设备，仅验证对象生命周期的线程归属与 teardown 顺序。
"""

import asyncio
import gc
import threading

import pytest

from app.protocol.sip.sip_endpoint import (
    EndpointState,
    SipEndpoint,
    _cleanup_thread_registration,
    _is_registered_pjsip_thread,
)


class TestThreadRegistrationGuard:
    """_is_registered_pjsip_thread 守卫"""

    def test_unregistered_thread_returns_false(self):
        # 干净状态：当前线程（测试线程）不应在注册表中
        _cleanup_thread_registration()
        assert _is_registered_pjsip_thread() is False

    def test_registered_thread_returns_true(self):
        # 模拟已注册：直接写入模块级集合
        import app.protocol.sip.sip_endpoint as ep_mod
        tid = threading.get_ident()
        ep_mod._registered_thread_ids.add(tid)
        try:
            assert _is_registered_pjsip_thread() is True
        finally:
            ep_mod._registered_thread_ids.discard(tid)


class TestSipCallGcSafety:
    """SipCall._pjsip_call 的 GC 安全（不依赖真实 pjsua2）"""

    def _make_call(self, mock_mode=True):
        from app.protocol.sip.sip_call import SipCall

        class _FakeEndpoint:
            state = EndpointState.RUNNING

            async def run_in_pjsip_thread(self, fn, *a, **k):
                # 模拟：真实模式下 fn 在 pjsip 线程执行
                return fn(*a, **k)

        class _FakeAccount:
            is_registered = True

            @property
            def pjsua_account(self):
                return object()

        ep = _FakeEndpoint()
        ep.mock_mode = mock_mode
        call = SipCall(
            ua_id="633001",
            call_id="test-call",
            endpoint=ep,
            account=_FakeAccount(),
        )
        return call

    def test_cleanup_sets_thisown_and_no_crash_on_unregistered_thread(self):
        """在任意（未注册）线程上调用 _cleanup 不应触发 pjlib 断言

        关键不变量：_cleanup 必须先置 thisown=0 再决定是否 del，
        且绝不在未注册线程上执行 C++ 析构。这里用 mock 的 pjsua2 对象
        模拟 _pjsip_call，验证 _cleanup 不抛异常、对象引用被清空。
        """
        call = self._make_call()

        # 用一个普通 object 模拟 pjsua2 Call（无 thisown 属性也没关系）
        class _FakePjsipCall:
            pass

        fake = _FakePjsipCall()
        call._pjsip_call = fake

        # 在未注册线程（当前测试线程）上调用
        _cleanup_thread_registration()
        call._cleanup()

        # 引用应被清空
        assert call._pjsip_call is None

    def test_cleanup_releases_on_registered_thread(self):
        """已在 pjsip 注册线程上时，_cleanup 应确定性释放对象"""
        call = self._make_call(mock_mode=False)
        released = {}

        class _FakePjsipCall:
            def __del__(self):
                released["del"] = True

        fake = _FakePjsipCall()
        call._pjsip_call = fake

        # 模拟当前线程已注册
        import app.protocol.sip.sip_endpoint as ep_mod
        tid = threading.get_ident()
        ep_mod._registered_thread_ids.add(tid)
        try:
            call._cleanup()
        finally:
            ep_mod._registered_thread_ids.discard(tid)

        assert call._pjsip_call is None
        # 已注册线程：应执行 del（对象被释放）。
        # 必须丢弃本地 fake 引用，否则 refcount>0 不触发 __del__。
        del fake
        # _cleanup 内的 del call 已发生，这里再 gc 兜底
        gc.collect()
        assert released.get("del") is True

    def test_gc_on_unregistered_thread_is_safe(self):
        """模拟 GC 在 asyncio 线程上回收带 __del__ 守卫的 Call 包装

        用 _PjsipCall 的真实子类（若有 pjsua2）验证：
        __del__ 设置 thisown=0 不会在该线程触发 pjlib 调用。
        """
        from app.protocol.sip.sip_call import _PjsipCall

        # 仅当 pjsua2 可用时测试真实子类；否则用等价行为校验
        if _PjsipCall is object or not hasattr(_PjsipCall, "__del__"):
            pytest.skip("pjsua2 not available, _PjsipCall is placeholder")

        # 构造一个最小 owner
        class _Owner:
            def _handle_call_state(self, prm):
                pass

            def _handle_tsx_state(self, prm):
                pass

            def _handle_media_state(self, prm):
                pass

            def _handle_transfer_status(self, prm):
                pass

        # 需要一个真实 pjsua2.Account 作为 Call 的构造参数
        pjsua2 = pytest.importorskip("pjsua2")
        acc = pjsua2.Account()

        # 在未注册线程上触发 __del__，不应 abort
        _cleanup_thread_registration()
        inst = _PjsipCall(_Owner(), acc, -1)
        # 强制丢弃引用并 GC（GC 在任意线程上运行都安全，因 __del__ 置 thisown=0）
        del inst
        gc.collect()
        # 若到达此处未崩溃（不触发 pj_thread_this 断言），即通过


class TestEndpointTeardownOrder:
    """SipEndpoint.stop() teardown 临界区顺序"""

    @pytest.mark.asyncio
    async def test_stop_drains_before_clearing_threads(self):
        """stop() 必须在 libDestroy 之后、清空线程注册表之前完成排空

        验证：_drain_executor 被调用（sentinel 任务执行），且
        _cleanup_thread_registration 在 _drain_executor 之后发生。
        """
        # 非 mock 模式才能走到真实 teardown 分支（含 _drain_executor）
        ep = SipEndpoint(mock_mode=False)
        ep._state = EndpointState.RUNNING
        # 用一个哨兵对象模拟底层 pjsua2 Endpoint，避免真正初始化 pjlib
        ep._ep = object()

        order = []

        # 替换 _drain_executor 记录调用顺序（不再真正 sleep）
        async def fake_drain():
            order.append("drain")
            await asyncio.sleep(0)

        # 替换 _cleanup_thread_registration 以记录顺序
        import app.protocol.sip.sip_endpoint as ep_mod
        orig_cleanup = ep_mod._cleanup_thread_registration

        def spy_cleanup():
            order.append("cleanup_threads")
            orig_cleanup()

        # run_in_pjsip_thread / libStopWorkerThreads / libDestroy 都用假实现
        async def fake_run_in_thread(fn, *a, **k):
            return fn(*a, **k)

        ep._drain_executor = fake_drain
        ep.run_in_pjsip_thread = fake_run_in_thread
        ep_mod._cleanup_thread_registration = spy_cleanup
        try:
            await ep.stop()
        finally:
            ep_mod._cleanup_thread_registration = orig_cleanup

        # 顺序必须是：先 drain，后 cleanup_threads
        assert order == ["drain", "cleanup_threads"], order
        assert ep.state == EndpointState.STOPPED


class TestCallbackLivenessGuard:
    """回调入口在 Endpoint 停止后应为 no-op"""

    def test_sipcall_handlers_skip_when_endpoint_not_running(self):
        from app.protocol.sip.sip_call import SipCall

        class _FakeEndpointStopped:
            mock_mode = False
            state = EndpointState.STOPPED  # 已停止

            async def run_in_pjsip_thread(self, fn, *a, **k):
                return fn(*a, **k)

        call = SipCall(
            ua_id="633001", call_id="c1",
            endpoint=_FakeEndpointStopped(),
            account=None,
        )

        # 各回调应直接 return（no-op），不触碰 pjsua2
        # 用普通对象模拟 prm，验证不触发任何 pjlib 访问
        class _Prm:
            pass

        call._handle_call_state(_Prm())      # 不应抛异常
        call._handle_tsx_state(_Prm())        # 不应抛异常
        call._handle_media_state(_Prm())      # 不应抛异常
        assert call._pjsip_call is None
