"""Device selection to runtime configuration regression tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.errors import InvalidInputError, NotFoundError
from app.models.device import DeviceStatus, DeviceType
from app.security.device_credentials import UnrecoverableDevicePasswordError
from app.services.device_config import (
    resolve_case_device_config,
    resolve_current_device_config,
    resolve_device_config,
)

pytestmark = pytest.mark.unit


def _device(**overrides):
    values = dict(
        id=7,
        name="PBX-1",
        device_type=DeviceType.IPPBX,
        ip_address="192.0.2.10",
        port=5061,
        sip_user="1001",
        sip_extension="1001",
        web_url="https://pbx.example",
        web_user="admin",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _repo(device=None, credentials=None):
    repo = MagicMock()
    repo.get = AsyncMock(return_value=device)
    repo.decrypt_credentials = MagicMock(
        return_value=credentials or {"sip_password": None, "web_password": None}
    )
    return repo


async def test_no_device_selection_preserves_explicit_config_without_db_lookup():
    repo = _repo()
    explicit = {"registrar": "198.51.100.20:5060"}

    result = await resolve_device_config(repo, device_id=None, overrides=explicit)

    assert result == explicit
    assert result is not explicit
    repo.get.assert_not_awaited()
    repo.decrypt_credentials.assert_not_called()


async def test_no_device_selection_keeps_empty_config_compatibility():
    assert await resolve_device_config(_repo(), device_id=None, overrides={}) is None


async def test_device_selection_resolves_addresses_and_decrypted_credentials():
    device = _device()
    repo = _repo(
        device,
        {"sip_password": "sip-secret", "web_password": "web-secret"},
    )

    result = await resolve_device_config(repo, device_id=7)

    repo.get.assert_awaited_once_with(7)
    repo.decrypt_credentials.assert_called_once_with(device, include_sip=True, include_web=True)
    assert result == {
        "device_id": 7,
        "device_name": "PBX-1",
        "device_type": "ippbx",
        "ip_address": "192.0.2.10",
        "target_ip": "192.0.2.10",
        "ip": "192.0.2.10",
        "port": 5061,
        "target_port": 5061,
        "sip_port": 5061,
        "registrar": "192.0.2.10:5061",
        "sip_registrar": "192.0.2.10:5061",
        "sip_user": "1001",
        "sip_username": "1001",
        "sip_extension": "1001",
        "sip_password": "sip-secret",
        "web_url": "https://pbx.example",
        "web_user": "admin",
        "web_username": "admin",
        "web_password": "web-secret",
    }


async def test_explicit_device_config_fields_override_resolved_values():
    repo = _repo(
        _device(),
        {"sip_password": "db-sip", "web_password": "db-web"},
    )
    explicit = {
        "ip_address": "198.51.100.30",
        "port": 5090,
        "registrar": "198.51.100.30:5090",
        "sip_password": "explicit-sip",
        "web_password": "explicit-web",
        "custom_option": True,
    }

    result = await resolve_device_config(repo, device_id=7, overrides=explicit)

    assert result["ip_address"] == "198.51.100.30"
    assert result["port"] == 5090
    assert result["registrar"] == "198.51.100.30:5090"
    assert result["sip_password"] == "explicit-sip"
    assert result["web_password"] == "explicit-web"
    assert result["custom_option"] is True
    assert explicit["sip_password"] == "explicit-sip"
    assert "device_id" not in explicit
    repo.decrypt_credentials.assert_called_once_with(
        repo.get.return_value,
        include_sip=False,
        include_web=False,
    )


async def test_generic_password_override_also_skips_sip_decryption():
    repo = _repo(_device(), {"sip_password": "db-sip", "web_password": "db-web"})

    result = await resolve_device_config(
        repo,
        device_id=7,
        overrides={"password": "explicit-generic"},
    )

    assert result["password"] == "explicit-generic"
    repo.decrypt_credentials.assert_called_once_with(
        repo.get.return_value,
        include_sip=False,
        include_web=True,
    )


async def test_missing_selected_device_is_a_not_found_error():
    with pytest.raises(NotFoundError, match="Device 99 not found"):
        await resolve_device_config(_repo(None), device_id=99)


async def test_unrecoverable_hash_is_not_silently_replaced():
    repo = _repo(_device())
    repo.decrypt_credentials.side_effect = UnrecoverableDevicePasswordError(
        "Device SIP password is stored only as a one-way hash"
    )

    with pytest.raises(UnrecoverableDevicePasswordError, match="one-way hash"):
        await resolve_device_config(repo, device_id=7)


async def test_explicit_secret_override_allows_legacy_hash_only_row():
    repo = _repo(_device(), {"sip_password": None, "web_password": None})

    result = await resolve_device_config(
        repo,
        device_id=7,
        overrides={"sip_password": "replacement", "web_password": "replacement-web"},
    )

    assert result["sip_password"] == "replacement"
    assert result["web_password"] == "replacement-web"


async def test_defaults_derive_sip_account_and_web_url():
    device = _device(
        port=None,
        sip_user=None,
        sip_extension="2002",
        web_url=None,
        status=DeviceStatus.OFFLINE,
    )

    result = await resolve_device_config(_repo(device), device_id=7)

    assert result["port"] == 5060
    assert result["sip_user"] == "2002"
    assert result["sip_username"] == "2002"
    assert result["sip_registrar"] == "192.0.2.10:5060"
    assert result["web_url"] == "http://192.0.2.10"


async def test_ipv6_registrar_is_bracketed():
    device = _device(ip_address="2001:db8::10", port=5062)

    result = await resolve_device_config(_repo(device), device_id=7)

    assert result["registrar"] == "[2001:db8::10]:5062"
    assert result["sip_registrar"] == "[2001:db8::10]:5062"


async def test_current_device_config_uses_the_only_device():
    device = _device()
    repo = _repo(device, {"sip_password": "sip-secret", "web_password": "web-secret"})
    repo.list = AsyncMock(return_value=([device], 1))

    result = await resolve_current_device_config(repo)

    repo.list.assert_awaited_once_with(page=1, page_size=2)
    repo.get.assert_awaited_once_with(7)
    assert result["device_id"] == 7
    assert result["sip_registrar"] == "192.0.2.10:5061"


async def test_current_device_config_rejects_missing_device():
    repo = _repo()
    repo.list = AsyncMock(return_value=([], 0))

    with pytest.raises(InvalidInputError, match="未配置被测设备"):
        await resolve_current_device_config(repo)

    repo.get.assert_not_awaited()


async def test_current_device_config_rejects_multiple_devices_without_selection():
    repo = _repo()
    repo.list = AsyncMock(return_value=([_device(), _device(id=8)], 2))

    with pytest.raises(InvalidInputError, match="多台被测设备"):
        await resolve_current_device_config(repo)

    repo.get.assert_not_awaited()


async def test_case_device_config_binds_caller_and_cross_callee():
    """用例绑定主叫+被叫设备：顶层=主叫侧，嵌套 callee_device=被叫侧。"""
    caller = _device()
    callee = _device(id=9, ip_address="192.0.2.20", port=5060)
    repo = _repo(caller, {"sip_password": "sip-a", "web_password": None})
    repo.get = AsyncMock(side_effect=lambda id: {7: caller, 9: callee}.get(id))

    case = SimpleNamespace(caller_device_id=7, callee_device_id=9)

    result = await resolve_case_device_config(repo, case, default_config={"device_id": 99})

    assert result["device_id"] == 7
    assert result["sip_registrar"] == "192.0.2.10:5061"
    assert result["callee_device"]["device_id"] == 9
    assert result["callee_device"]["sip_registrar"] == "192.0.2.20:5060"


async def test_case_device_config_same_callee_device_is_local_call():
    """被叫绑定与主叫同设备：本机对呼，不写嵌套 callee_device。"""
    caller = _device()
    repo = _repo(caller, {"sip_password": "sip-a", "web_password": None})
    case = SimpleNamespace(caller_device_id=7, callee_device_id=7)

    result = await resolve_case_device_config(repo, case)

    assert result["device_id"] == 7
    assert "callee_device" not in result


async def test_case_device_config_unbound_uses_execution_default():
    """用例未绑定：沿用执行级设备配置（顶层原样保留）。"""
    repo = _repo()
    repo.get = AsyncMock()
    case = SimpleNamespace(caller_device_id=None, callee_device_id=None)
    execution_config = {"device_id": 5, "sip_registrar": "192.0.2.5:5060"}

    result = await resolve_case_device_config(repo, case, default_config=execution_config)

    assert result == execution_config
    repo.get.assert_not_awaited()


async def test_case_device_config_unbound_without_default_resolves_single_device():
    """未绑定且无执行级配置（API 直发）：回退唯一设备自动解析。"""
    device = _device()
    repo = _repo(device, {"sip_password": "sip-secret", "web_password": None})
    repo.list = AsyncMock(return_value=([device], 1))
    case = SimpleNamespace(caller_device_id=None, callee_device_id=None)

    result = await resolve_case_device_config(repo, case)

    assert result["device_id"] == 7


async def test_case_device_config_unbound_without_default_rejects_multiple_devices():
    """未绑定、无执行级配置且库里多台设备：明确报错要求选择。"""
    repo = _repo()
    repo.list = AsyncMock(return_value=([_device(), _device(id=8)], 2))
    case = SimpleNamespace(caller_device_id=None, callee_device_id=None)

    with pytest.raises(InvalidInputError, match="多台被测设备"):
        await resolve_case_device_config(repo, case)
