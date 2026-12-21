"""系统设置 API 安全回归：敏感值加密、脱敏、占位值防覆盖、运行时端口。"""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app import config as app_config
from app.api import settings_api
from app.security import settings_crypto

pytestmark = [pytest.mark.unit, pytest.mark.security]

MASK = "********"
DB_SECRET = "postgresql+asyncpg://test_user:ExampleUrlsecret005@db.invalid:5432/test_db"
SIP_SECRET = "test-sip-secret"
IPPBX_SECRET = "test-ippbx-secret"
REDIS_SECRET = "redis://:ExampleUrlsecret006@cache.invalid:6379/0"


@pytest.fixture
def runtime_settings(monkeypatch):
    runtime = SimpleNamespace(
        app_name="Runtime platform",
        debug=False,
        port=18003,
        database_url="",
        redis_url="redis://cache.invalid:6379/0",
        sip_registrar="sip.invalid:5060",
        sip_extension_range_start=633000,
        sip_extension_range_end=634999,
        sip_password="",
        ippbx_web_url="https://device.invalid",
        ippbx_web_user="tester",
        ippbx_web_password="",
        settings_encryption_key=Fernet.generate_key().decode("ascii"),
    )
    monkeypatch.setattr(app_config, "get_settings", lambda: runtime)
    return runtime


def _row(key, value):
    return SimpleNamespace(key=key, value=json.dumps(value, ensure_ascii=False))


def _encrypted_row(key, value, encryption_key):
    return SimpleNamespace(
        key=key,
        value=settings_crypto.encrypt_secret(value, key=encryption_key),
    )


def _session(rows=()):
    result = MagicMock()
    result.scalars.return_value.all.return_value = list(rows)
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


def _assert_no_secret(response, *secrets):
    serialized = json.dumps(response, ensure_ascii=False)
    for secret in secrets:
        assert secret not in serialized


async def test_get_masks_secrets_and_uses_runtime_port(runtime_settings):
    runtime_settings.database_url = DB_SECRET
    runtime_settings.sip_password = SIP_SECRET
    runtime_settings.ippbx_web_password = IPPBX_SECRET
    runtime_settings.redis_url = REDIS_SECRET
    session = _session(
        [
            _row("appName", "Saved platform"),
            _row("debug", True),
            _row("port", 8000),
            _row("sipRegistrar", "sip.saved.invalid:5061"),
            _row("extRangeStart", 710000),
            _row("extRangeEnd", 719999),
        ]
    )

    response = await settings_api.get_settings(session=session)

    assert response["port"] == runtime_settings.port == 18003
    assert response["appName"] == "Saved platform"
    assert response["debug"] is True
    assert response["sipRegistrar"] == "sip.saved.invalid:5061"
    assert response["extRangeStart"] == 710000
    assert response["extRangeEnd"] == 719999
    assert response["databaseUrl"] == MASK
    assert response["sipPassword"] == MASK
    assert response["ippbxPassword"] == MASK
    assert response["redisUrl"] == MASK
    assert response["has_secret"] == {
        "databaseUrl": True,
        "redisUrl": True,
        "sipPassword": True,
        "ippbxPassword": True,
    }
    _assert_no_secret(response, DB_SECRET, SIP_SECRET, IPPBX_SECRET, REDIS_SECRET)


async def test_get_masks_stored_secrets(runtime_settings):
    session = _session(
        [
            _row("databaseUrl", DB_SECRET),
            _row("redisUrl", REDIS_SECRET),
            _row("sipPassword", SIP_SECRET),
            _row("ippbxPassword", IPPBX_SECRET),
        ]
    )

    response = await settings_api.get_settings(session=session)

    assert response["databaseUrl"] == MASK
    assert response["redisUrl"] == MASK
    assert response["sipPassword"] == MASK
    assert response["ippbxPassword"] == MASK
    assert all(response["has_secret"].values())
    _assert_no_secret(response, DB_SECRET, REDIS_SECRET, SIP_SECRET, IPPBX_SECRET)


async def test_get_masks_stored_encrypted_secrets(runtime_settings):
    key = runtime_settings.settings_encryption_key
    rows = [
        _encrypted_row("databaseUrl", DB_SECRET, key),
        _encrypted_row("redisUrl", REDIS_SECRET, key),
        _encrypted_row("sipPassword", SIP_SECRET, key),
        _encrypted_row("ippbxPassword", IPPBX_SECRET, key),
    ]

    response = await settings_api.get_settings(session=_session(rows))

    assert all(response["has_secret"].values())
    assert response["databaseUrl"] == MASK
    assert response["redisUrl"] == MASK
    assert response["sipPassword"] == MASK
    assert response["ippbxPassword"] == MASK
    _assert_no_secret(
        response,
        DB_SECRET,
        REDIS_SECRET,
        SIP_SECRET,
        IPPBX_SECRET,
        *(row.value for row in rows),
    )


async def test_get_reads_legacy_plaintext_with_explicit_warning(runtime_settings, monkeypatch, caplog):
    runtime_settings.settings_encryption_key = ""
    session = _session([_row("sipPassword", SIP_SECRET)])

    with caplog.at_level(logging.WARNING):
        response = await settings_api.get_settings(session=session)

    assert response["sipPassword"] == MASK
    assert response["has_secret"]["sipPassword"] is True
    assert "sipPassword" in caplog.text
    assert "plaintext" in caplog.text.lower()
    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in caplog.text
    assert SIP_SECRET not in caplog.text


async def test_get_with_wrong_key_fails_closed(runtime_settings):
    row = _encrypted_row("sipPassword", SIP_SECRET, Fernet.generate_key().decode("ascii"))

    with pytest.raises(HTTPException) as exc_info:
        await settings_api.get_settings(session=_session([row]))

    assert exc_info.value.status_code == 503
    assert SIP_SECRET not in exc_info.value.detail
    assert row.value not in exc_info.value.detail


async def test_get_reports_unset_secrets_without_defaults(runtime_settings):
    response = await settings_api.get_settings(session=_session())

    assert response["databaseUrl"] is None
    assert response["sipPassword"] is None
    assert response["ippbxPassword"] is None
    assert response["has_secret"] == {
        "databaseUrl": False,
        "redisUrl": False,
        "sipPassword": False,
        "ippbxPassword": False,
    }
    assert response["redisUrl"] == runtime_settings.redis_url


async def test_get_does_not_expose_unknown_stored_keys(runtime_settings):
    response = await settings_api.get_settings(session=_session([_row("jwtSecret", "test-unknown-secret")]))

    assert "jwtSecret" not in response
    _assert_no_secret(response, "test-unknown-secret")


@pytest.mark.parametrize("placeholder", [MASK, "******", "REDACTED", "<redacted>"])
async def test_put_ignores_secret_placeholders(runtime_settings, placeholder):
    rows = [
        _row("databaseUrl", DB_SECRET),
        _row("redisUrl", REDIS_SECRET),
        _row("sipPassword", SIP_SECRET),
        _row("ippbxPassword", IPPBX_SECRET),
    ]
    original_values = {row.key: row.value for row in rows}
    session = _session(rows)

    response = await settings_api.update_settings(
        payload={
            "appName": "Updated platform",
            "databaseUrl": placeholder,
            "redisUrl": placeholder,
            "sipPassword": placeholder,
            "ippbxPassword": placeholder,
        },
        session=session,
    )

    assert {row.key: row.value for row in rows} == original_values
    assert response == {"success": True, "updated": ["appName"]}
    assert [call.args[0].key for call in session.add.call_args_list] == ["appName"]


async def test_put_ignores_null_secret_placeholders(runtime_settings):
    row = _row("sipPassword", SIP_SECRET)
    session = _session([row])

    response = await settings_api.update_settings(payload={"sipPassword": None}, session=session)

    assert json.loads(row.value) == SIP_SECRET
    assert response["updated"] == []


async def test_put_placeholders_do_not_require_encryption_key(runtime_settings):
    runtime_settings.settings_encryption_key = ""
    row = _row("sipPassword", SIP_SECRET)
    session = _session([row])

    response = await settings_api.update_settings(payload={"sipPassword": MASK, "appName": "Updated"}, session=session)

    assert json.loads(row.value) == SIP_SECRET
    assert response == {"success": True, "updated": ["appName"]}


async def test_put_allows_explicit_empty_secret_value_without_key(runtime_settings):
    runtime_settings.settings_encryption_key = ""
    row = _row("sipPassword", SIP_SECRET)
    session = _session([row])

    response = await settings_api.update_settings(payload={"sipPassword": ""}, session=session)

    assert json.loads(row.value) == ""
    assert response["updated"] == ["sipPassword"]


async def test_put_accepts_new_secret_values(runtime_settings):
    session = _session()
    secrets = {
        "databaseUrl": DB_SECRET,
        "sipPassword": "replacement-test-sip-secret",
        "ippbxPassword": "replacement-test-ippbx-secret",
    }

    response = await settings_api.update_settings(payload=secrets, session=session)

    stored = {call.args[0].key: call.args[0].value for call in session.add.call_args_list}
    assert set(stored) == set(secrets)
    for key, secret in secrets.items():
        assert stored[key].startswith("enc:v1:")
        assert secret not in stored[key]
        assert settings_crypto.decrypt_secret(stored[key], key=runtime_settings.settings_encryption_key) == secret
    assert response["updated"] == ["databaseUrl", "sipPassword", "ippbxPassword"]


async def test_put_encrypts_redis_url_only_when_it_contains_password(runtime_settings):
    session = _session()

    response = await settings_api.update_settings(payload={"redisUrl": REDIS_SECRET}, session=session)

    stored = session.add.call_args_list[0].args[0].value
    assert stored.startswith("enc:v1:")
    assert REDIS_SECRET not in stored
    assert settings_crypto.decrypt_secret(stored, key=runtime_settings.settings_encryption_key) == REDIS_SECRET
    assert response["updated"] == ["redisUrl"]


async def test_put_keeps_redis_url_without_password_readable(runtime_settings):
    session = _session()
    redis_url = "redis://cache.invalid:6379/0"

    await settings_api.update_settings(payload={"redisUrl": redis_url}, session=session)

    stored = session.add.call_args_list[0].args[0].value
    assert json.loads(stored) == redis_url
    assert not settings_crypto.is_encrypted(stored)


@pytest.mark.parametrize("configured_key", ["", "not-a-valid-fernet-key"])
async def test_put_secret_without_valid_key_is_atomic_and_fail_closed(runtime_settings, configured_key):
    runtime_settings.settings_encryption_key = configured_key
    row = _row("appName", "Old platform")
    session = _session([row])

    with pytest.raises(HTTPException) as exc_info:
        await settings_api.update_settings(
            payload={"appName": "New platform", "sipPassword": SIP_SECRET},
            session=session,
        )

    assert exc_info.value.status_code == 503
    assert "IPPBX_SETTINGS_ENCRYPTION_KEY" in exc_info.value.detail
    assert SIP_SECRET not in exc_info.value.detail
    assert json.loads(row.value) == "Old platform"
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


async def test_put_updates_existing_ciphertext_with_matching_key(runtime_settings):
    row = _encrypted_row("sipPassword", SIP_SECRET, runtime_settings.settings_encryption_key)
    session = _session([row])
    replacement = "replacement-test-sip-secret"

    response = await settings_api.update_settings(payload={"sipPassword": replacement}, session=session)

    assert response["updated"] == ["sipPassword"]
    assert row.value.startswith("enc:v1:")
    assert settings_crypto.decrypt_secret(row.value, key=runtime_settings.settings_encryption_key) == replacement
    session.add.assert_not_called()
    session.flush.assert_awaited_once()


async def test_put_wrong_key_does_not_create_mixed_ciphertext(runtime_settings):
    row = _encrypted_row("sipPassword", SIP_SECRET, Fernet.generate_key().decode("ascii"))
    original = row.value
    session = _session([row])

    with pytest.raises(HTTPException) as exc_info:
        await settings_api.update_settings(payload={"ippbxPassword": IPPBX_SECRET}, session=session)

    assert exc_info.value.status_code == 503
    assert row.value == original
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


async def test_put_keeps_non_sensitive_settings_writable(runtime_settings):
    rows = [_row("appName", "Old platform"), _row("debug", False)]
    session = _session(rows)

    response = await settings_api.update_settings(
        payload={
            "appName": "New platform",
            "debug": True,
            "port": 19003,
            "sipRegistrar": "sip.new.invalid:5062",
            "unknownSetting": "ignored",
        },
        session=session,
    )

    assert json.loads(rows[0].value) == "New platform"
    assert json.loads(rows[1].value) is True
    added = {call.args[0].key: json.loads(call.args[0].value) for call in session.add.call_args_list}
    assert added == {"port": 19003, "sipRegistrar": "sip.new.invalid:5062"}
    assert response["updated"] == ["appName", "debug", "port", "sipRegistrar"]


async def test_migrate_plaintext_settings_is_idempotent_and_never_outputs_secrets(runtime_settings, caplog, capsys):
    rows = [
        _row("databaseUrl", DB_SECRET),
        _row("sipPassword", SIP_SECRET),
        _row("ippbxPassword", IPPBX_SECRET),
        _row("redisUrl", REDIS_SECRET),
        _row("redisUrlNoPassword", "ignored"),
        _row("appName", "Plain but not sensitive"),
    ]
    session = _session(rows)
    secrets = (DB_SECRET, SIP_SECRET, IPPBX_SECRET, REDIS_SECRET)

    with caplog.at_level(logging.WARNING):
        result = await settings_api.migrate_plaintext_settings(session=session)

    assert result.scanned == len(rows)
    assert result.migrated == ("databaseUrl", "sipPassword", "ippbxPassword", "redisUrl")
    assert result.already_encrypted == ()
    assert result.skipped == 2
    for row in rows[:4]:
        assert row.value.startswith("enc:v1:")
        assert all(secret not in row.value for secret in secrets)
        assert (
            settings_crypto.decrypt_secret(
                row.value,
                key=runtime_settings.settings_encryption_key,
                warn_plaintext=False,
            )
            in secrets
        )
    assert json.loads(rows[4].value) == "ignored"
    assert json.loads(rows[5].value) == "Plain but not sensitive"
    session.flush.assert_awaited_once()
    assert all(secret not in repr(result) for secret in secrets)
    assert all(secret not in caplog.text for secret in secrets)
    assert all(secret not in capsys.readouterr().out for secret in secrets)

    first_values = [row.value for row in rows]
    second = await settings_api.migrate_plaintext_settings(session=session)

    assert second.migrated == ()
    assert second.already_encrypted == ("databaseUrl", "sipPassword", "ippbxPassword", "redisUrl")
    assert [row.value for row in rows] == first_values
    assert session.flush.await_count == 1


async def test_migrate_plaintext_settings_dry_run_does_not_write(runtime_settings):
    row = _row("sipPassword", SIP_SECRET)
    original = row.value
    session = _session([row])

    result = await settings_api.migrate_plaintext_settings(session=session, dry_run=True)

    assert result.migrated == ("sipPassword",)
    assert row.value == original
    session.flush.assert_not_awaited()


async def test_migrate_plaintext_settings_requires_key_before_writing(runtime_settings):
    runtime_settings.settings_encryption_key = ""
    row = _row("sipPassword", SIP_SECRET)
    original = row.value
    session = _session([row])

    with pytest.raises(settings_crypto.MissingSettingsEncryptionKey):
        await settings_api.migrate_plaintext_settings(session=session)

    assert row.value == original
    session.flush.assert_not_awaited()


async def test_migrate_plaintext_settings_wrong_key_is_atomic(runtime_settings):
    rows = [
        _row("sipPassword", SIP_SECRET),
        _encrypted_row("ippbxPassword", IPPBX_SECRET, Fernet.generate_key().decode("ascii")),
    ]
    originals = [row.value for row in rows]
    session = _session(rows)

    with pytest.raises(settings_crypto.SettingsDecryptionError):
        await settings_api.migrate_plaintext_settings(session=session)

    assert [row.value for row in rows] == originals
    session.flush.assert_not_awaited()


async def test_migrate_skips_redis_url_without_password(runtime_settings):
    redis_url = "redis://cache.invalid:6379/0"
    row = _row("redisUrl", redis_url)
    original = row.value
    session = _session([row])

    result = await settings_api.migrate_plaintext_settings(session=session)

    assert result.migrated == ()
    assert result.already_encrypted == ()
    assert result.skipped == 1
    assert row.value == original
    session.flush.assert_not_awaited()


def test_migration_cli_failure_does_not_output_exception_values(monkeypatch, caplog, capsys):
    async def fail(_argv):
        raise RuntimeError(SIP_SECRET)

    monkeypatch.setattr(settings_api, "_migration_cli", fail)

    assert settings_api.main([]) == 1
    assert SIP_SECRET not in caplog.text
    assert SIP_SECRET not in capsys.readouterr().out


async def test_migration_cli_creates_session_from_factory(monkeypatch):
    from app import db as db_module

    session = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    init_database = AsyncMock()
    close_database = AsyncMock()
    migrate = AsyncMock(
        return_value=settings_api.SettingsMigrationResult(
            scanned=0, migrated=(), already_encrypted=(), skipped=0
        )
    )

    monkeypatch.setattr(db_module.session, "init_database", init_database)
    monkeypatch.setattr(db_module.session, "get_async_session_factory", lambda: factory)
    monkeypatch.setattr(db_module.session, "close_database", close_database)
    monkeypatch.setattr(settings_api, "migrate_plaintext_settings", migrate)

    assert await settings_api._migration_cli([]) == 0
    factory.assert_called_once_with()
    migrate.assert_awaited_once_with(session, dry_run=True)
    session.commit.assert_not_awaited()
    close_database.assert_awaited_once()
