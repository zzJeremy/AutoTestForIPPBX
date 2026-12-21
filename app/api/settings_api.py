"""
系统设置 API
F003: GET/PUT /api/settings — 持久化平台配置到 settings 表
N017: 敏感字段使用 Fernet 加密存储，历史明文可读但告警。

前端 SystemSettings.vue 字段映射（驼峰）：
- basic:    appName, debug, port
- database: databaseUrl, redisUrl
- sip:      sipRegistrar, extRangeStart, extRangeEnd, sipPassword
- device:   ippbxUrl, ippbxUser, ippbxPassword

一次性迁移（默认 dry-run，确认后加 --apply 提交）：
    venv/bin/python -m app.api.settings_api
    venv/bin/python -m app.api.settings_api --apply
"""

import argparse
import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.security.deps import require_scope_when_enabled
from app.security.settings_crypto import (
    MASKABLE_SETTING_KEYS,
    SECRET_SETTING_KEYS,
    MissingSettingsEncryptionKey,
    SettingsCryptoError,
    decrypt_secret,
    encrypt_secret,
    is_encrypted,
    is_sensitive_setting,
    validate_encryption_key,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])


# 已知设置项 → 分类（用于 upsert 时归类与描述）
KNOWN_SETTINGS: dict[str, str] = {
    "appName": "basic",
    "debug": "basic",
    "port": "basic",
    "databaseUrl": "database",
    "redisUrl": "database",
    "sipRegistrar": "sip",
    "extRangeStart": "sip",
    "extRangeEnd": "sip",
    "sipPassword": "sip",
    "ippbxUrl": "device",
    "ippbxUser": "device",
    "ippbxPassword": "device",
}

# 敏感设置只返回掩码或 None；Redis URL 仅在包含 URL 凭据时脱敏。
MASKED_SECRET = "********"
_SECRET_PLACEHOLDERS = {
    MASKED_SECRET,
    "******",
    "redacted",
    "<redacted>",
    "[redacted]",
    "<hidden>",
    "[hidden]",
}

# 运行时配置字段 → API 字段。port 必须来自实际加载的配置，不能使用旧默认值。
RUNTIME_SETTING_FIELDS = {
    "appName": "app_name",
    "debug": "debug",
    "port": "port",
    "databaseUrl": "database_url",
    "redisUrl": "redis_url",
    "sipRegistrar": "sip_registrar",
    "extRangeStart": "sip_extension_range_start",
    "extRangeEnd": "sip_extension_range_end",
    "sipPassword": "sip_password",
    "ippbxUrl": "ippbx_web_url",
    "ippbxUser": "ippbx_web_user",
    "ippbxPassword": "ippbx_web_password",
}

# 无运行时/存储值时的安全兜底；不包含端口或任何默认凭据。
DEFAULT_SETTINGS: dict[str, Any] = {
    "appName": "IPPBX 自动化测试平台",
    "debug": False,
    "databaseUrl": "",
    "redisUrl": "",
    "sipRegistrar": "",
    "extRangeStart": 633000,
    "extRangeEnd": 634999,
    "sipPassword": "",
    "ippbxUrl": "",
    "ippbxUser": "",
    "ippbxPassword": "",
}


@dataclass(frozen=True)
class SettingsMigrationResult:
    """迁移结果只包含数量与键名，绝不包含明文或密文。"""

    scanned: int
    migrated: tuple[str, ...]
    already_encrypted: tuple[str, ...]
    skipped: int


def _runtime_defaults() -> dict[str, Any]:
    """读取当前进程实际加载的配置，避免把配置默认值误报为运行时值。"""
    from app.config import get_settings

    runtime = get_settings()
    data = dict(DEFAULT_SETTINGS)
    for key, attribute in RUNTIME_SETTING_FIELDS.items():
        data[key] = getattr(runtime, attribute, data.get(key))
    return data


def _has_secret(key: str, value: Any) -> bool:
    return is_sensitive_setting(key, value)


def _is_secret_placeholder(value: Any) -> bool:
    """识别 GET 掩码及常见脱敏占位值，防止旧客户端回写破坏真实 secret。"""
    if not isinstance(value, str):
        return False
    normalized = value.strip().casefold()
    if normalized in _SECRET_PLACEHOLDERS:
        return True
    return len(normalized) >= 4 and set(normalized) == {"*"}


def _decode_value(raw: Optional[str]) -> Any:
    """将存储的 Text 值解码为 Python 对象（JSON 优先，失败则返回原字符串）"""
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _encode_value(value: Any) -> str:
    """将 Python 对象编码为 Text 存储（JSON 序列化）"""
    return json.dumps(value, ensure_ascii=False)


def _decrypt_stored_setting(key: str, value: Any) -> Any:
    """解密存储值；错误密钥/损坏密文 fail-closed，不回退为明文。"""
    try:
        return decrypt_secret(value, setting_key=key)
    except SettingsCryptoError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("")
async def get_settings(session: AsyncSession = Depends(get_session)):
    """返回可编辑设置；敏感值仅暴露 has_secret/掩码，不返回原值。"""
    from app.models.settings_model import SettingsModel

    result = await session.execute(select(SettingsModel))
    rows = result.scalars().all()

    data = _runtime_defaults()
    for row in rows:
        # 未知历史键可能包含凭据，不对外暴露。
        # port 是运行时配置：存储中的旧值不能覆盖当前进程实际端口。
        if row.key in KNOWN_SETTINGS and row.key != "port":
            value = _decode_value(row.value)
            if row.key in MASKABLE_SETTING_KEYS:
                value = _decrypt_stored_setting(row.key, value)
            data[row.key] = value

    has_secret = {key: _has_secret(key, data.get(key)) for key in MASKABLE_SETTING_KEYS}
    for key in SECRET_SETTING_KEYS:
        data[key] = MASKED_SECRET if has_secret[key] else None
    if has_secret["redisUrl"]:
        data["redisUrl"] = MASKED_SECRET
    data["has_secret"] = has_secret

    return data


@router.put("")
async def update_settings(
    payload: dict,
    session: AsyncSession = Depends(get_session),
    _admin: dict = Depends(require_scope_when_enabled("settings:write")),
):
    """更新系统设置（upsert）。请求体为扁平 key→value 字典。"""
    from app.models.settings_model import SettingsModel

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")

    # 拉取现有记录构建 key→row 映射
    result = await session.execute(select(SettingsModel))
    existing: dict[str, SettingsModel] = {r.key: r for r in result.scalars().all()}

    # 先完成所有编码/加密，再修改 ORM 对象，确保缺密钥时整个请求 fail-closed。
    updates: list[tuple[str, str]] = []
    has_sensitive_write = False
    for key, value in payload.items():
        if key not in KNOWN_SETTINGS:
            # 未知键忽略，避免污染配置表
            logger.debug("Ignoring unknown setting key: %s", key)
            continue
        if key in MASKABLE_SETTING_KEYS and (value is None or _is_secret_placeholder(value)):
            # None 表示未设置，掩码表示“保持原值”；两者都不能覆盖真实 secret。
            logger.debug("Ignoring secret placeholder for setting key: %s", key)
            continue

        if is_sensitive_setting(key, value):
            has_sensitive_write = True
            try:
                # 密文直接以 enc:v1:<token> 落库，不再额外套 JSON 字符串引号。
                encoded = encrypt_secret(value)
            except MissingSettingsEncryptionKey as exc:
                raise HTTPException(
                    status_code=503,
                    detail=(f"Cannot save sensitive setting {key}: IPPBX_SETTINGS_ENCRYPTION_KEY must be configured"),
                ) from exc
            except SettingsCryptoError as exc:
                raise HTTPException(
                    status_code=503,
                    detail=(
                        f"Cannot save sensitive setting {key}: IPPBX_SETTINGS_ENCRYPTION_KEY must be a valid Fernet key"
                    ),
                ) from exc
        else:
            # 空值用于显式清除 secret；无密码的 Redis URL 保持可读。
            encoded = _encode_value(value)
        updates.append((key, encoded))

    if has_sensitive_write:
        # 已有密文必须能被当前密钥解开，避免错误但合法的密钥写入新密文，
        # 造成同一张表混合多把密钥、后续读取全面失败。
        for existing_key, row in existing.items():
            if existing_key in MASKABLE_SETTING_KEYS:
                stored = _decode_value(row.value)
                if is_encrypted(stored):
                    _decrypt_stored_setting(existing_key, stored)

    for key, encoded in updates:
        row = existing.get(key)
        if row is None:
            row = SettingsModel(
                key=key,
                value=encoded,
                category=KNOWN_SETTINGS[key],
                description=key,
            )
            session.add(row)
        else:
            row.value = encoded

    await session.flush()
    await session.commit()
    # get_db_session 依赖会在正常退出时 commit

    return {"success": True, "updated": [key for key, _encoded in updates]}


async def migrate_plaintext_settings(
    session: AsyncSession,
    *,
    dry_run: bool = False,
) -> SettingsMigrationResult:
    """一次性加密 settings 表中的历史明文敏感值，幂等且不输出明文。

    调用方负责 commit；脚本入口默认 dry-run，只有 ``--apply`` 才提交。
    所有密文会先用当前密钥验证，再统一修改 ORM 对象；缺密钥、错误密钥或
    损坏密文都会在写入前失败，避免部分迁移。
    """
    from app.models.settings_model import SettingsModel

    validate_encryption_key()
    result = await session.execute(select(SettingsModel))
    rows = result.scalars().all()

    planned: list[tuple[Any, str]] = []
    migrated: list[str] = []
    already_encrypted: list[str] = []
    skipped = 0

    for row in rows:
        if row.key not in MASKABLE_SETTING_KEYS:
            skipped += 1
            continue
        value = _decode_value(row.value)
        if is_encrypted(value):
            # 验证已有密文确实属于当前密钥，防止用错误密钥执行部分迁移。
            decrypt_secret(value, setting_key=row.key, warn_plaintext=False)
            already_encrypted.append(row.key)
            continue
        if not is_sensitive_setting(row.key, value):
            skipped += 1
            continue
        encrypted = encrypt_secret(value)
        planned.append((row, encrypted))
        migrated.append(row.key)

    if not dry_run:
        for row, encrypted in planned:
            row.value = encrypted
        if planned:
            await session.flush()

    return SettingsMigrationResult(
        scanned=len(rows),
        migrated=tuple(migrated),
        already_encrypted=tuple(already_encrypted),
        skipped=skipped,
    )


async def _migration_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Encrypt legacy plaintext values in the settings table (dry-run by default)."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="commit the migration; without this flag no values are written",
    )
    args = parser.parse_args(argv)

    from app.db.session import close_database, get_async_session_factory, init_database

    await init_database()
    try:
        factory = get_async_session_factory()
        async with factory() as session:
            try:
                result = await migrate_plaintext_settings(session, dry_run=not args.apply)
                if args.apply and result.migrated:
                    await session.commit()
            except Exception:
                await session.rollback()
                raise
    finally:
        await close_database()

    print(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    """迁移脚本入口；失败时不输出明文或密钥。"""
    try:
        return asyncio.run(_migration_cli(argv))
    except SettingsCryptoError as exc:
        logger.error("Settings migration failed: %s", exc)
        return 1
    except Exception as exc:
        logger.error("Settings migration failed (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
