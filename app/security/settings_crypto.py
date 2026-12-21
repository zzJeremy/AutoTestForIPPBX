"""系统设置敏感字段的 Fernet 加密与历史明文兼容。

密钥来自 ``IPPBX_SETTINGS_ENCRYPTION_KEY``（pydantic 字段
``Settings.settings_encryption_key``）。密钥必须是 ``Fernet.generate_key()``
生成的 URL-safe base64 字符串。写入敏感设置时缺密钥/错误密钥一律失败，
绝不回退为明文存储。
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from app import config

logger = logging.getLogger(__name__)

ENCRYPTED_PREFIX = "enc:v1:"
SECRET_SETTING_KEYS = ("databaseUrl", "sipPassword", "ippbxPassword")
MASKABLE_SETTING_KEYS = (*SECRET_SETTING_KEYS, "redisUrl")


class SettingsCryptoError(RuntimeError):
    """设置加密操作失败。"""


class MissingSettingsEncryptionKey(SettingsCryptoError):
    """未配置设置加密密钥。"""


class InvalidSettingsEncryptionKey(SettingsCryptoError):
    """设置加密密钥不是合法的 Fernet 密钥。"""


class SettingsDecryptionError(SettingsCryptoError):
    """密文无法解密（密钥不匹配、令牌损坏或内容不是 UTF-8）。"""


def _url_has_password(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return urlsplit(value).password is not None
    except ValueError:
        # 无法解析的 URL 若含 userinfo 分隔符，按敏感值处理。
        return "@" in value


def is_sensitive_setting(key: str, value: Any) -> bool:
    """判断设置值是否需要加密；无密码的 Redis URL 不属于敏感值。"""
    if key not in MASKABLE_SETTING_KEYS or value is None or value == "":
        return False
    if key == "redisUrl":
        return _url_has_password(value)
    return True


def is_encrypted(value: Any) -> bool:
    """判断值是否使用当前版本的加密格式。"""
    return isinstance(value, str) and value.startswith(ENCRYPTED_PREFIX)


def get_fernet(key: str | SecretStr | None = None) -> Fernet:
    """读取并校验 Fernet 密钥；不在异常或日志中回显密钥。"""
    configured = key
    if configured is None:
        configured = getattr(config.get_settings(), "settings_encryption_key", "")
    if isinstance(configured, SecretStr):
        configured = configured.get_secret_value()
    if not isinstance(configured, str) or not configured.strip():
        raise MissingSettingsEncryptionKey("IPPBX_SETTINGS_ENCRYPTION_KEY is required for sensitive settings")

    normalized = configured.strip()
    try:
        return Fernet(normalized.encode("ascii"))
    except (UnicodeEncodeError, ValueError) as exc:
        raise InvalidSettingsEncryptionKey("IPPBX_SETTINGS_ENCRYPTION_KEY must be a valid Fernet key") from exc


def validate_encryption_key(key: str | SecretStr | None = None) -> None:
    """在迁移等批量操作前验证密钥，避免处理到一半才失败。"""
    get_fernet(key)


def encrypt_secret(value: Any, *, key: str | SecretStr | None = None) -> str:
    """加密非空敏感值，返回 ``enc:v1:<token>``。"""
    plaintext = str(value).encode("utf-8")
    token = get_fernet(key).encrypt(plaintext).decode("ascii")
    return f"{ENCRYPTED_PREFIX}{token}"


def decrypt_secret(
    value: Any,
    *,
    key: str | SecretStr | None = None,
    setting_key: str | None = None,
    warn_plaintext: bool = True,
) -> Any:
    """解密当前格式的值；历史明文可读，但会明确告警且不输出明文。

    密文必须使用当前密钥解密。密钥缺失、密钥错误或令牌损坏都会失败，
    避免把密文/错误密钥下的数据当作明文继续使用。
    """
    if not is_encrypted(value):
        should_warn = setting_key is None or is_sensitive_setting(setting_key, value)
        if warn_plaintext and should_warn:
            logger.warning(
                "Read legacy plaintext setting %s; configure "
                "IPPBX_SETTINGS_ENCRYPTION_KEY and run the settings migration",
                setting_key or "<unknown>",
            )
        return value

    try:
        plaintext = get_fernet(key).decrypt(value[len(ENCRYPTED_PREFIX) :].encode("ascii"))
        return plaintext.decode("utf-8")
    except InvalidToken as exc:
        raise SettingsDecryptionError(
            f"Unable to decrypt setting {setting_key or '<unknown>'}; "
            "the encryption key is incorrect or the ciphertext is corrupted"
        ) from exc
    except (UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise SettingsDecryptionError(
            f"Unable to decrypt setting {setting_key or '<unknown>'}; the ciphertext is corrupted"
        ) from exc
