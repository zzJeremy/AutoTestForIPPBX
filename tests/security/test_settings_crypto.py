"""N017 设置敏感字段加密回归测试。"""

import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app import config as app_config
from app.config import Settings
from app.security import settings_crypto

pytestmark = [pytest.mark.unit, pytest.mark.security]

KEY = Fernet.generate_key().decode("ascii")
OTHER_KEY = Fernet.generate_key().decode("ascii")
SECRET = "test-settings-secret"


def test_encrypt_decrypt_round_trip_uses_versioned_prefix():
    encrypted = settings_crypto.encrypt_secret(SECRET, key=KEY)

    assert encrypted.startswith("enc:v1:")
    assert SECRET not in encrypted
    assert settings_crypto.decrypt_secret(encrypted, key=KEY) == SECRET
    assert settings_crypto.is_encrypted(encrypted) is True


def test_encryption_is_randomized():
    first = settings_crypto.encrypt_secret(SECRET, key=KEY)
    second = settings_crypto.encrypt_secret(SECRET, key=KEY)

    assert first != second
    assert settings_crypto.decrypt_secret(first, key=KEY) == SECRET
    assert settings_crypto.decrypt_secret(second, key=KEY) == SECRET


def test_encrypt_without_key_fails_closed(monkeypatch):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=""),
    )

    with pytest.raises(settings_crypto.MissingSettingsEncryptionKey) as exc_info:
        settings_crypto.encrypt_secret(SECRET)

    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in str(exc_info.value)
    assert SECRET not in str(exc_info.value)


@pytest.mark.parametrize("bad_key", ["not-a-fernet-key", "中文密钥", "!!!!"])
def test_encrypt_with_invalid_key_fails_closed(bad_key):
    with pytest.raises(settings_crypto.InvalidSettingsEncryptionKey) as exc_info:
        settings_crypto.encrypt_secret(SECRET, key=bad_key)

    assert bad_key not in str(exc_info.value)
    assert SECRET not in str(exc_info.value)


def test_decrypt_with_wrong_key_fails_without_disclosing_secret(caplog):
    encrypted = settings_crypto.encrypt_secret(SECRET, key=KEY)

    with caplog.at_level(logging.WARNING), pytest.raises(settings_crypto.SettingsDecryptionError) as exc_info:
        settings_crypto.decrypt_secret(encrypted, key=OTHER_KEY, setting_key="sipPassword")

    message = str(exc_info.value)
    assert "sipPassword" in message
    assert SECRET not in message
    assert encrypted not in message
    assert KEY not in caplog.text
    assert OTHER_KEY not in caplog.text
    assert SECRET not in caplog.text


def test_decrypt_corrupt_ciphertext_fails_closed():
    with pytest.raises(settings_crypto.SettingsDecryptionError):
        settings_crypto.decrypt_secret("enc:v1:not-a-valid-token", key=KEY)


def test_decrypt_legacy_plaintext_warns_and_does_not_require_key(monkeypatch, caplog):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=""),
    )

    with caplog.at_level(logging.WARNING):
        value = settings_crypto.decrypt_secret(SECRET, setting_key="databaseUrl", warn_plaintext=True)

    assert value == SECRET
    assert "databaseUrl" in caplog.text
    assert "plaintext" in caplog.text.lower()
    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in caplog.text
    assert SECRET not in caplog.text


def test_decrypt_legacy_plaintext_can_suppress_warning(monkeypatch, caplog):
    monkeypatch.setattr(
        app_config,
        "get_settings",
        lambda: SimpleNamespace(settings_encryption_key=""),
    )

    with caplog.at_level(logging.WARNING):
        value = settings_crypto.decrypt_secret(SECRET, setting_key="sipPassword", warn_plaintext=False)

    assert value == SECRET
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("databaseUrl", "postgresql://user:ExampleUrlsecret001@db.invalid/app", True),
        ("sipPassword", "secret", True),
        ("ippbxPassword", "secret", True),
        ("redisUrl", "redis://:ExampleUrlsecret001@cache.invalid:6379/0", True),
        ("redisUrl", "redis://cache.invalid:6379/0", False),
        ("redisUrl", "redis://user:ExampleUrlsecret001@[invalid", True),
        ("redisUrl", "", False),
        ("databaseUrl", "", False),
        ("sipPassword", None, False),
        ("appName", "secret-looking-value", False),
    ],
)
def test_sensitive_setting_detection(key, value, expected):
    assert settings_crypto.is_sensitive_setting(key, value) is expected


def test_settings_reads_encryption_key_from_environment(monkeypatch):
    monkeypatch.setenv("IPPBX_SETTINGS_ENCRYPTION_KEY", KEY)

    settings = Settings(_env_file=None)

    assert settings.settings_encryption_key.get_secret_value() == KEY
    assert KEY not in repr(settings)


def test_settings_encryption_key_defaults_to_missing(monkeypatch):
    monkeypatch.delenv("IPPBX_SETTINGS_ENCRYPTION_KEY", raising=False)

    settings = Settings(_env_file=None)

    assert settings.settings_encryption_key.get_secret_value() == ""


def test_crypto_uses_secretstr_from_application_settings(monkeypatch):
    settings = Settings(_env_file=None, settings_encryption_key=KEY)
    monkeypatch.setattr(app_config, "get_settings", lambda: settings)

    encrypted = settings_crypto.encrypt_secret(SECRET)

    assert encrypted.startswith("enc:v1:")
    assert settings_crypto.decrypt_secret(encrypted) == SECRET
