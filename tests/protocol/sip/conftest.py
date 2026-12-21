"""
SIP 协议单元测试共享 fixtures

OCR-SIP-M9 修复：提供共享 fixture 和 singleton 清理
"""

import asyncio
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---- 共享状态容器 ----
# 使用可变容器而非模块级变量，避免 pytest conftest 导入隔离导致的引用不一致。
# pytest 将 conftest 加载到特殊的 sys.modules 键下，导致
# `import tests.protocol.sip.conftest` 获取到的模块对象与 conftest 内部
# `global` 变量所在的模块不同。可变容器通过引用传递，不受此影响。
_shared_state = {
    "endpoint": None,  # 共享 pjsua2 Endpoint 实例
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


@pytest.fixture(autouse=True)
def reset_sip_endpoint_singleton():
    """每个测试后重置 SipEndpoint 单例，防止跨测试污染"""
    yield
    from app.protocol.sip.sip_endpoint import SipEndpoint

    SipEndpoint._instance = None
    # 注意：不重置 _instance_lock，它在类定义时创建（OCR-SIP-M10）
    # 注意：不重置 _shared_state["endpoint"]，pjsua2 不支持重建


# ---- SIP 消息解析测试共享 fixtures（原 4 个测试文件各自复制） ----


@pytest.fixture
def mock_transport():
    """Mock UDP transport"""
    transport = MagicMock()
    transport.sendto = MagicMock()
    return transport


@pytest.fixture
def caller_client(mock_transport):
    """Caller SipUdpClient with active dialog"""
    from app.protocol.sip.sip_udp_client import SipDialog, SipUdpClient

    client = SipUdpClient()
    client.transport = mock_transport
    client._local_ip = "198.51.100.3"
    client.local_port = 5060
    client._account = "7634999"
    client._registrar_host = "198.51.100.1"
    client._registrar_port = 5060
    client._dialog = SipDialog(
        call_id="test-call-id-001",
        local_tag="caller-tag-001",
        remote_tag="callee-tag-001",
        local_uri="sip:7634999@198.51.100.1",
        remote_uri="sip:7634998@198.51.100.1",
        request_uri="sip:7634998@198.51.100.1:5060",
        local_cseq=1,
    )
    return client


@pytest.fixture
def mock_endpoint():
    """Mock SipEndpoint in mock mode"""
    ep = MagicMock()
    ep.mock_mode = True
    ep.run_in_pjsip_thread = AsyncMock(side_effect=lambda fn, *a, **kw: fn(*a, **kw))
    return ep


@pytest.fixture
def mock_account():
    """Mock account adapter for SipCall"""
    acc = MagicMock()
    acc.is_registered = True
    acc.pjsua_account = None
    return acc


@pytest.fixture
def event_loop():
    """提供统一的 event loop（避免 deprecation warning）"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# ---- IPC 集成测试共享 fixtures ----


@pytest.fixture
def ipc_socket_path():
    """IPC 测试用临时 socket 路径"""
    with tempfile.NamedTemporaryFile(suffix=".sock", delete=True) as f:
        path = f.name
    try:
        os.unlink(path)
    except OSError:
        pass
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
async def ipc_manager(ipc_socket_path):
    """运行中的 SipManager（复用模块级共享 pjsua2 端点）

    自动 mock SipUserAgent.start/register 以绕过真实 SIP 注册。
    白名单限制 registrar 和 target。
    """
    from app.protocol.sip.sip_manager import SipManager
    from app.protocol.sip.sip_user_agent import SipUserAgent

    ep = await _get_shared_endpoint()

    async def mock_start(self_ua):
        self_ua._endpoint = ep

    async def mock_register(self_ua, registrar, username, password):
        self_ua._registered = True
        return True

    with patch.object(SipUserAgent, "start", mock_start), patch.object(
        SipUserAgent, "register", mock_register
    ):
        mgr = SipManager(
            socket_path=ipc_socket_path,
            endpoint=ep,
            allowed_registrars=["198.51.100.1:5060"],
            allowed_targets=["198.51.100.1"],
        )
        await mgr.start()
        yield mgr
        mgr._running = False
        for ua_id in list(mgr.uas.keys()):
            try:
                await mgr.uas[ua_id].shutdown()
            except Exception:
                pass
        mgr.uas.clear()
        await mgr._event_bridge.stop()
        if mgr._server:
            mgr._server.close()
            await mgr._server.wait_closed()
        if os.path.exists(ipc_socket_path):
            os.unlink(ipc_socket_path)


@pytest.fixture
async def ipc_manager_with_call(ipc_socket_path):
    """带 make_call mock 的 SipManager（白名单限制）"""
    from app.protocol.sip.sip_manager import SipManager
    from app.protocol.sip.sip_user_agent import SipUserAgent

    ep = await _get_shared_endpoint()

    async def mock_start(self_ua):
        self_ua._endpoint = ep

    async def mock_register(self_ua, registrar, username, password):
        self_ua._registered = True
        return True

    async def mock_make_call(self_ua, to_uri, call_id=None):
        mock_call_id = f"call-{self_ua.ua_id}-{to_uri}"
        self_ua._call_id = mock_call_id
        self_ua._default_call_id = mock_call_id
        return mock_call_id

    with patch.object(SipUserAgent, "start", mock_start), patch.object(
        SipUserAgent, "register", mock_register
    ), patch.object(SipUserAgent, "make_call", mock_make_call):
        mgr = SipManager(
            socket_path=ipc_socket_path,
            endpoint=ep,
            allowed_registrars=["198.51.100.1:5060"],
            allowed_targets=["198.51.100.1"],
        )
        await mgr.start()
        yield mgr
        mgr._running = False
        for ua_id in list(mgr.uas.keys()):
            try:
                await mgr.uas[ua_id].shutdown()
            except Exception:
                pass
        mgr.uas.clear()
        await mgr._event_bridge.stop()
        if mgr._server:
            mgr._server.close()
            await mgr._server.wait_closed()
        if os.path.exists(ipc_socket_path):
            os.unlink(ipc_socket_path)


@pytest.fixture
async def ipc_manager_no_whitelist(ipc_socket_path):
    """无白名单限制的 SipManager（用于多客户端并发测试）"""
    from app.protocol.sip.sip_manager import SipManager
    from app.protocol.sip.sip_user_agent import SipUserAgent

    ep = await _get_shared_endpoint()

    async def mock_start(self_ua):
        self_ua._endpoint = ep

    async def mock_register(self_ua, registrar, username, password):
        self_ua._registered = True
        return True

    with patch.object(SipUserAgent, "start", mock_start), patch.object(
        SipUserAgent, "register", mock_register
    ):
        mgr = SipManager(socket_path=ipc_socket_path, endpoint=ep)
        await mgr.start()
        yield mgr
        mgr._running = False
        for ua_id in list(mgr.uas.keys()):
            try:
                await mgr.uas[ua_id].shutdown()
            except Exception:
                pass
        mgr.uas.clear()
        await mgr._event_bridge.stop()
        if mgr._server:
            mgr._server.close()
            await mgr._server.wait_closed()
        if os.path.exists(ipc_socket_path):
            os.unlink(ipc_socket_path)


@pytest.fixture
async def ipc_manager_no_mock(ipc_socket_path):
    """无 mock 的 SipManager（用于错误处理测试）"""
    from app.protocol.sip.sip_manager import SipManager

    ep = await _get_shared_endpoint()
    mgr = SipManager(socket_path=ipc_socket_path, endpoint=ep)
    await mgr.start()
    yield mgr
    mgr._running = False
    if mgr._server:
        mgr._server.close()
        await mgr._server.wait_closed()
    if os.path.exists(ipc_socket_path):
        os.unlink(ipc_socket_path)


@pytest.fixture
async def ipc_endpoint():
    """共享 pjsua2 Endpoint 实例（供需要直接构造 SipManager 的测试使用）"""
    return await _get_shared_endpoint()
