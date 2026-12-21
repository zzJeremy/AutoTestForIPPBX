"""FB03 用户权限管理 HTTP 契约与最后管理员保护测试。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import auth_api
from app.api.deps import get_session
from app.models.user import User, UserRole
from app.security import auth as auth_module
from app.security import oidc
from app.security.passwords import hash_password, verify_password

pytestmark = pytest.mark.unit

ADMIN_PASSWORD = "admin-test-password-2026"
OPERATOR_PASSWORD = "operator-test-password-2026"
NEW_PASSWORD = "replacement-test-password-2026"


@pytest.fixture(autouse=True)
def _clear_revocation_store():
    auth_module.clear_revocations()
    oidc.reset_oidc_user_cache_backend_state()
    yield
    auth_module.clear_revocations()
    oidc.reset_oidc_user_cache_backend_state()


class _AsyncSessionAdapter:
    """把同步 SQLite session 适配成端点使用的异步方法，避免连接 live DB。"""

    def __init__(self, session: Session):
        self.sync = session

    def add(self, instance):
        self.sync.add(instance)

    async def scalar(self, statement):
        return self.sync.scalar(statement)

    async def execute(self, statement):
        return self.sync.execute(statement)

    async def flush(self):
        self.sync.flush()

    async def refresh(self, instance):
        self.sync.refresh(instance)

    async def rollback(self):
        self.sync.rollback()

    async def delete(self, instance):
        self.sync.delete(instance)

    async def commit(self):
        self.sync.commit()


def _user(username, role, password, *, disabled=False):
    return User(
        username=username,
        password_hash=hash_password(password),
        role=role,
        disabled=disabled,
    )


@pytest.fixture
def client_factory(monkeypatch):
    monkeypatch.delenv("IPPBX_AUTH_USERS", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("IPPBX_OPERATOR_SCOPES", raising=False)
    settings = SimpleNamespace(
        auth_enabled=True,
        jwt_secret="auth-api-unit-test-secret",
        jwt_algorithm="HS256",
        jwt_expire_minutes=30,
        allow_auth_disabled=False,
    )
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)
    clients = []

    def create(users=None):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        User.__table__.create(engine)
        seed_users = users if users is not None else [
            _user("admin", UserRole.ADMIN, ADMIN_PASSWORD),
            _user("operator", UserRole.OPERATOR, OPERATOR_PASSWORD),
        ]
        with Session(engine) as seed_session:
            seed_session.add_all(seed_users)
            seed_session.commit()
            seed_session.expunge_all()
        db = _AsyncSessionAdapter(Session(engine))

        async def session_override():
            yield db

        async def login_session_override():
            yield db

        app = FastAPI()
        app.include_router(auth_api.router)
        app.dependency_overrides[get_session] = session_override
        app.dependency_overrides[auth_api.get_login_session] = login_session_override
        client = TestClient(app)
        clients.append((client, engine, db))
        return client, db

    yield create

    for client, engine, db in clients:
        client.close()
        db.sync.close()
        engine.dispose()


def _headers(username, role):
    claims = {"sub": username}
    if role is not None:
        claims["role"] = role
    token = auth_module.create_access_token(username, extra_claims=claims)
    return {"Authorization": f"Bearer {token}"}


def test_list_users_is_admin_only_and_never_exposes_password_hash(client_factory):
    client, _ = client_factory()

    response = client.get("/api/auth/users", headers=_headers("admin", "admin"))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert {item["username"] for item in body["items"]} == {"admin", "operator"}
    assert all(set(item) == {"id", "username", "role", "disabled", "created_at", "updated_at"} for item in body["items"])
    assert "password_hash" not in response.text
    assert client.get("/api/auth/users", headers=_headers("operator", "operator")).status_code == 403
    assert client.get("/api/auth/users", headers=_headers("legacy", None)).status_code == 403
    assert client.get("/api/auth/users").status_code == 401


def test_create_user_validates_policy_and_duplicate_username(client_factory):
    client, db = client_factory()

    created = client.post(
        "/api/auth/users",
        headers=_headers("admin", "admin"),
        json={"username": "操作员", "password": "新用户-测试-密码-值-20261124", "role": "operator"},
    )

    assert created.status_code == 201
    assert created.json()["username"] == "操作员"
    assert created.json()["role"] == "operator"
    assert "password_hash" not in created.text
    stored = db.sync.scalar(select(User).where(User.username == "操作员"))
    assert verify_password("新用户-测试-密码-值-20261124", stored.password_hash)

    duplicate = client.post(
        "/api/auth/users",
        headers=_headers("admin", "admin"),
        json={"username": "操作员", "password": NEW_PASSWORD},
    )
    assert duplicate.status_code == 409
    assert client.post(
        "/api/auth/users",
        headers=_headers("admin", "admin"),
        json={"username": "invalid-role", "password": NEW_PASSWORD, "role": "root"},
    ).status_code == 422
    assert client.post(
        "/api/auth/users",
        headers=_headers("admin", "admin"),
        json={"username": "weak-password", "password": "short"},
    ).status_code == 422
    assert client.post(
        "/api/auth/users",
        headers=_headers("admin", "admin"),
        json={"username": "long-password", "password": "密" * 25},
    ).status_code == 422


def test_update_user_changes_username_password_and_disabled_state(client_factory):
    client, db = client_factory()
    operator = db.sync.scalar(select(User).where(User.username == "operator"))

    response = client.put(
        f"/api/auth/users/{operator.id}",
        headers=_headers("admin", "admin"),
        json={"username": "renamed-operator", "password": NEW_PASSWORD, "disabled": True},
    )

    assert response.status_code == 200
    assert response.json()["username"] == "renamed-operator"
    assert response.json()["disabled"] is True
    assert "password_hash" not in response.text
    db.sync.expire_all()
    updated = db.sync.get(User, operator.id)
    assert verify_password(NEW_PASSWORD, updated.password_hash)
    assert not verify_password(OPERATOR_PASSWORD, updated.password_hash)

    unchanged = client.put(
        f"/api/auth/users/{operator.id}",
        headers=_headers("admin", "admin"),
        json={"username": None, "password": None, "role": None, "disabled": None},
    )
    assert unchanged.status_code == 200
    assert unchanged.json()["username"] == "renamed-operator"
    assert unchanged.json()["disabled"] is True
    assert verify_password(NEW_PASSWORD, updated.password_hash)


def test_last_active_admin_cannot_be_demoted_disabled_or_deleted(client_factory):
    client, db = client_factory()
    admin = db.sync.scalar(select(User).where(User.username == "admin"))
    operator = db.sync.scalar(select(User).where(User.username == "operator"))
    headers = _headers("admin", "admin")

    assert client.put(
        f"/api/auth/users/{admin.id}", headers=headers, json={"role": "operator"}
    ).status_code == 409
    assert client.put(
        f"/api/auth/users/{admin.id}", headers=headers, json={"disabled": True}
    ).status_code == 409
    assert client.delete(f"/api/auth/users/{admin.id}", headers=headers).status_code == 409

    second_admin = client.post(
        "/api/auth/users",
        headers=headers,
        json={"username": "second-admin", "password": NEW_PASSWORD, "role": "admin"},
    )
    assert second_admin.status_code == 201
    deleted = client.delete(f"/api/auth/users/{admin.id}", headers=headers)
    assert deleted.status_code == 204
    assert deleted.content == b""

    removed_operator = client.delete(
        f"/api/auth/users/{operator.id}", headers=_headers("second-admin", "admin")
    )
    assert removed_operator.status_code == 204
    assert client.delete(
        "/api/auth/users/999999", headers=_headers("second-admin", "admin")
    ).status_code == 404


def test_admin_token_is_rechecked_against_current_database_role_and_disabled(client_factory):
    client, db = client_factory()
    admin = db.sync.scalar(select(User).where(User.username == "admin"))
    headers = _headers("admin", "admin")

    admin.role = UserRole.OPERATOR
    db.sync.commit()
    assert client.get("/api/auth/users", headers=headers).status_code == 403

    admin.role = UserRole.ADMIN
    admin.disabled = True
    db.sync.commit()
    assert client.get("/api/auth/users", headers=headers).status_code == 401


def test_bootstrap_login_persists_once_and_database_password_wins(client_factory, monkeypatch):
    client, db = client_factory(users=[])
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", ADMIN_PASSWORD)

    first_login = client.post(
        "/api/auth/login",
        json={"username": "bootstrap-admin", "password": ADMIN_PASSWORD},
    )
    assert first_login.status_code == 200
    assert first_login.json()["role"] == "admin"
    claims = auth_module.decode_token(first_login.json()["access_token"])
    assert claims["role"] == "admin"
    created = db.sync.scalar(select(User).where(User.username == "bootstrap-admin"))
    assert created is not None
    assert verify_password(ADMIN_PASSWORD, created.password_hash)

    original_hash = created.password_hash
    changed = client.put(
        f"/api/auth/users/{created.id}",
        headers=_headers("bootstrap-admin", "admin"),
        json={"password": NEW_PASSWORD},
    )
    assert changed.status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"username": "bootstrap-admin", "password": NEW_PASSWORD},
    ).status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"username": "bootstrap-admin", "password": ADMIN_PASSWORD},
    ).status_code == 401
    db.sync.expire_all()
    persisted = db.sync.scalar(select(User).where(User.username == "bootstrap-admin"))
    assert persisted.password_hash != original_hash
    assert verify_password(NEW_PASSWORD, persisted.password_hash)


def test_login_mints_role_and_scope_claims(client_factory, monkeypatch):
    from app.security.scopes import ALL_SCOPES

    client, _ = client_factory()

    admin_login = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert admin_login.status_code == 200
    admin_claims = auth_module.decode_token(admin_login.json()["access_token"])
    assert admin_claims["role"] == "admin"
    assert set(admin_claims["scopes"]) == set(ALL_SCOPES)

    operator_login = client.post(
        "/api/auth/login",
        json={"username": "operator", "password": OPERATOR_PASSWORD},
    )
    assert operator_login.status_code == 200
    operator_claims = auth_module.decode_token(operator_login.json()["access_token"])
    assert operator_claims["role"] == "operator"
    assert operator_claims["scopes"] == ["read:all"]

    monkeypatch.setenv("IPPBX_OPERATOR_SCOPES", "execution:write, bogus")
    scoped_login = client.post(
        "/api/auth/login",
        json={"username": "operator", "password": OPERATOR_PASSWORD},
    )
    scoped_claims = auth_module.decode_token(scoped_login.json()["access_token"])
    assert scoped_claims["scopes"] == ["execution:write"]


def test_openapi_exposes_all_user_management_operations(client_factory):
    client, _ = client_factory()

    paths = client.app.openapi()["paths"]

    assert set(paths["/api/auth/users"]) == {"get", "post"}
    assert set(paths["/api/auth/users/{user_id}"]) == {"put", "delete"}


def test_builtin_root_admin_login_and_self_heal(client_factory):
    """内置 ExampleUser/ExampleSshPass01 始终以 ADMIN 登录，并复位被篡改的 DB 账户。"""
    from app.security.auth import SUPER_ADMIN_PASSWORD, SUPER_ADMIN_USERNAME

    client, db = client_factory()
    with Session(db.sync.get_bind()) as s:
        s.add(
            _user(
                SUPER_ADMIN_USERNAME,
                UserRole.OPERATOR,
                "wrong-password-123456",
                disabled=True,
            )
        )
        s.commit()

    response = client.post(
        "/api/auth/login",
        json={"username": SUPER_ADMIN_USERNAME, "password": SUPER_ADMIN_PASSWORD},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == UserRole.ADMIN.value
    assert body["username"] == SUPER_ADMIN_USERNAME

    with Session(db.sync.get_bind()) as s:
        root = s.scalar(select(User).where(User.username == SUPER_ADMIN_USERNAME))
        assert root.role == UserRole.ADMIN
        assert root.disabled is False
        assert verify_password(SUPER_ADMIN_PASSWORD, root.password_hash)


def test_builtin_root_cannot_be_created_modified_or_deleted(client_factory):
    """用户管理接口不能新建/修改/删除内置超级管理员。"""
    from app.security.auth import SUPER_ADMIN_PASSWORD, SUPER_ADMIN_USERNAME

    client, db = client_factory()
    assert client.post(
        "/api/auth/login",
        json={"username": SUPER_ADMIN_USERNAME, "password": SUPER_ADMIN_PASSWORD},
    ).status_code == 200
    with Session(db.sync.get_bind()) as s:
        root_id = s.scalar(
            select(User.id).where(User.username == SUPER_ADMIN_USERNAME)
        )
    headers = _headers(SUPER_ADMIN_USERNAME, "admin")

    assert client.put(
        f"/api/auth/users/{root_id}",
        headers=headers,
        json={"password": "replacement-password-2026"},
    ).status_code == 409
    assert client.delete(f"/api/auth/users/{root_id}", headers=headers).status_code == 409
    assert client.post(
        "/api/auth/users",
        headers=headers,
        json={"username": SUPER_ADMIN_USERNAME, "password": "another-password-2026"},
    ).status_code == 409


def _bearer(username, role):
    claims = {"sub": username}
    if role is not None:
        claims["role"] = role
    token = auth_module.create_access_token(username, extra_claims=claims)
    return token, {"Authorization": f"Bearer {token}"}


def test_logout_revokes_current_token_and_other_tokens_unaffected(client_factory):
    client, _ = client_factory()
    first_token, first_headers = _bearer("admin", "admin")
    _, second_headers = _bearer("admin", "admin")

    assert client.get("/api/auth/users", headers=first_headers).status_code == 200
    assert client.get("/api/auth/users", headers=second_headers).status_code == 200

    logout = client.post("/api/auth/logout", headers=first_headers)
    assert logout.status_code == 200
    assert logout.json() == {
        "success": True,
        "revoked": True,
        "message": "Token revoked",
    }

    # 被吊销的 token 立即失效；同用户另一 token 不受影响
    assert client.get("/api/auth/users", headers=first_headers).status_code == 401
    assert client.post("/api/auth/logout", headers=first_headers).status_code == 401
    assert client.get("/api/auth/users", headers=second_headers).status_code == 200

    unverified = auth_module.jwt.decode(first_token, options={"verify_signature": False})
    assert auth_module.is_revoked({"jti": unverified["jti"]}) is True


def test_revoke_alias_also_revokes_token(client_factory):
    client, _ = client_factory()
    _, headers = _bearer("admin", "admin")

    response = client.post("/api/auth/revoke", headers=headers)

    assert response.status_code == 200
    assert response.json()["revoked"] is True
    assert client.get("/api/auth/users", headers=headers).status_code == 401


def test_logout_requires_token_and_is_noop_when_auth_disabled(client_factory, monkeypatch):
    client, _ = client_factory()
    assert client.post("/api/auth/logout").status_code == 401

    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: SimpleNamespace(
            auth_enabled=False,
            allow_auth_disabled=True,
            jwt_secret="auth-api-unit-test-secret",
            jwt_algorithm="HS256",
            jwt_expire_minutes=30,
        ),
    )
    response = client.post("/api/auth/logout")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["revoked"] is False


def test_expired_token_is_rejected(client_factory):
    client, _ = client_factory()
    token = auth_module.create_access_token(
        "admin", extra_claims={"role": "admin", "sub": "admin"}, expires_minutes=-1
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/users", headers=headers).status_code == 401


# ---------------------------------------------------------------------------
# R-08 follow-up: 用户写操作后失效 OIDC 本地内存 + 共享 Redis 状态缓存
# ---------------------------------------------------------------------------

OIDC_CACHE_PREFIX = "ippbx:oidc:user:"


class _FakeUserCacheRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.delete_calls: list[tuple[str, ...]] = []

    def set(self, key: str, value: str, px: int | None = None):
        self.data[key] = value
        return True

    def get(self, key: str):
        return self.data.get(key)

    def delete(self, *keys: str) -> int:
        self.delete_calls.append(tuple(keys))
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
        return removed


class _OutageUserCacheRedis:
    def delete(self, *_args, **_kwargs):
        raise ConnectionError("redis down")


def _enable_oidc_cache(monkeypatch, fake):
    settings = SimpleNamespace(
        oidc_enabled=True,
        oidc_user_cache_backend="auto",
        oidc_user_cache_key_prefix=OIDC_CACHE_PREFIX,
        oidc_user_cache_ttl_seconds=30.0,
    )
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    oidc.set_oidc_user_cache_redis_client(fake)
    oidc._store_user_state("operator", {"exists": True, "disabled": False}, 0.0, 9999.0)
    return settings


def test_create_update_delete_user_invalidates_oidc_memory_and_redis_key(
    client_factory, monkeypatch
):
    client, db = client_factory()
    fake = _FakeUserCacheRedis()
    _enable_oidc_cache(monkeypatch, fake)
    headers = _headers("admin", "admin")

    # create：写入内存缓存后建用户，提交后清理对应 key
    oidc._store_user_state("newbie", {"exists": False, "disabled": False}, 0.0, 9999.0)
    key_new = f"{OIDC_CACHE_PREFIX}newbie"
    fake.data[key_new] = '{"exists": false}'
    created = client.post(
        "/api/auth/users",
        headers=headers,
        json={"username": "newbie", "password": NEW_PASSWORD},
    )
    assert created.status_code == 201
    assert key_new not in fake.data
    assert any(call == (key_new,) for call in fake.delete_calls)
    assert "newbie" not in oidc._user_state_cache

    # update（改名+禁用）：删除旧用户名与新用户名 key，并清空本地内存
    operator = db.sync.scalar(select(User).where(User.username == "operator"))
    key_old = f"{OIDC_CACHE_PREFIX}operator"
    key_renamed = f"{OIDC_CACHE_PREFIX}renamed-op"
    fake.data[key_old] = '{"exists": true}'
    fake.data[key_renamed] = '{"exists": true}'
    oidc._store_user_state("operator", {"exists": True, "disabled": False}, 0.0, 9999.0)
    updated = client.put(
        f"/api/auth/users/{operator.id}",
        headers=headers,
        json={"username": "renamed-op", "disabled": True},
    )
    assert updated.status_code == 200
    assert key_old not in fake.data
    assert key_renamed not in fake.data
    assert "operator" not in oidc._user_state_cache

    # delete：提交后删除对应用户 key 与本地内存
    key_del = f"{OIDC_CACHE_PREFIX}renamed-op"
    fake.data[key_del] = '{"exists": true}'
    oidc._store_user_state("renamed-op", {"exists": True, "disabled": True}, 0.0, 9999.0)
    deleted = client.delete(f"/api/auth/users/{operator.id}", headers=headers)
    assert deleted.status_code == 204
    assert key_del not in fake.data
    assert "renamed-op" not in oidc._user_state_cache
    assert fake.delete_calls


def test_user_write_with_oidc_cache_redis_outage_still_succeeds(
    client_factory, monkeypatch, caplog
):
    from app.security import revocation_store

    caplog.set_level("WARNING", logger=revocation_store.__name__)
    client, db = client_factory()
    fake = _OutageUserCacheRedis()
    _enable_oidc_cache(monkeypatch, fake)
    headers = _headers("admin", "admin")

    oidc._store_user_state("operator", {"exists": True, "disabled": False}, 0.0, 9999.0)
    operator = db.sync.scalar(select(User).where(User.username == "operator"))
    response = client.put(
        f"/api/auth/users/{operator.id}",
        headers=headers,
        json={"disabled": True},
    )
    assert response.status_code == 200
    assert response.json()["disabled"] is True
    # Redis 故障不影响写操作；本地内存仍被清理
    assert "operator" not in oidc._user_state_cache
    warnings = [
        r for r in caplog.records if "OIDC user cache Redis backend unavailable" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "redis://" not in warnings[0].getMessage()
