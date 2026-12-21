"""鉴权 fail-closed 回归测试。

覆盖：
- validate_auth_config 在缺少 PyJWT/jwt_secret 或未显式允许关闭鉴权时启动失败
- is_auth_enabled 仅反映开关，不因配置缺失而静默放行
- 登录接口在任何情况下都先校验凭据，不会凭用户名直接签发 token
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import auth_api
from app.security import auth as auth_module


def _settings(**overrides) -> SimpleNamespace:
    base = {
        "auth_enabled": True,
        "jwt_secret": "test-secret",
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 480,
        "allow_auth_disabled": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def no_auth_users(monkeypatch):
    monkeypatch.delenv("IPPBX_AUTH_USERS", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("IPPBX_AUTH_PASSWORD", raising=False)


def test_validate_auth_config_accepts_valid_settings(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "a-strong-test-password-123")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    auth_module.validate_auth_config()


def test_validate_auth_config_rejects_missing_login_credentials(monkeypatch, no_auth_users):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    with pytest.raises(RuntimeError, match="login credentials"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_weak_login_password(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "1234")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    with pytest.raises(RuntimeError, match="at least 16"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_weak_multi_user_password(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERS", "alice:short")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    with pytest.raises(RuntimeError, match="at least 16"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_overlong_utf8_password(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "密" * 25)
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    with pytest.raises(RuntimeError, match="72 UTF-8 bytes"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_missing_jwt_secret(monkeypatch):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings(jwt_secret=""))
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    with pytest.raises(RuntimeError, match="jwt_secret"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_missing_pyjwt(monkeypatch):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", False)

    with pytest.raises(RuntimeError, match="PyJWT"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_disabled_without_opt_in(monkeypatch):
    settings = _settings(auth_enabled=False)
    # 老配置对象没有 allow_auth_disabled 字段，getattr 默认 False，必须拒绝
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)

    with pytest.raises(RuntimeError, match="allow_auth_disabled"):
        auth_module.validate_auth_config()


def test_validate_auth_config_rejects_disabled_with_explicit_false(monkeypatch):
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(auth_enabled=False, allow_auth_disabled=False),
    )

    with pytest.raises(RuntimeError, match="allow_auth_disabled"):
        auth_module.validate_auth_config()


def test_validate_auth_config_allows_disabled_with_opt_in(monkeypatch):
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(auth_enabled=False, allow_auth_disabled=True),
    )
    # 关闭鉴权时不要求 PyJWT / secret
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", False)

    auth_module.validate_auth_config()


def test_is_auth_enabled_follows_switch_not_missing_config(monkeypatch):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings(jwt_secret=""))
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", False)

    assert auth_module.is_auth_enabled() is True


def test_is_auth_enabled_false_only_when_switch_off(monkeypatch):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings(auth_enabled=False))

    assert auth_module.is_auth_enabled() is False


async def test_login_disabled_auth_still_rejects_invalid_credentials(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERS", "alice:correct-password")
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(auth_enabled=False, allow_auth_disabled=True, jwt_secret=""),
    )

    request = auth_api.LoginRequest(username="alice", password="wrong-password")
    with pytest.raises(HTTPException) as exc:
        await auth_api.login(request)

    assert exc.value.status_code == 401


async def test_login_disabled_auth_does_not_mint_token_without_secret(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERS", "alice:correct-password")
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(auth_enabled=False, allow_auth_disabled=True, jwt_secret=""),
    )
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    request = auth_api.LoginRequest(username="alice", password="correct-password")
    with pytest.raises(HTTPException) as exc:
        await auth_api.login(request)

    assert exc.value.status_code == 503


async def test_login_unknown_user_never_gets_token(monkeypatch, no_auth_users):
    monkeypatch.setenv("IPPBX_AUTH_USERS", "alice:correct-password")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings(jwt_secret=""))

    request = auth_api.LoginRequest(username="mallory", password="anything")
    with pytest.raises(HTTPException) as exc:
        await auth_api.login(request)

    assert exc.value.status_code == 401


def test_verify_credentials_compares_utf8_bytes_for_known_and_unknown_users(monkeypatch, no_auth_users):
    password = "正确-密码-测试-值-2026"
    monkeypatch.setenv("IPPBX_AUTH_USERS", f"用户:{password}")
    original_compare_digest = auth_api.secrets.compare_digest
    comparisons = []

    def recording_compare_digest(left, right):
        comparisons.append((left, right))
        return original_compare_digest(left, right)

    monkeypatch.setattr(auth_api.secrets, "compare_digest", recording_compare_digest)

    assert auth_api._verify_credentials("用户", password) is True
    assert auth_api._verify_credentials("用户", "错误-密码-测试-值-2026") is False
    assert auth_api._verify_credentials("不存在-用户", "错误-密码-测试-值-2026") is False
    assert len(comparisons) == 3
    assert all(isinstance(left, bytes) and isinstance(right, bytes) for left, right in comparisons)


def test_jwt_roundtrip_and_rejects_tampered_or_alg_none(monkeypatch):
    """PyJWT 迁移回归：正常 token 可解，篡改/alg=none 必须拒绝。"""
    import jwt as pyjwt

    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())

    token = auth_module.create_access_token("alice")
    assert auth_module.decode_token(token)["sub"] == "alice"

    with pytest.raises(auth_module.InvalidTokenError):
        auth_module.decode_token(token + "x")

    none_token = pyjwt.encode({"sub": "alice"}, key=None, algorithm="none")
    with pytest.raises(auth_module.InvalidTokenError):
        auth_module.decode_token(none_token)


async def test_login_accepts_unicode_password_and_rejects_unicode_wrong_password(monkeypatch, no_auth_users):
    password = "正确-密码-测试-值-2026"
    monkeypatch.setenv("IPPBX_AUTH_USERS", f"用户:{password}")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())

    response = await auth_api.login(auth_api.LoginRequest(username="用户", password=password))
    claims = auth_module.decode_token(response.access_token)
    assert claims["sub"] == "用户"
    assert claims["role"] == "operator"

    with pytest.raises(HTTPException) as exc:
        await auth_api.login(auth_api.LoginRequest(username="用户", password="错误-密码-测试-值-2026"))
    assert exc.value.status_code == 401


def test_validate_auth_config_allows_builtin_root_credentials(monkeypatch, no_auth_users):
    """内置固定超级管理员 ExampleUser/ExampleSshPass01 按运维要求豁免最短长度策略。"""
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "root")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "root")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: _settings())
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)

    auth_module.validate_auth_config()
