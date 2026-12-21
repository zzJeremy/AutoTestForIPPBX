"""设备能力检查 / 用例号码自动填充 API 端点测试（连接层全 mock，不触真机）。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api import device_api
from app.api.routers import case_crud
from app.services import device_access

pytestmark = pytest.mark.unit


def _device():
    return SimpleNamespace(
        id=7, name="6U", device_type=SimpleNamespace(value="ippbx"),
        ip_address="192.0.2.10", port=5060, status=SimpleNamespace(value="online"),
        sip_user=None, sip_extension=None, web_url=None, web_user=None,
        ssh_user="root", ssh_port=22, db_user="voxera", db_port=3306,
        sip_password=None, sip_password_encrypted=None, password_hash=None,
        web_password=None, web_password_encrypted=None,
        ssh_password=None, ssh_password_encrypted=None,
        db_password=None, db_password_encrypted=None,
        description=None, location=None,
        created_at=None, updated_at=None,
    )


def _repos(device):
    repos = MagicMock()
    repos.device.get = AsyncMock(return_value=device)
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": None, "web_password": None,
                      "ssh_password": "ssh-pw", "db_password": "db-pw"}
    )
    repos.session.commit = AsyncMock()
    return repos


async def test_check_db_endpoint_returns_payload():
    repos = _repos(_device())
    with patch.object(
        device_access, "check_device_db",
        AsyncMock(return_value={"ok": True, "host": "192.0.2.10",
                                "num_list_count": 5, "latency_ms": 1.2, "db_password": "x"}),
    ):
        resp = await device_api.check_device_db(7, repos=repos)

    assert resp.success is True
    assert resp.data["num_list_count"] == 5
    # 凭据绝不回显
    assert "db_password" not in resp.data


async def test_check_db_endpoint_404_when_device_missing():
    repos = _repos(None)
    with pytest.raises(HTTPException) as exc:
        await device_api.check_device_db(99, repos=repos)
    assert exc.value.status_code == 404


async def test_check_ssh_endpoint_passes_custom_command():
    repos = _repos(_device())
    captured = {}

    async def fake_check(device, credentials, *, command="echo ok", timeout=10.0):
        captured["command"] = command
        return {"ok": True, "host": "192.0.2.10", "command": command,
                "exit_code": 0, "output": "ok", "ssh_password": "x"}

    with patch.object(device_access, "check_device_ssh", fake_check):
        resp = await device_api.check_device_ssh(7, {"command": "cat /proc/version"}, repos=repos)

    assert captured["command"] == "cat /proc/version"
    assert resp.success is True
    assert "ssh_password" not in resp.data


async def test_check_ssh_endpoint_rejects_overlong_command():
    repos = _repos(_device())
    with pytest.raises(HTTPException) as exc:
        await device_api.check_device_ssh(7, {"command": "x" * 501}, repos=repos)
    assert exc.value.status_code == 400


async def test_list_numbers_endpoint():
    repos = _repos(_device())
    with patch.object(
        device_access, "list_device_numbers",
        AsyncMock(return_value=["489995", "489994"]),
    ):
        resp = await device_api.list_device_numbers(7, fxs=False, length=6, limit=10, repos=repos)

    assert resp.data == {"items": ["489995", "489994"], "total": 2}


async def test_prefixes_endpoint():
    repos = _repos(_device())
    with patch.object(
        device_access, "list_device_prefixes",
        AsyncMock(return_value=[{"route_id": 1, "route_name": "出局",
                                 "dial_rule": "9xxxxxx", "prefix": "9"}]),
    ):
        resp = await device_api.list_device_prefixes(7, repos=repos)

    assert resp.data["items"][0]["prefix"] == "9"


async def test_verify_business_endpoint():
    repos = _repos(_device())
    with patch.object(
        device_access, "verify_device_business",
        AsyncMock(return_value={"ok": True, "number": "633000", "business_id": 15,
                                "actual_enable": True, "actual_value": "633001",
                                "expected_enable": True, "expected_value": "633001",
                                "db_password": "x"}),
    ):
        resp = await device_api.verify_device_business(
            7, {"number": "633000", "forward_type": "unconditional",
                "expected_enable": True, "expected_value": "633001"},
            repos=repos,
        )

    assert resp.success is True
    assert resp.message == "配置已生效"
    assert "db_password" not in resp.data


async def test_verify_business_endpoint_requires_number():
    repos = _repos(_device())
    with pytest.raises(HTTPException) as exc:
        await device_api.verify_device_business(7, {}, repos=repos)
    assert exc.value.status_code == 400


async def test_auto_fill_endpoint_happy_path():
    repos = _repos(_device())
    repos.test_case.get = AsyncMock(return_value=None)
    repos.test_case.list_used_numbers = AsyncMock(return_value=set())

    async def fake_numbers(conn_params, *, fxs, length, limit, exclude=None, prefix=None):
        return ["489995", "489994"]
    async def fake_prefixes(conn_params):
        return []

    with patch.object(device_access, "db_list_valid_numbers", fake_numbers), \
         patch.object(device_access, "db_list_prefixes", fake_prefixes):
        resp = await case_crud.auto_fill_numbers(
            case_crud.CaseAutoFillRequest(case_ids=[1], device_id=7),
            repos=repos,
        )

    assert resp.success is True
    assert resp.data["device_id"] == 7


async def test_auto_fill_endpoint_404_when_device_missing():
    repos = _repos(None)
    with pytest.raises(HTTPException) as exc:
        await case_crud.auto_fill_numbers(
            case_crud.CaseAutoFillRequest(case_ids=[1], device_id=99),
            repos=repos,
        )
    assert exc.value.status_code == 404
