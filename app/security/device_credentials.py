"""设备凭据处理（SEC-003 与运行链路可逆解密）。

密码校验继续兼容历史 ``password_hash``（bcrypt/SHA-256 单向哈希），但 SIP/Web
自动化真正需要的是明文。因此新写入同时保留 SIP 校验哈希，并把 SIP/Web 明文
用 ``IPPBX_SETTINGS_ENCRYPTION_KEY`` 对应的 Fernet 密钥加密到独立列。

历史明文兼容列只读回退并明确告警；历史只有单向哈希的行无法恢复，运行时必须
报错或由调用方通过显式 ``device_config`` 覆盖，不能把哈希当作密码使用。

本模块按属性/映射（鸭子类型）操作设备对象，不导入 app.models，从而保持依赖方向
security → config（见 tests/architecture/test_layering.py）。
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Mapping
from typing import Any, Optional, Protocol

from pydantic import SecretStr

from app.core.errors import ConfigurationError
from app.security import settings_crypto
from app.security.passwords import hash_password, stored_password_is_hashed, verify_password

logger = logging.getLogger(__name__)

# 判定「设备是否配置过任一凭据」时检查的列（含历史兼容列）
_SECRET_FIELDS = (
    "sip_password",
    "sip_password_encrypted",
    "password_hash",
    "web_password",
    "web_password_encrypted",
    "ssh_password",
    "ssh_password_encrypted",
    "db_password",
    "db_password_encrypted",
)


class DeviceCredentialsError(ConfigurationError):
    """设备凭据加密、解密或恢复失败。"""

    code = "device_credentials_error"
    public_message = "设备凭据不可用"


class MissingDeviceEncryptionKey(DeviceCredentialsError):
    """未配置设备凭据加密密钥。"""


class InvalidDeviceEncryptionKey(DeviceCredentialsError):
    """设备凭据加密密钥不是合法 Fernet 密钥。"""


class DeviceDecryptionError(DeviceCredentialsError):
    """设备凭据密文无法解密。"""


class UnrecoverableDevicePasswordError(DeviceCredentialsError):
    """历史数据只有单向哈希，无法恢复运行所需明文。"""


class SipPasswordHolder(Protocol):
    """具备 SIP 密码字段的对象（如 app.models.device.Device）。"""

    password_hash: Optional[str]
    sip_password: Optional[str]
    sip_password_encrypted: Optional[str]


class WebPasswordHolder(Protocol):
    """具备 Web 密码字段的对象。"""

    web_password: Optional[str]
    web_password_encrypted: Optional[str]


class SshPasswordHolder(Protocol):
    """具备 SSH 密码字段的对象（SSH 到主控检查配置生效）。"""

    ssh_password: Optional[str]
    ssh_password_encrypted: Optional[str]


class DbPasswordHolder(Protocol):
    """具备设备数据库密码字段的对象（直连 ippbx 库做生效判据）。"""

    db_password: Optional[str]
    db_password_encrypted: Optional[str]


class DeviceCredentialHolder(SipPasswordHolder, WebPasswordHolder, Protocol):
    """同时具备 SIP 与 Web 凭据字段的对象。"""


def _value(holder: Any, field: str) -> Any:
    if isinstance(holder, Mapping):
        return holder.get(field)
    return getattr(holder, field, None)


def _set_value(holder: Any, field: str, value: Any) -> None:
    if isinstance(holder, dict):
        holder[field] = value
        return
    setattr(holder, field, value)


def encrypt_device_secret(
    value: str,
    *,
    key: str | SecretStr | None = None,
    field: str = "credential",
) -> str:
    """加密非空明文，返回 ``enc:v1:<token>``；缺钥/坏钥一律失败。"""
    if not value:
        return ""
    if settings_crypto.is_encrypted(value):
        raise DeviceCredentialsError(f"Device {field} is already encrypted; provide plaintext")
    try:
        return settings_crypto.encrypt_secret(value, key=key)
    except settings_crypto.MissingSettingsEncryptionKey as exc:
        raise MissingDeviceEncryptionKey(
            "IPPBX_SETTINGS_ENCRYPTION_KEY is required to encrypt device credentials"
        ) from exc
    except settings_crypto.InvalidSettingsEncryptionKey as exc:
        raise InvalidDeviceEncryptionKey(
            "IPPBX_SETTINGS_ENCRYPTION_KEY must be a valid Fernet key"
        ) from exc


def _decrypt_encrypted_value(
    value: str,
    *,
    key: str | SecretStr | None,
    field: str,
) -> str:
    if value.startswith("enc:") and not settings_crypto.is_encrypted(value):
        raise DeviceDecryptionError(f"Unsupported device {field} ciphertext version")
    try:
        plaintext = settings_crypto.decrypt_secret(
            value,
            key=key,
            setting_key="sipPassword" if field == "SIP password" else "ippbxPassword",
            warn_plaintext=False,
        )
        return str(plaintext)
    except settings_crypto.MissingSettingsEncryptionKey as exc:
        raise MissingDeviceEncryptionKey(
            "IPPBX_SETTINGS_ENCRYPTION_KEY is required to decrypt device credentials"
        ) from exc
    except settings_crypto.InvalidSettingsEncryptionKey as exc:
        raise InvalidDeviceEncryptionKey(
            "IPPBX_SETTINGS_ENCRYPTION_KEY must be a valid Fernet key"
        ) from exc
    except settings_crypto.SettingsDecryptionError as exc:
        raise DeviceDecryptionError(
            f"Unable to decrypt device {field}; check IPPBX_SETTINGS_ENCRYPTION_KEY "
            "or re-enter the plaintext password"
        ) from exc


def _recover_password(
    holder: Any,
    *,
    encrypted_field: str,
    legacy_field: str,
    hash_field: Optional[str],
    label: str,
    override_key: str,
    key: str | SecretStr | None,
) -> Optional[str]:
    encrypted = _value(holder, encrypted_field)
    if encrypted:
        return _decrypt_encrypted_value(str(encrypted), key=key, field=label)

    legacy = _value(holder, legacy_field)
    if legacy:
        legacy_text = str(legacy)
        if settings_crypto.is_encrypted(legacy_text):
            # 兼容迁移前已误写入旧列的 enc:v1 密文，绝不把密文当密码。
            return _decrypt_encrypted_value(legacy_text, key=key, field=label)
        if stored_password_is_hashed(legacy_text):
            raise UnrecoverableDevicePasswordError(
                f"Device {label} is stored only as a one-way hash and cannot be recovered; "
                f"re-enter the plaintext password or provide device_config.{override_key}"
            )
        logger.warning(
            "Read legacy plaintext device %s; rewrite the device credentials to clear "
            "the plaintext compatibility column",
            label,
        )
        return legacy_text

    hashed = _value(holder, hash_field) if hash_field else None
    if hashed:
        raise UnrecoverableDevicePasswordError(
            f"Device {label} is stored only as a one-way hash and cannot be recovered; "
            f"re-enter the plaintext password or provide device_config.{override_key}"
        )
    return None


def decrypt_device_credentials(
    device: DeviceCredentialHolder,
    *,
    key: str | SecretStr | None = None,
    include_sip: bool = True,
    include_web: bool = True,
    include_ssh: bool = False,
    include_db: bool = False,
) -> dict[str, Optional[str]]:
    """返回运行链路所需明文凭据；不可恢复的单项明确报错。

    ``include_sip=False`` / ``include_web=False`` 用于调用方已通过显式
    ``device_config.sip_password`` / ``web_password`` 覆盖对应项的情况。
    ``include_ssh`` / ``include_db`` 供设备能力检查（SSH 主控 / ippbx 库直连）
    按需取回。返回值始终包含全部键，未请求的项为 ``None``。
    """
    # 名称 -> (密文列, 历史明文列, 单向哈希列, 告警标签, device_config 覆盖键, 是否取回)
    sources = {
        "sip_password": ("sip_password_encrypted", "sip_password", "password_hash", "SIP password", "sip_password", include_sip),
        "web_password": ("web_password_encrypted", "web_password", None, "Web password", "web_password", include_web),
        "ssh_password": ("ssh_password_encrypted", "ssh_password", None, "SSH password", "ssh_password", include_ssh),
        "db_password": ("db_password_encrypted", "db_password", None, "DB password", "db_password", include_db),
    }
    return {
        name: (
            _recover_password(
                device, encrypted_field=encrypted_field, legacy_field=legacy_field,
                hash_field=hash_field, label=label, override_key=override_key, key=key,
            )
            if enabled else None
        )
        for name, (encrypted_field, legacy_field, hash_field, label, override_key, enabled) in sources.items()
    }


def _set_encrypted_secret(
    device: Any, plaintext: str, plain_field: str, encrypted_field: str, label: str,
) -> None:
    """把明文写入可逆密文列并清空历史明文兼容列（空值写 None）。"""
    encrypted = encrypt_device_secret(plaintext, field=label) if plaintext else None
    _set_value(device, encrypted_field, encrypted)
    _set_value(device, plain_field, None)


def set_device_password(device: SipPasswordHolder, plain_password: str) -> None:
    """设置 SIP 密码：保留校验哈希，新增可逆密文，并清空明文兼容列。"""
    _set_encrypted_secret(
        device, plain_password, "sip_password", "sip_password_encrypted", "SIP password"
    )
    _set_value(device, "password_hash", hash_password(plain_password))


def set_device_web_password(device: WebPasswordHolder, plain_password: str) -> None:
    """设置 Web 密码：仅保存可逆密文，并清空明文兼容列。"""
    _set_encrypted_secret(
        device, plain_password, "web_password", "web_password_encrypted", "Web password"
    )


def set_device_ssh_password(device: SshPasswordHolder, plain_password: str) -> None:
    """设置 SSH 密码：仅保存可逆密文，并清空明文兼容列。"""
    _set_encrypted_secret(
        device, plain_password, "ssh_password", "ssh_password_encrypted", "SSH password"
    )


def set_device_db_password(device: DbPasswordHolder, plain_password: str) -> None:
    """设置设备数据库密码：仅保存可逆密文，并清空明文兼容列。"""
    _set_encrypted_secret(
        device, plain_password, "db_password", "db_password_encrypted", "DB password"
    )


def verify_device_password(device: SipPasswordHolder, plain_password: str) -> bool:
    """校验 SIP 明文密码；继续优先兼容历史 ``password_hash``。"""
    if _value(device, "password_hash"):
        return verify_password(plain_password, str(_value(device, "password_hash")))

    try:
        stored = decrypt_device_credentials(device, include_web=False)["sip_password"]
    except DeviceCredentialsError:
        return False
    return bool(stored) and hmac.compare_digest(plain_password, stored)


def device_has_secret(device: Any) -> bool:
    """仅判断是否存在凭据，不解密、不返回任何明文或密文。"""
    return any(bool(_value(device, field)) for field in _SECRET_FIELDS)
