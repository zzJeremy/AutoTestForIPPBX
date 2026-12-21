"""设备列表 API 契约回归测试。"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api import device_api
from app.api.schemas import DeviceCreate, DeviceResponse, DeviceUpdate
from app.models.device import DeviceStatus, DeviceType

pytestmark = pytest.mark.unit


def _device():
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=1,
        name="IPPBX",
        device_type=DeviceType.IPPBX,
        ip_address="192.0.2.10",
        port=5060,
        status=DeviceStatus.ONLINE,
        sip_user=None,
        sip_extension=None,
        web_url="http://192.0.2.10",
        web_user="admin",
        ssh_user=None,
        ssh_port=22,
        db_user=None,
        db_port=3306,
        sip_password=None,
        sip_password_encrypted=None,
        password_hash=None,
        web_password=None,
        web_password_encrypted=None,
        description=None,
        location=None,
        created_at=now,
        updated_at=now,
    )


async def test_list_devices_invalid_status_returns_400_with_valid_values():
    repos = MagicMock()
    repos.device.list = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await device_api.list_devices(
            page=1,
            page_size=20,
            device_type=None,
            status="not-a-status",
            repos=repos,
        )

    assert exc.value.status_code == 400
    assert "Invalid status: not-a-status" in exc.value.detail
    for valid in DeviceStatus:
        assert valid.value in exc.value.detail
    repos.device.list.assert_not_awaited()


async def test_list_devices_valid_status_keeps_paginated_response():
    repos = MagicMock()
    repos.device.list = AsyncMock(return_value=([_device()], 1))

    resp = await device_api.list_devices(
        page=2,
        page_size=5,
        device_type=None,
        status="online",
        repos=repos,
    )

    repos.device.list.assert_awaited_once_with(
        page=2, page_size=5, status=DeviceStatus.ONLINE
    )
    assert resp.success is True
    assert (resp.data["page"], resp.data["page_size"], resp.data["total"]) == (2, 5, 1)
    assert resp.data["items"][0].status == "online"


async def test_list_devices_exposes_only_has_secret():
    device = _device()
    device.sip_password_encrypted = "enc:v1:sip-ciphertext"
    device.web_password_encrypted = "enc:v1:web-ciphertext"
    repos = MagicMock()
    repos.device.list = AsyncMock(return_value=([device], 1))

    resp = await device_api.list_devices(
        page=1,
        page_size=20,
        device_type=None,
        status=None,
        repos=repos,
    )

    item = resp.data["items"][0]
    payload = item.model_dump(mode="json")
    assert item.has_secret is True
    assert item.web_user == "admin"
    for forbidden in (
        "sip_password",
        "sip_password_encrypted",
        "password_hash",
        "web_password",
        "web_password_encrypted",
    ):
        assert forbidden not in payload
    assert "sip-ciphertext" not in str(payload)
    assert "web-ciphertext" not in str(payload)


async def test_device_detail_exposes_only_has_secret():
    device = _device()
    device.password_hash = "$2b$one-way-hash"
    repos = MagicMock()
    repos.device.get = AsyncMock(return_value=device)

    resp = await device_api.get_device_detail(1, repos=repos)

    assert resp.data.has_secret is True
    payload = resp.data.model_dump(mode="json")
    assert "password_hash" not in payload
    assert "$2b$one-way-hash" not in str(payload)


def test_device_response_schema_never_serializes_secret_fields():
    response = DeviceResponse(
        id=1,
        name="PBX",
        device_type="ippbx",
        ip_address="192.0.2.10",
        port=5060,
        status="offline",
        has_secret=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        sip_password="must-not-appear",
        sip_password_encrypted="enc:v1:must-not-appear",
        password_hash="must-not-appear",
        web_password="must-not-appear",
        web_password_encrypted="enc:v1:must-not-appear",
    )

    payload = response.model_dump(mode="json")
    assert payload["has_secret"] is True
    assert "must-not-appear" not in str(payload)
    for forbidden in (
        "sip_password",
        "sip_password_encrypted",
        "password_hash",
        "web_password",
        "web_password_encrypted",
    ):
        assert forbidden not in payload


async def test_create_device_returns_has_secret_without_credentials():
    created = _device()
    created.sip_password_encrypted = "enc:v1:sip-ciphertext"
    repos = MagicMock()
    repos.device.create = AsyncMock(return_value=created)
    repos.session.commit = AsyncMock()
    request = DeviceCreate(
        name="IPPBX",
        device_type="ippbx",
        ip_address="192.0.2.10",
        sip_password="plain-sip",
        web_password="plain-web",
    )

    resp = await device_api.create_device(request, repos=repos)

    assert resp.data == {"id": 1, "name": "IPPBX", "has_secret": True}
    assert "plain-sip" not in str(resp.data)
    assert "plain-web" not in str(resp.data)
    assert "sip-ciphertext" not in str(resp.data)
    repos.session.commit.assert_awaited_once()


async def test_create_device_allows_multiple_devices_for_cross_calls():
    """多设备架构：允许配置多台被测设备（对呼对测）。"""
    repos = MagicMock()
    created = _device()
    repos.device.create = AsyncMock(return_value=created)
    repos.session.commit = AsyncMock()
    request = DeviceCreate(name="PBX-2", device_type="ippbx", ip_address="192.0.2.11")

    resp = await device_api.create_device(request, repos=repos)

    assert resp.success is True
    repos.device.create.assert_awaited_once()


async def test_update_device_returns_has_secret_without_credentials():
    existing = _device()
    updated = _device()
    updated.web_password_encrypted = "enc:v1:web-ciphertext"
    repos = MagicMock()
    repos.device.get = AsyncMock(return_value=existing)
    repos.device.update = AsyncMock(return_value=updated)
    repos.session.commit = AsyncMock()

    resp = await device_api.update_device(
        1,
        DeviceUpdate(web_password="plain-web"),
        repos=repos,
    )

    assert resp.data == {"id": 1, "has_secret": True}
    assert "plain-web" not in str(resp.data)
    assert "web-ciphertext" not in str(resp.data)
    repos.device.update.assert_awaited_once()
    repos.session.commit.assert_awaited_once()
