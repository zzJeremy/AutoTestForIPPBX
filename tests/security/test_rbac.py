"""FB03 RBAC 单元测试：用户模型、环境管理员引导和数据库密码优先级。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api import auth_api
from app.models.user import User, UserRole
from app.security import auth as auth_module
from app.security.passwords import hash_password, verify_password

pytestmark = pytest.mark.unit

BOOTSTRAP_PASSWORD = "bootstrap-test-password-2026"
DATABASE_PASSWORD = "database-test-password-2026"


@pytest.fixture(autouse=True)
def clear_auth_environment(monkeypatch):
    monkeypatch.delenv("IPPBX_AUTH_USERS", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_PASSWORD", raising=False)


@pytest.fixture(autouse=True)
def clear_revocation_store():
    auth_module.clear_revocations()
    yield
    auth_module.clear_revocations()


@pytest.fixture(autouse=True)
def isolate_auth_settings(monkeypatch):
    """避免默认 settings.redis_url 让单元测试写入真实 Redis。"""
    monkeypatch.setattr(auth_module, "_get_settings", _settings)


def _settings():
    return SimpleNamespace(
        auth_enabled=True,
        jwt_secret="rbac-unit-test-secret",
        jwt_algorithm="HS256",
        jwt_expire_minutes=30,
        allow_auth_disabled=False,
    )


def _session_returning(user):
    session = MagicMock()
    session.scalar = AsyncMock(return_value=user)
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


def test_user_model_contract_has_unique_login_and_rbac_fields():
    columns = User.__table__.columns

    assert columns["username"].unique is True
    assert columns["password_hash"].nullable is False
    assert set(columns["role"].type.enums) == {"admin", "operator"}
    assert columns["disabled"].server_default is not None
    assert columns["created_at"].server_default is not None
    assert columns["updated_at"].server_default is not None


async def test_bootstrap_admin_is_created_with_bcrypt_hash(monkeypatch):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", BOOTSTRAP_PASSWORD)
    session = _session_returning(None)

    created = await auth_api._ensure_bootstrap_admin(session)

    assert created.username == "bootstrap-admin"
    assert created.role is UserRole.ADMIN
    assert created.disabled is False
    assert created.password_hash.startswith(("$2a$", "$2b$", "$2y$"))
    assert verify_password(BOOTSTRAP_PASSWORD, created.password_hash)
    session.add.assert_called_once_with(created)
    session.flush.assert_awaited_once()


async def test_existing_bootstrap_user_is_never_promoted_or_overwritten(monkeypatch):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", BOOTSTRAP_PASSWORD)
    original_hash = hash_password(DATABASE_PASSWORD)
    existing = User(
        username="bootstrap-admin",
        password_hash=original_hash,
        role=UserRole.OPERATOR,
        disabled=True,
    )
    session = _session_returning(existing)

    ensured = await auth_api._ensure_bootstrap_admin(session)

    assert ensured is existing
    assert ensured.password_hash == original_hash
    assert ensured.role is UserRole.OPERATOR
    assert ensured.disabled is True
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


async def test_database_operator_login_mints_role_claim(monkeypatch):
    operator = User(
        username="operator",
        password_hash=hash_password(DATABASE_PASSWORD),
        role=UserRole.OPERATOR,
    )
    session = _session_returning(operator)
    monkeypatch.setattr(auth_module, "_get_settings", _settings)

    response = await auth_api.login(
        auth_api.LoginRequest(username="operator", password=DATABASE_PASSWORD),
        session=session,
    )
    claims = auth_module.decode_token(response.access_token)

    assert response.username == "operator"
    assert response.role == "operator"
    assert claims["sub"] == "operator"
    assert claims["role"] == "operator"
    assert claims["scopes"] == ["read:all"]


async def test_bootstrap_login_uses_database_password_after_first_creation(monkeypatch):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", BOOTSTRAP_PASSWORD)
    original_hash = hash_password(DATABASE_PASSWORD)
    existing = User(
        username="bootstrap-admin",
        password_hash=original_hash,
        role=UserRole.OPERATOR,
    )
    session = _session_returning(existing)
    monkeypatch.setattr(auth_module, "_get_settings", _settings)

    response = await auth_api.login(
        auth_api.LoginRequest(username="bootstrap-admin", password=DATABASE_PASSWORD),
        session=session,
    )
    assert response.role is UserRole.OPERATOR
    assert auth_module.decode_token(response.access_token)["role"] == "operator"

    with pytest.raises(HTTPException) as exc:
        await auth_api.login(
            auth_api.LoginRequest(username="bootstrap-admin", password=BOOTSTRAP_PASSWORD),
            session=session,
        )
    assert exc.value.status_code == 401
    assert existing.password_hash == original_hash


async def test_disabled_database_user_cannot_login(monkeypatch):
    disabled = User(
        username="disabled-admin",
        password_hash=hash_password(DATABASE_PASSWORD),
        role=UserRole.ADMIN,
        disabled=True,
    )
    session = _session_returning(disabled)
    monkeypatch.setattr(auth_module, "_get_settings", _settings)

    with pytest.raises(HTTPException) as exc:
        await auth_api.login(
            auth_api.LoginRequest(username="disabled-admin", password=DATABASE_PASSWORD),
            session=session,
        )

    assert exc.value.status_code == 401
    assert exc.value.detail == "Invalid credentials"


async def test_unknown_unicode_database_user_fails_closed(monkeypatch):
    session = _session_returning(None)
    monkeypatch.setattr(auth_module, "_get_settings", _settings)

    with pytest.raises(HTTPException) as exc:
        await auth_api.login(
            auth_api.LoginRequest(username="不存在-用户", password="错误-密码-测试-值"),
            session=session,
        )

    assert exc.value.status_code == 401
    assert exc.value.detail == "Invalid credentials"


@pytest.mark.parametrize("claims", [{"sub": "legacy"}, {"sub": "guest", "role": "guest"}])
async def test_write_admin_guard_rejects_missing_or_unknown_role(monkeypatch, claims):
    from app.security.deps import require_admin_when_enabled

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)

    with pytest.raises(HTTPException) as exc:
        await require_admin_when_enabled(claims)

    assert exc.value.status_code == 403


async def test_write_admin_guard_allows_admin_and_anonymous_when_disabled(monkeypatch):
    from app.security.deps import require_admin_when_enabled

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    admin_claims = {"sub": "root", "role": "admin"}
    assert await require_admin_when_enabled(admin_claims) is admin_claims

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: False)
    anonymous = {"sub": "anonymous"}
    assert await require_admin_when_enabled(anonymous) is anonymous


async def test_get_current_user_missing_token_returns_401_when_auth_enabled(monkeypatch):
    from app.security import deps as deps_module

    monkeypatch.setattr(deps_module, "is_auth_enabled", lambda: True)

    with pytest.raises(HTTPException) as exc:
        await deps_module.get_current_user(None)

    assert exc.value.status_code == 401


async def test_get_current_user_maps_oidc_outage_to_503(monkeypatch):
    from app.security import deps as deps_module
    from app.security import oidc

    monkeypatch.setattr(deps_module, "is_auth_enabled", lambda: True)

    def _raise(*_args, **_kwargs):
        raise oidc.OIDCUnavailableError("OIDC endpoint unavailable")

    monkeypatch.setattr(deps_module, "decode_token", _raise)
    with pytest.raises(HTTPException) as exc:
        await deps_module.get_current_user(SimpleNamespace(credentials="token"))
    assert exc.value.status_code == 503


def _clock(monkeypatch, value: float = 1_700_000_000.0):
    current = {"now": value}
    monkeypatch.setattr(auth_module, "_now", lambda: current["now"])
    return current


def test_revoke_token_by_jti_rejects_only_that_token(monkeypatch):
    monkeypatch.setattr(auth_module, "_get_settings", _settings)
    clock = _clock(monkeypatch)
    first = auth_module.create_access_token(
        "alice", extra_claims={"role": "operator", "scopes": ["read:all"]}
    )
    second = auth_module.create_access_token(
        "alice", extra_claims={"role": "operator", "scopes": ["read:all"]}
    )
    first_claims = auth_module.decode_token(first)
    assert first_claims["jti"] != auth_module.decode_token(second)["jti"]

    expires_at = auth_module.revoke_token(
        subject="alice", jti=first_claims["jti"], exp=first_claims["exp"]
    )
    assert expires_at == first_claims["exp"]
    assert auth_module.is_revoked(first_claims) is True
    assert auth_module.is_revoked(first) is True
    with pytest.raises(auth_module.InvalidTokenError):
        auth_module.decode_token(first)

    # 同用户另一 token 不受影响
    assert auth_module.is_revoked(second) is False
    assert auth_module.decode_token(second)["sub"] == "alice"

    # TTL 到 exp 后条目自动清理
    clock["now"] = float(first_claims["exp"]) + 1
    assert auth_module.is_revoked(first_claims) is False
    assert auth_module.revocation_cache_size() == 0


def test_revoke_token_by_subject_and_exp_without_jti(monkeypatch):
    import time

    import jwt as pyjwt

    monkeypatch.setattr(auth_module, "_get_settings", _settings)
    now = time.time()
    _clock(monkeypatch, value=now)
    settings = _settings()
    exp = int(now) + 1800
    token = pyjwt.encode(
        {"sub": "bob", "role": "operator", "exp": exp},
        settings.jwt_secret,
        algorithm="HS256",
    )
    claims = auth_module.decode_token(token)
    assert "jti" not in claims

    auth_module.revoke_token(subject="bob", exp=claims["exp"], ttl=1800)
    assert auth_module.is_revoked(claims) is True
    with pytest.raises(auth_module.InvalidTokenError, match="revoked"):
        auth_module.decode_token(token)

    other = pyjwt.encode(
        {"sub": "bob", "role": "operator", "exp": int(now) + 3600},
        settings.jwt_secret,
        algorithm="HS256",
    )
    assert auth_module.decode_token(other)["sub"] == "bob"


def test_revocation_ttl_cleanup_and_other_tokens_unaffected(monkeypatch):
    _clock(monkeypatch)
    auth_module.revoke_token(subject="alice", ttl=10)
    auth_module.revoke_token(jti="jti-1", ttl=20)
    assert auth_module.is_revoked({"sub": "alice", "exp": 1_700_001_800}) is True
    assert auth_module.is_revoked({"sub": "bob", "exp": 1_700_001_800}) is False
    assert auth_module.is_revoked({"sub": "alice", "jti": "jti-1"}) is True
    assert auth_module.revocation_cache_size() == 2

    monkeypatch.setattr(auth_module, "_now", lambda: 1_700_000_011.0)
    assert auth_module.is_revoked({"sub": "alice", "exp": 1_700_001_800}) is False
    assert auth_module.is_revoked({"jti": "jti-1"}) is True
    assert auth_module.revocation_cache_size() == 1

    monkeypatch.setattr(auth_module, "_now", lambda: 1_700_000_021.0)
    assert auth_module.is_revoked({"jti": "jti-1"}) is False
    assert auth_module.revocation_cache_size() == 0


def test_revoke_token_requires_subject_or_jti(monkeypatch):
    _clock(monkeypatch)
    with pytest.raises(ValueError):
        auth_module.revoke_token(ttl=10)
    # 已过期的 exp 不写入吊销表
    assert auth_module.revoke_token(subject="alice", exp=1_699_999_000) < 1_700_000_000
    assert auth_module.revocation_cache_size() == 0


async def test_require_scope_guard_enforces_case_write_scope(monkeypatch):
    from app.security.deps import require_scope_when_enabled

    guard = require_scope_when_enabled("case:write")
    assert guard.__name__ == "require_scope_when_enabled"
    assert guard.required_scope == "case:write"

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    admin = {"sub": "root", "role": "admin"}
    assert await guard(admin) is admin

    granted = {"sub": "op", "role": "operator", "scopes": ["case:write"]}
    assert await guard(granted) is granted

    with pytest.raises(HTTPException) as exc:
        await guard({"sub": "op", "role": "operator"})
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await guard({"sub": "op", "role": "operator", "scopes": ["plan:write"]})
    assert exc.value.status_code == 403

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: False)
    anonymous = {"sub": "anonymous"}
    assert await guard(anonymous) is anonymous
