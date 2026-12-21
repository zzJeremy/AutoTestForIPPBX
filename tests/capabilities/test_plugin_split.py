"""能力插件拆分后的单元测试（M12）

sip_terminal_plugin / ssh_plugin / web_page_plugin 拆分前后已在模拟环境下做随机对比
（SIP 20000 组、SSH 8000 组、Web 8000 组）：返回值、异常、调用序列与日志全部一致。
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.capabilities.sip_terminal_plugin import SipTerminalPlugin
from app.capabilities.ssh_parsers import PingStats, parse_ntpq_peers, parse_ping_stats
from app.capabilities.ssh_plugin import SshPlugin
from app.capabilities.web_page_plugin import WebPagePlugin

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# dispatch 表与对外动作一致
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "plugin_cls, table",
    [
        (SipTerminalPlugin, "_MANAGER_HANDLERS"),
        (SipTerminalPlugin, "_UDP_HANDLERS"),
        (SshPlugin, "_HANDLERS"),
        (WebPagePlugin, "_HANDLERS"),
    ],
)
def test_dispatch_tables_point_to_existing_methods(plugin_cls, table):
    for action, method in getattr(plugin_cls, table).items():
        assert callable(getattr(plugin_cls, method, None)), f"{action} → {method}"


def test_sip_tables_cover_supported_actions():
    plugin = SipTerminalPlugin()
    assert set(plugin.supported_actions) <= set(SipTerminalPlugin._MANAGER_HANDLERS)
    assert set(SipTerminalPlugin._UDP_HANDLERS) == SipTerminalPlugin._UDP_SUPPORTED_ACTIONS


def test_ssh_declared_actions_match_handlers():
    plugin = SshPlugin()
    assert set(plugin.supported_actions) == set(SshPlugin._HANDLERS)


@pytest.mark.parametrize("plugin_cls", [SshPlugin, WebPagePlugin])
async def test_unknown_action_raises(plugin_cls):
    with pytest.raises(ValueError, match="Unsupported action: nope"):
        await plugin_cls().execute("nope")


# ---------------------------------------------------------------------------
# SipTerminalPlugin
# ---------------------------------------------------------------------------

def _sip(client=None, udp=None):
    plugin = SipTerminalPlugin()
    plugin._client = client
    plugin._udp_client = udp
    return plugin


async def test_sip_resolve_credentials_fxs_and_fallback():
    plugin = _sip()
    plugin._get_fxs_credentials = AsyncMock(return_value={"fxs_account": "7631000", "password": "fxs"})
    assert await plugin._resolve_sip_credentials("631000", "pw") == ("7631000", "fxs")

    plugin._get_fxs_credentials = AsyncMock(return_value=None)
    assert await plugin._resolve_sip_credentials("634997", "pw") == ("634997", "pw")

    plugin._get_fxs_credentials = AsyncMock(side_effect=RuntimeError("db"))
    assert await plugin._resolve_sip_credentials("634997", "pw") == ("634997", "pw")


async def test_sip_resolve_credentials_487_uses_num_account_password():
    """平台 SIP UA 号段 487xxx 的密码以 num_account 为准，不带固定默认密码。"""
    plugin = _sip()
    plugin._get_fxs_credentials = AsyncMock(
        return_value={"fxs_account": "487123", "password": "db-pw-16chars"}
    )
    assert await plugin.resolve_register_credentials("487123", "1234") == (
        "487123",
        "db-pw-16chars",
    )


async def test_sip_create_terminal_idempotent_reuses_registered():
    client = MagicMock()
    client.create_terminal = AsyncMock(side_effect=RuntimeError("UA 633001 already exists"))
    client.get_status = AsyncMock(return_value={"registered": True})
    client.destroy_terminal = AsyncMock()

    ua = await _sip(client)._create_terminal_idempotent("633001", "pw", "reg", "633001")

    assert ua == "633001"
    client.destroy_terminal.assert_not_awaited()


async def test_sip_create_terminal_idempotent_recreates_unregistered():
    client = MagicMock()
    client.create_terminal = AsyncMock(side_effect=[RuntimeError("already exists"), "633001"])
    client.get_status = AsyncMock(return_value={"registered": False})
    client.destroy_terminal = AsyncMock()

    assert await _sip(client)._create_terminal_idempotent("633001", "pw", "reg", "u") == "633001"
    client.destroy_terminal.assert_awaited_once_with("633001")


async def test_sip_create_terminal_other_error_propagates():
    client = MagicMock()
    client.create_terminal = AsyncMock(side_effect=RuntimeError("403 forbidden"))
    with pytest.raises(RuntimeError, match="403"):
        await _sip(client)._create_terminal_idempotent("633001", "pw", "reg", "u")


async def test_sip_wait_registered(monkeypatch):
    import app.capabilities.sip_terminal_plugin as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock())
    client = MagicMock()
    client.get_status = AsyncMock(side_effect=[RuntimeError("x"), {"status": "registering"}, {"status": "registered"}])
    assert await _sip(client)._wait_registered("u", attempts=5, poll_interval=0.1) is True
    assert client.get_status.await_count == 3

    client.get_status = AsyncMock(return_value={"registered": False})
    assert await _sip(client)._wait_registered("u", attempts=2, poll_interval=0.1) is False


async def test_sip_ua_not_found_reregisters_and_retries():
    plugin = _sip(client=MagicMock())
    plugin._terminals["633001"] = {"extension": "633001", "registrar": "r", "password": "pw"}
    plugin._reregister_ua_if_cached = AsyncMock(return_value=True)
    plugin._hangup = AsyncMock(side_effect=[RuntimeError("SipManager error: UA 633001 not found"), {"ok": 1}])

    assert await plugin.execute("hangup", ua_id="633001") == {"ok": 1}
    plugin._reregister_ua_if_cached.assert_awaited_once_with("633001")


async def test_sip_setup_syncs_device_registrar_to_sip_manager(monkeypatch):
    """设备级 registrar 必须在 setup 时同步给 SipManager 服务白名单。

    回归 EXEC-20261129132653-216d45：本地白名单放行、服务端拒绝导致 10 例 error。
    """
    from types import SimpleNamespace

    settings = SimpleNamespace(
        sip_registrar="198.51.100.6,198.51.100.1",
        sip_client_pool_size=5,
        sip_socket_path="/tmp/test-sip.sock",
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)

    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.add_allowed_registrars = AsyncMock(return_value={"added": []})
    monkeypatch.setattr(
        "app.capabilities.sip_terminal_plugin.SipClient", lambda **kwargs: fake_client
    )

    plugin = SipTerminalPlugin()
    await plugin.setup(device_config={
        "sip_registrar": "198.51.100.21:5060",
        "ip_address": "198.51.100.21",
    })

    assert "198.51.100.21:5060" in plugin._allowed_registrars
    fake_client.add_allowed_registrars.assert_awaited_once_with([
        "198.51.100.6", "198.51.100.1", "198.51.100.21:5060",
    ])


async def test_sip_manager_unavailable_falls_back_to_udp(monkeypatch):
    import app.capabilities.sip_terminal_plugin as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock())
    plugin = _sip(client=MagicMock(), udp=MagicMock())
    plugin._try_reconnect_sip_manager = AsyncMock()
    plugin._client._connected = False
    plugin._hangup = AsyncMock(side_effect=RuntimeError("SipManager not available"))
    plugin._execute_udp = AsyncMock(return_value={"status": "hung_up"})

    assert await plugin.execute("hangup", ua_id="633001") == {"status": "hung_up"}
    assert plugin._try_reconnect_sip_manager.await_count == 3


async def test_sip_manager_unavailable_without_udp_raises(monkeypatch):
    import app.capabilities.sip_terminal_plugin as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock())
    plugin = _sip(client=MagicMock())
    plugin._try_reconnect_sip_manager = AsyncMock()
    plugin._client._connected = False
    plugin._dtmf = AsyncMock(side_effect=RuntimeError("SipManager not available"))

    with pytest.raises(RuntimeError, match="SipManager not available after 3 retries for action 'dtmf'"):
        await plugin.execute("dtmf", ua_id="633001", digits="1")


async def test_sip_udp_unsupported_action():
    plugin = _sip(udp=MagicMock())
    plugin._try_reconnect_sip_manager = AsyncMock()
    with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
        await plugin.execute("dtmf", ua_id="633001")
    assert plugin._udp_fallback_count == 1


async def test_sip_udp_registrar_fallback(monkeypatch):
    from types import SimpleNamespace

    import app.config as config

    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(sip_registrar="198.51.100.45"))
    assert SipTerminalPlugin._udp_registrar({"registrar": "r"}, "m") == "r"
    assert SipTerminalPlugin._udp_registrar({}, "m") == "198.51.100.45"
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(sip_registrar=""))
    with pytest.raises(ValueError, match="^m$"):
        SipTerminalPlugin._udp_registrar({}, "m")


# ---------------------------------------------------------------------------
# SSH 输出解析
# ---------------------------------------------------------------------------

NTPQ = """     remote           refid      st t when poll reach   delay   offset  jitter
==============================================================================
*ntp1.example.com .GPS.  1 u   10   64  377    1.234    0.100   0.010
+198.51.100.47        .PPS.   2 u    1   64    1    0.000    0.000   0.000
-198.51.100.48        .PPS.   2 u    1   64    1    0.000    0.000   0.000
"""


def test_parse_ntpq_peers():
    peers, synced = parse_ntpq_peers(NTPQ)
    assert synced == "ntp1.example.com"
    assert [p["remote"] for p in peers] == ["ntp1.example.com", "198.51.100.47", "198.51.100.48"]
    assert peers[0]["synchronized"] and peers[1]["candidate"] and not peers[2]["candidate"]


def test_parse_ntpq_no_sync():
    assert parse_ntpq_peers("") == ([], "")
    peers, synced = parse_ntpq_peers("+198.51.100.47 x\n")
    assert synced == "" and len(peers) == 1


@pytest.mark.parametrize(
    "stdout, expected",
    [
        (
            "4 packets transmitted, 4 received, 0% packet loss, time 3003ms\n"
            "rtt min/avg/max/mdev = 0.1/0.2/0.3/0.0 ms",
            PingStats(4, 4, 0.0, 0.1, 0.2, 0.3),
        ),
        ("3 packets transmitted, 1 received, 66.7% packet loss", PingStats(3, 1, 66.7, 0.0, 0.0, 0.0)),
        ("2 packets transmitted, 0 received", PingStats(2, 0, 100.0)),
        ("round-trip min/avg/max = 1.5/2.5/3.5 ms", PingStats(0, 0, 100.0, 1.5, 2.5, 3.5)),
        ("garbage", PingStats()),
    ],
)
def test_parse_ping_stats(stdout, expected):
    assert parse_ping_stats(stdout) == expected


# ---------------------------------------------------------------------------
# SSH 备份检查（两条 ls 路径合并后）
# ---------------------------------------------------------------------------

def _ssh(validate, stdout="", exit_code=0):
    plugin = SshPlugin()
    plugin._validate_command = MagicMock(side_effect=validate)
    plugin._execute_command = AsyncMock(return_value={"stdout": stdout, "exit_code": exit_code})
    return plugin


async def test_backup_wildcard_path():
    plugin = _ssh([True], stdout="/var/b/backup_20261123.tar\n")
    assert await plugin._verify_backup_exists(host="h", date="2026-11-23", backup_dir="/var/b") is True
    assert plugin._execute_command.await_args.kwargs["command"] == "ls /var/b/*20261123*"


async def test_backup_wildcard_no_match():
    plugin = _ssh([True], exit_code=2)
    assert await plugin._verify_backup_exists(host="h", date="20261123", backup_dir="/var/b") is False


async def test_backup_plain_ls_fallback():
    plugin = _ssh([False, True], stdout="a\nbackup_20261123.tar\n")
    assert await plugin._verify_backup_exists(host="h", date="20261123", backup_dir="/var/b") is True
    assert plugin._execute_command.await_args.kwargs["command"] == "ls /var/b"

    plugin = _ssh([False, True], stdout="a\n")
    assert await plugin._verify_backup_exists(host="h", date="20261123", backup_dir="/var/b") is False


async def test_backup_both_commands_rejected():
    plugin = _ssh([False, False])
    assert await plugin._verify_backup_exists(host="h", date="20261123", backup_dir="/var/b") is False
    plugin._execute_command.assert_not_awaited()


# ---------------------------------------------------------------------------
# WebPagePlugin 共用流程
# ---------------------------------------------------------------------------

async def test_web_open_and_login():
    plugin = WebPagePlugin()
    plugin._launch = AsyncMock(return_value={"page_id": "p1"})
    plugin._login = AsyncMock()

    assert await plugin._open_and_login("http://pbx", "u", "p") == "p1"
    plugin._login.assert_awaited_once_with(page_id="p1", url="http://pbx/pbx/views/login", username="u", password="p")


async def test_web_wait_healthy(monkeypatch):
    import app.capabilities.web_page_plugin as mod

    sleep = AsyncMock()
    monkeypatch.setattr(mod.asyncio, "sleep", sleep)
    plugin = WebPagePlugin()
    plugin._navigate = AsyncMock(side_effect=[RuntimeError("down"), None, None])
    page = MagicMock(title=AsyncMock(side_effect=["", "IPPBX"]))

    assert await plugin._wait_healthy("p1", page, "http://pbx") is True
    sleep.assert_awaited_once_with(10)  # 只有导航异常才等待


async def test_web_wait_healthy_gives_up(monkeypatch):
    import app.capabilities.web_page_plugin as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock())
    plugin = WebPagePlugin()
    plugin._navigate = AsyncMock(side_effect=RuntimeError("down"))
    assert await plugin._wait_healthy("p1", MagicMock(), "http://pbx", attempts=3) is False
    assert plugin._navigate.await_count == 3


# ---------------------------------------------------------------------------
# WebPagePlugin 运维流程页面清理（K-4）
# ---------------------------------------------------------------------------


def _add_web_page(pages, page_id):
    checkbox = MagicMock(is_checked=AsyncMock(return_value=True))
    page = MagicMock(
        close=AsyncMock(),
        query_selector=AsyncMock(return_value=checkbox),
        wait_for_selector=AsyncMock(return_value=object()),
    )
    pages[page_id] = page
    return page


def _web_operation_plugin():
    plugin = WebPagePlugin()
    pages = {}
    plugin._pages = pages
    main_page = _add_web_page(pages, "main")
    plugin._open_and_login = AsyncMock(return_value="main")
    plugin._navigate = AsyncMock()
    plugin._click = AsyncMock()
    plugin._fill = AsyncMock()
    plugin._wait_healthy = AsyncMock(return_value=True)
    return plugin, pages, main_page


@pytest.mark.parametrize("close_fails", [False, True])
async def test_web_open_and_login_closes_page_when_login_fails(close_fails, caplog):
    plugin = WebPagePlugin()
    pages = {}
    plugin._pages = pages
    page = _add_web_page(pages, "p1")
    if close_fails:
        page.close.side_effect = RuntimeError("close failed")
    plugin._launch = AsyncMock(return_value={"page_id": "p1"})
    plugin._login = AsyncMock(side_effect=RuntimeError("bad credentials"))

    with pytest.raises(RuntimeError, match="bad credentials"):
        await plugin._open_and_login("http://pbx", "u", "p")

    page.close.assert_awaited_once_with()
    if close_fails:
        assert "Failed to close page p1" in caplog.text
    else:
        assert pages == {}


@pytest.mark.parametrize("healthy", [True, False])
@pytest.mark.parametrize("close_fails", [False, True])
async def test_web_upload_firmware_closes_after_health_check(healthy, close_fails, caplog):
    plugin, pages, main_page = _web_operation_plugin()
    main_page.set_input_files = AsyncMock()
    main_page.wait_for_selector = AsyncMock()
    if close_fails:
        main_page.close.side_effect = RuntimeError("close failed")

    async def check_health(*args, **kwargs):
        main_page.close.assert_not_awaited()
        return healthy

    plugin._wait_healthy = AsyncMock(side_effect=check_health)

    result = await plugin._upload_firmware(file_path=__file__, url="http://pbx", reboot_wait=0)

    assert result is healthy
    plugin._wait_healthy.assert_awaited_once()
    main_page.close.assert_awaited_once_with()
    if close_fails:
        assert "Failed to close page main" in caplog.text
    else:
        assert pages == {}


async def test_web_upload_firmware_closes_page_on_operation_failure():
    plugin, pages, main_page = _web_operation_plugin()
    plugin._navigate = AsyncMock(side_effect=RuntimeError("navigation failed"))

    assert await plugin._upload_firmware(file_path=__file__, url="http://pbx", reboot_wait=0) is False

    main_page.close.assert_awaited_once_with()
    assert pages == {}


@pytest.mark.parametrize("login_succeeds", [True, False])
@pytest.mark.parametrize("close_failure_page", [None, "main", "verify"])
async def test_web_factory_reset_closes_both_pages_after_verification(
    login_succeeds, close_failure_page, caplog
):
    plugin, pages, main_page = _web_operation_plugin()
    verify_pages = {}

    async def launch_verify(**kwargs):
        verify_pages["page"] = _add_web_page(pages, "verify")
        if close_failure_page == "verify":
            verify_pages["page"].close.side_effect = RuntimeError("close failed")
        return {"page_id": "verify"}

    async def verify_login(**kwargs):
        pages["main"].close.assert_not_awaited()
        pages["verify"].close.assert_not_awaited()
        if not login_succeeds:
            raise RuntimeError("default credentials rejected")

    plugin._launch = AsyncMock(side_effect=launch_verify)
    plugin._login = AsyncMock(side_effect=verify_login)
    if close_failure_page == "main":
        main_page.close.side_effect = RuntimeError("close failed")

    result = await plugin._factory_reset(
        url="http://pbx",
        username="u",
        password="p",
        default_username="factory-user",
        default_password="factory-password",
        reboot_wait=0,
    )

    assert result is login_succeeds
    plugin._login.assert_awaited_once_with(
        page_id="verify",
        url="http://pbx/pbx/views/login",
        username="factory-user",
        password="factory-password",
    )
    main_page.close.assert_awaited_once_with()
    verify_pages["page"].close.assert_awaited_once_with()
    if close_failure_page:
        assert f"Failed to close page {close_failure_page}" in caplog.text
    else:
        assert pages == {}


async def test_web_factory_reset_closes_main_page_on_operation_failure():
    plugin, pages, main_page = _web_operation_plugin()
    plugin._click = AsyncMock(side_effect=RuntimeError("reset button missing"))
    plugin._launch = AsyncMock()

    assert await plugin._factory_reset(url="http://pbx", reboot_wait=0) is False

    plugin._launch.assert_not_awaited()
    main_page.close.assert_awaited_once_with()
    assert pages == {}


@pytest.mark.parametrize("operation_succeeds", [True, False])
@pytest.mark.parametrize("close_fails", [False, True])
async def test_web_enable_mirror_closes_page_without_changing_result(
    operation_succeeds, close_fails, caplog
):
    plugin, pages, main_page = _web_operation_plugin()
    if not operation_succeeds:
        plugin._fill.side_effect = RuntimeError("interface input missing")
    if close_fails:
        main_page.close.side_effect = RuntimeError("close failed")

    result = await plugin._enable_mirror(
        interface="eth0", url="http://pbx", apply_wait=0
    )

    assert result is operation_succeeds
    main_page.close.assert_awaited_once_with()
    if close_fails:
        assert "Failed to close page main" in caplog.text
    else:
        assert pages == {}
