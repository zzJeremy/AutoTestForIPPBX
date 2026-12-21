"""设备凭据处理单元测试（M1：models → security 解耦）

覆盖 app.security.device_credentials：
- set_device_password：哈希写入 password_hash、可逆加密写入密文列、清空明文兼容列
- set_device_web_password：可逆加密 Web 密码并清空明文兼容列
- decrypt_device_credentials：运行链路取回明文；历史明文显式回退，单向哈希明确报错
- verify_device_password：保留 password_hash 校验兼容
- 同时支持真实 Device 模型与任意鸭子类型对象
"""

import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app import config as app_config
from app.models.device import Device, DeviceType
from app.security.device_credentials import (
    DeviceCredentialsError,
    DeviceDecryptionError,
    InvalidDeviceEncryptionKey,
    MissingDeviceEncryptionKey,
    UnrecoverableDevicePasswordError,
    decrypt_device_credentials,
    device_has_secret,
    encrypt_device_secret,
    set_device_password,
    set_device_web_password,
    verify_device_password,
)
from app.security.passwords import hash_password, stored_password_is_hashed

pytestmark = pytest.mark.unit

KEY = Fernet.generate_key().decode("ascii")
OTHER_KEY = Fernet.generate_key().decode("ascii")


@pytest.fixture(autouse=True)
def _configure_encryption_key(monkeypatch):
    settings = SimpleNamespace(settings_encryption_key=SecretStr(KEY))
    monkeypatch.setattr(app_config, "get_settings", lambda: settings)


def _device(**overrides) -> Device:
    fields = dict(name="dev", device_type=DeviceType.IPPBX, ip_address="198.51.100.45", port=5060)
    fields.update(overrides)
    return Device(**fields)


def _holder(password_hash=None, sip_password=None, **overrides):
    fields = dict(
        password_hash=password_hash,
        sip_password=sip_password,
        sip_password_encrypted=None,
        web_password=None,
        web_password_encrypted=None,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


# ---------------------------------------------------------------------------
# set_device_password
# ---------------------------------------------------------------------------

def test_set_hashes_password_and_clears_plaintext_column():
    device = _device(sip_password="legacy_plain")

    set_device_password(device, "s3cret")

    assert device.password_hash
    assert device.password_hash != "s3cret"
    assert stored_password_is_hashed(device.password_hash)
    assert device.sip_password_encrypted.startswith("enc:v1:")
    assert "s3cret" not in device.sip_password_encrypted
    assert decrypt_device_credentials(device)["sip_password"] == "s3cret"
    assert device.sip_password is None


def test_set_produces_salted_hash():
    a, b = _holder(), _holder()

    set_device_password(a, "same")
    set_device_password(b, "same")

    assert a.password_hash != b.password_hash


def test_set_empty_password_keeps_original_semantics():
    """与迁移前 Device.set_password 行为一致：空密码得到空哈希，校验恒为 False"""
    holder = _holder(sip_password="old")

    set_device_password(holder, "")

    assert holder.password_hash == ""
    assert holder.sip_password_encrypted is None
    assert holder.sip_password is None
    assert verify_device_password(holder, "") is False
    assert verify_device_password(holder, "old") is False


def test_set_overwrites_previous_hash():
    holder = _holder()
    set_device_password(holder, "first")
    set_device_password(holder, "second")

    assert verify_device_password(holder, "second") is True
    assert verify_device_password(holder, "first") is False


# ---------------------------------------------------------------------------
# verify_device_password
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "candidate, expected",
    [("correct", True), ("wrong", False), ("", False), ("CORRECT", False)],
)
def test_verify_against_hash(candidate, expected):
    holder = _holder(password_hash=hash_password("correct"))

    assert verify_device_password(holder, candidate) is expected


def test_verify_prefers_hash_over_legacy_plaintext():
    holder = _holder(password_hash=hash_password("new"), sip_password="old")

    assert verify_device_password(holder, "new") is True
    assert verify_device_password(holder, "old") is False


@pytest.mark.parametrize(
    "candidate, expected",
    [("legacy", True), ("other", False), ("", False)],
)
def test_verify_falls_back_to_legacy_plaintext(candidate, expected):
    holder = _holder(sip_password="legacy")

    assert verify_device_password(holder, candidate) is expected


def test_verify_without_any_password_is_false():
    assert verify_device_password(_holder(), "anything") is False
    assert verify_device_password(_device(), "anything") is False


def test_works_with_real_device_model():
    device = _device()
    set_device_password(device, "pw")

    assert verify_device_password(device, "pw") is True


# ---------------------------------------------------------------------------
# Reversible credentials for the execution path
# ---------------------------------------------------------------------------


def test_set_web_password_encrypts_and_clears_legacy_plaintext():
    holder = _holder(web_password="legacy")

    set_device_web_password(holder, "web-secret")

    assert holder.web_password is None
    assert holder.web_password_encrypted.startswith("enc:v1:")
    assert "web-secret" not in holder.web_password_encrypted
    assert decrypt_device_credentials(holder)["web_password"] == "web-secret"


def test_encrypted_credentials_are_randomized_and_use_configured_key():
    first, second = _holder(), _holder()

    set_device_password(first, "same-secret")
    set_device_password(second, "same-secret")

    assert first.sip_password_encrypted != second.sip_password_encrypted
    assert decrypt_device_credentials(first, key=KEY)["sip_password"] == "same-secret"
    assert decrypt_device_credentials(second, key=KEY)["sip_password"] == "same-secret"


def test_encrypting_device_password_without_key_fails_closed(monkeypatch):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("")),
    )

    with pytest.raises(MissingDeviceEncryptionKey) as exc_info:
        set_device_password(_holder(), "do-not-log-this")

    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in str(exc_info.value)
    assert "do-not-log-this" not in str(exc_info.value)


def test_encrypting_device_password_with_invalid_key_fails_closed(monkeypatch):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("not-a-fernet-key")),
    )

    with pytest.raises(DeviceCredentialsError) as exc_info:
        set_device_password(_holder(), "do-not-log-this")

    assert "valid Fernet key" in str(exc_info.value)
    assert "not-a-fernet-key" not in str(exc_info.value)
    assert "do-not-log-this" not in str(exc_info.value)


def test_set_password_key_failure_does_not_mutate_existing_credentials(monkeypatch):
    original_hash = hash_password("old")
    holder = _holder(password_hash=original_hash, sip_password="legacy-old")
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("")),
    )

    with pytest.raises(MissingDeviceEncryptionKey):
        set_device_password(holder, "new-secret")

    assert holder.password_hash == original_hash
    assert holder.sip_password == "legacy-old"
    assert holder.sip_password_encrypted is None


def test_decrypting_with_wrong_key_fails_without_disclosing_secret(caplog):
    holder = _holder()
    set_device_password(holder, "do-not-log-this")

    with caplog.at_level(logging.WARNING), pytest.raises(DeviceDecryptionError) as exc_info:
        decrypt_device_credentials(holder, key=OTHER_KEY)

    message = str(exc_info.value)
    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in message
    assert "do-not-log-this" not in message
    assert holder.sip_password_encrypted not in message
    assert KEY not in caplog.text
    assert OTHER_KEY not in caplog.text
    assert "do-not-log-this" not in caplog.text


def test_decrypting_corrupt_ciphertext_fails_closed():
    holder = _holder(sip_password_encrypted="enc:v1:not-a-valid-token")

    with pytest.raises(DeviceDecryptionError):
        decrypt_device_credentials(holder)


def test_decrypt_falls_back_to_legacy_plaintext_with_explicit_warning(monkeypatch, caplog):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("")),
    )
    holder = _holder(sip_password="legacy-secret", web_password="legacy-web")

    with caplog.at_level(logging.WARNING):
        credentials = decrypt_device_credentials(holder)

    assert credentials == {
        "sip_password": "legacy-secret",
        "web_password": "legacy-web",
        "ssh_password": None,
        "db_password": None,
    }
    assert "legacy plaintext" in caplog.text.lower()
    assert "legacy-secret" not in caplog.text
    assert "legacy-web" not in caplog.text


def test_decrypt_rejects_bcrypt_only_sip_password():
    holder = _holder(password_hash=hash_password("unrecoverable"))

    with pytest.raises(UnrecoverableDevicePasswordError) as exc_info:
        decrypt_device_credentials(holder)

    assert "one-way hash" in str(exc_info.value)
    assert "device_config.sip_password" in str(exc_info.value)
    assert "unrecoverable" not in str(exc_info.value)


def test_decrypt_rejects_legacy_hashed_web_password():
    holder = _holder(web_password=hash_password("unrecoverable-web"))

    with pytest.raises(UnrecoverableDevicePasswordError) as exc_info:
        decrypt_device_credentials(holder)

    assert "Web password" in str(exc_info.value)
    assert "device_config.web_password" in str(exc_info.value)


def test_decrypt_can_skip_secret_overridden_by_execution_request():
    holder = _holder(password_hash=hash_password("unrecoverable"))

    credentials = decrypt_device_credentials(holder, include_sip=False, include_web=False)

    assert credentials == {
        "sip_password": None,
        "web_password": None,
        "ssh_password": None,
        "db_password": None,
    }


def test_decrypt_without_credentials_returns_empty_secrets():
    assert decrypt_device_credentials(_holder()) == {
        "sip_password": None,
        "web_password": None,
        "ssh_password": None,
        "db_password": None,
    }


def test_verify_can_use_encrypted_password_when_hash_is_absent():
    holder = _holder()
    set_device_password(holder, "correct")
    holder.password_hash = None

    assert verify_device_password(holder, "correct") is True
    assert verify_device_password(holder, "wrong") is False


def test_verify_returns_false_for_corrupt_ciphertext():
    holder = _holder(sip_password_encrypted="enc:v1:broken")

    assert verify_device_password(holder, "anything") is False


def test_device_has_secret_never_returns_the_secret():
    holder = _holder()
    assert device_has_secret(holder) is False

    set_device_password(holder, "secret")
    set_device_web_password(holder, "web-secret")

    assert device_has_secret(holder) is True
    assert "secret" not in repr(device_has_secret(holder))


def test_set_device_password_supports_mapping_holders():
    holder = {}

    set_device_password(holder, "mapping-secret")

    assert holder["sip_password"] is None
    assert holder["password_hash"]
    assert decrypt_device_credentials(holder)["sip_password"] == "mapping-secret"


def test_encrypt_empty_secret_and_reject_pre_encrypted_input():
    assert encrypt_device_secret("") == ""

    with pytest.raises(DeviceCredentialsError, match="already encrypted"):
        encrypt_device_secret("enc:v1:already-encrypted")


def test_decrypt_rejects_unknown_ciphertext_version():
    holder = _holder(sip_password_encrypted="enc:v2:unsupported")

    with pytest.raises(DeviceDecryptionError, match="version"):
        decrypt_device_credentials(holder)


def test_decrypt_encrypted_password_without_key_fails_closed(monkeypatch):
    holder = _holder()
    set_device_password(holder, "secret")
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=SecretStr("")),
    )

    with pytest.raises(MissingDeviceEncryptionKey, match="IPPBX_SETTINGS_ENCRYPTION_KEY"):
        decrypt_device_credentials(holder)


def test_decrypt_encrypted_password_with_invalid_key_fails_closed():
    holder = _holder()
    set_device_password(holder, "secret")

    with pytest.raises(InvalidDeviceEncryptionKey, match="valid Fernet key"):
        decrypt_device_credentials(holder, key="not-a-fernet-key")


def test_legacy_column_ciphertext_is_decrypted_not_used_as_password():
    holder = _holder(sip_password=encrypt_device_secret("legacy-ciphertext", key=KEY))

    assert decrypt_device_credentials(holder)["sip_password"] == "legacy-ciphertext"


# ---------------------------------------------------------------------------
# 迁移守护
# ---------------------------------------------------------------------------

def test_device_model_no_longer_carries_password_logic():
    """密码处理已迁出模型层，防止被重新加回 Device"""
    assert not hasattr(Device, "set_password")
    assert not hasattr(Device, "verify_password")
