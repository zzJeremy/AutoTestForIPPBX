"""DeviceRepository 密码字段处理单元测试（M1）

验证仓储层在 create / update 时自动生成 bcrypt 校验哈希与可逆 Fernet 密文，
并清空明文兼容列。模型层迁出密码逻辑后这里是唯一的自动处理入口。全部 mock，不依赖数据库。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app import config as app_config
from app.models.device import Device, DeviceType
from app.repositories.base import BaseRepository
from app.repositories.device_repo import DeviceRepository
from app.security.device_credentials import (
    DeviceCredentialsError,
    UnrecoverableDevicePasswordError,
    decrypt_device_credentials,
)
from app.security.passwords import hash_password, stored_password_is_hashed, verify_password

pytestmark = pytest.mark.unit

KEY = Fernet.generate_key().decode("ascii")


@pytest.fixture(autouse=True)
def _configure_encryption_key(monkeypatch):
    settings = SimpleNamespace(settings_encryption_key=SecretStr(KEY))
    monkeypatch.setattr(app_config, "get_settings", lambda: settings)


def _session():
    session = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# _hash_password_fields
# ---------------------------------------------------------------------------

def test_plain_sip_password_moves_to_hash_and_encrypted_column():
    out = DeviceRepository._hash_password_fields({"sip_password": "plain"})

    assert out["sip_password"] is None
    assert stored_password_is_hashed(out["password_hash"])
    assert verify_password("plain", out["password_hash"])
    assert out["sip_password_encrypted"].startswith("enc:v1:")
    assert decrypt_device_credentials(out, key=KEY)["sip_password"] == "plain"


def test_already_hashed_sip_password_is_kept_only_in_hash_column():
    hashed = hash_password("plain")

    out = DeviceRepository._hash_password_fields({"sip_password": hashed})

    assert out["sip_password"] is None
    assert out["password_hash"] == hashed
    assert "sip_password_encrypted" not in out
    with pytest.raises(UnrecoverableDevicePasswordError):
        decrypt_device_credentials(out, key=KEY)


def test_plain_web_password_is_encrypted_and_legacy_column_cleared():
    out = DeviceRepository._hash_password_fields({"web_password": "webpw"})

    assert out["web_password"] is None
    assert out["web_password_encrypted"].startswith("enc:v1:")
    assert decrypt_device_credentials(out, key=KEY)["web_password"] == "webpw"
    assert "password_hash" not in out


def test_hashed_web_password_is_rejected_instead_of_faking_plaintext():
    hashed = hash_password("webpw")

    with pytest.raises(DeviceCredentialsError, match="plaintext"):
        DeviceRepository._hash_password_fields({"web_password": hashed})


@pytest.mark.parametrize("value", [None, ""])
def test_empty_password_fields_are_ignored(value):
    out = DeviceRepository._hash_password_fields(
        {"sip_password": value, "web_password": value, "name": "dev"}
    )

    assert out == {"sip_password": value, "web_password": value, "name": "dev"}


def test_unrelated_fields_pass_through():
    out = DeviceRepository._hash_password_fields({"name": "dev", "port": 5060})

    assert out == {"name": "dev", "port": 5060}


# ---------------------------------------------------------------------------
# create / update
# ---------------------------------------------------------------------------

async def test_create_persists_hashed_password():
    session = _session()
    repo = DeviceRepository(session)

    device = await repo.create(
        name="pbx",
        device_type=DeviceType.IPPBX,
        ip_address="198.51.100.45",
        sip_password="plain",
        web_password="webpw",
    )

    assert isinstance(device, Device)
    session.add.assert_called_once_with(device)
    assert device.sip_password is None
    assert verify_password("plain", device.password_hash)
    assert device.sip_password_encrypted.startswith("enc:v1:")
    assert device.web_password is None
    assert device.web_password_encrypted.startswith("enc:v1:")
    assert decrypt_device_credentials(device, key=KEY) == {
        "sip_password": "plain",
        "web_password": "webpw",
        "ssh_password": None,
        "db_password": None,
    }


async def test_update_hashes_password_before_delegating(monkeypatch):
    base_update = AsyncMock(return_value="updated")
    monkeypatch.setattr(BaseRepository, "update", base_update)
    repo = DeviceRepository(_session())

    result = await repo.update(7, sip_password="plain", location="lab")

    assert result == "updated"
    args, kwargs = base_update.await_args
    assert args == (7,)
    assert kwargs["location"] == "lab"
    assert kwargs["sip_password"] is None
    assert verify_password("plain", kwargs["password_hash"])
    assert kwargs["sip_password_encrypted"].startswith("enc:v1:")
    assert decrypt_device_credentials(kwargs, key=KEY)["sip_password"] == "plain"


async def test_create_without_encryption_key_does_not_persist_plaintext(monkeypatch):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("")),
    )
    session = _session()
    repo = DeviceRepository(session)

    with pytest.raises(DeviceCredentialsError, match="IPPBX_SETTINGS_ENCRYPTION_KEY"):
        await repo.create(
            name="pbx",
            device_type=DeviceType.IPPBX,
            ip_address="198.51.100.45",
            sip_password="must-not-persist",
        )

    session.add.assert_not_called()
