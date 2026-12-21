"""R-08 细粒度 scope 展开与判定单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.user import UserRole
from app.security import auth as auth_module
from app.security import scopes as scopes_module
from app.security.scopes import (
    ALL_SCOPES,
    CANONICAL_SCOPES,
    SCOPE_ADMIN_ALL,
    SCOPE_CASE_WRITE,
    SCOPE_DEVICE_WRITE,
    SCOPE_EXECUTION_WRITE,
    SCOPE_PLAN_WRITE,
    SCOPE_READ_ALL,
    expand_scopes,
    has_scope,
    normalize_scopes,
    role_scopes,
)

pytestmark = pytest.mark.unit


def _no_operator_scope_config(monkeypatch):
    monkeypatch.delenv("IPPBX_OPERATOR_SCOPES", raising=False)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(operator_scopes=""),
    )


def test_canonical_scopes_are_complete_and_unique():
    assert len(CANONICAL_SCOPES) == len(set(CANONICAL_SCOPES))
    assert {
        SCOPE_READ_ALL,
        SCOPE_CASE_WRITE,
        SCOPE_PLAN_WRITE,
        "flow:write",
        SCOPE_EXECUTION_WRITE,
        SCOPE_DEVICE_WRITE,
        "settings:write",
        "pbx_log:write",
        "notification:write",
        "evidence:write",
        SCOPE_ADMIN_ALL,
    } == set(CANONICAL_SCOPES)
    assert ALL_SCOPES == frozenset(CANONICAL_SCOPES)


def test_admin_always_expands_to_all_scopes(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    assert expand_scopes("admin") == ALL_SCOPES
    assert SCOPE_ADMIN_ALL in expand_scopes(UserRole.ADMIN)
    assert expand_scopes("admin", ["bogus"]) == ALL_SCOPES


def test_operator_defaults_to_read_all(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    assert role_scopes("operator") == frozenset({SCOPE_READ_ALL})
    assert expand_scopes("operator") == frozenset({SCOPE_READ_ALL})


def test_operator_scopes_configurable_via_env(monkeypatch):
    monkeypatch.setenv("IPPBX_OPERATOR_SCOPES", "execution:write, device:write,unknown:scope")
    assert role_scopes("operator") == frozenset({SCOPE_EXECUTION_WRITE, SCOPE_DEVICE_WRITE})


def test_operator_configured_via_settings_when_env_absent(monkeypatch):
    monkeypatch.delenv("IPPBX_OPERATOR_SCOPES", raising=False)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(operator_scopes="case:write"),
    )
    assert expand_scopes("operator") == frozenset({SCOPE_CASE_WRITE})


def test_explicit_scopes_union_with_operator_defaults(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    expanded = expand_scopes("operator", ["case:write", "invalid", "case:write"])
    assert expanded == frozenset({SCOPE_READ_ALL, SCOPE_CASE_WRITE})
    assert "invalid" not in expanded


def test_wildcard_and_unknown_scopes(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    assert expand_scopes("operator", ["*"]) == ALL_SCOPES
    assert expand_scopes("operator", ["admin:all"]) == ALL_SCOPES
    assert expand_scopes("operator", ["bogus"]) == frozenset({SCOPE_READ_ALL})
    assert normalize_scopes("case:write, plan:write\nbogus") == frozenset(
        {SCOPE_CASE_WRITE, SCOPE_PLAN_WRITE}
    )


def test_unknown_role_has_no_default_scopes(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    assert role_scopes(None) == frozenset()
    assert role_scopes("guest") == frozenset()
    assert has_scope({"sub": "guest", "role": "guest"}, SCOPE_READ_ALL) is False


@pytest.mark.parametrize("required", list(CANONICAL_SCOPES))
def test_has_scope_admin_and_wildcard(required):
    assert has_scope({"sub": "root", "role": "admin"}, required) is True
    assert has_scope({"sub": "x", "role": "guest", "scopes": ["admin:all"]}, required) is True
    assert has_scope({"sub": "x", "role": "guest", "scopes": ["*"]}, required) is True


def test_has_scope_operator_default_and_explicit_grant(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    operator = {"sub": "op", "role": "operator"}
    assert has_scope(operator, SCOPE_READ_ALL) is True
    assert has_scope(operator, SCOPE_CASE_WRITE) is False
    assert has_scope(operator, SCOPE_PLAN_WRITE) is False
    assert has_scope(operator, SCOPE_DEVICE_WRITE) is False

    granted = {"sub": "op", "role": "operator", "scopes": ["case:write"]}
    assert has_scope(granted, SCOPE_CASE_WRITE) is True
    assert has_scope(granted, SCOPE_PLAN_WRITE) is False
    assert has_scope(granted, SCOPE_READ_ALL) is True

    str_scopes = {"sub": "op", "role": "operator", "scopes": "plan:write device:write"}
    assert has_scope(str_scopes, SCOPE_PLAN_WRITE) is True
    assert has_scope(str_scopes, SCOPE_DEVICE_WRITE) is True
    assert has_scope(str_scopes, SCOPE_CASE_WRITE) is False


def test_has_scope_accepts_prefix_wildcard_required(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    granted = {"sub": "op", "role": "operator", "scopes": ["case:write"]}
    assert has_scope(granted, "case:*") is True
    assert has_scope(granted, "plan:*") is False


def test_has_scope_ignores_invalid_user_input(monkeypatch):
    _no_operator_scope_config(monkeypatch)
    assert has_scope(None, SCOPE_READ_ALL) is False
    assert has_scope({"role": "operator"}, "") is False
    assert has_scope("not-a-dict", SCOPE_READ_ALL) is False


def test_scope_claims_survive_jwt_roundtrip(monkeypatch):
    settings = SimpleNamespace(
        auth_enabled=True,
        jwt_secret="scope-roundtrip-secret",
        jwt_algorithm="HS256",
        jwt_expire_minutes=30,
    )
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    token = auth_module.create_access_token(
        "op",
        extra_claims={"role": "operator", "scopes": ["execution:write"]},
    )
    claims = auth_module.decode_token(token)
    assert has_scope(claims, SCOPE_EXECUTION_WRITE) is True
    assert has_scope(claims, SCOPE_CASE_WRITE) is False
    assert scopes_module.extract_explicit_scopes(claims) == frozenset({SCOPE_EXECUTION_WRITE})
