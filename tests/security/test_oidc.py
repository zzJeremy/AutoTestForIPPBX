"""R-08 OIDC 适配器、发现/JWKS 缓存刷新、introspection 与 decode_token 路由测试。

全程注入 HTTP transport，不发起真实网络请求。
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from app.security import auth as auth_module
from app.security import oidc
from app.security.auth import AuthError, InvalidTokenError

pytestmark = pytest.mark.unit

ISSUER = "https://idp.example.test"
JWKS_URL = "https://idp.example.test/.well-known/jwks.json"
DISCOVERY_URL = "https://idp.example.test/.well-known/openid-configuration"


class _Clock:
    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


@pytest.fixture(autouse=True)
def _isolated_oidc(monkeypatch):
    oidc._clear_client_cache()
    oidc.clear_oidc_user_cache()
    oidc.reset_oidc_user_cache_backend_state()
    oidc.reset_http_transport()
    auth_module.clear_revocations()
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    yield clock
    oidc._clear_client_cache()
    oidc.clear_oidc_user_cache()
    oidc.reset_oidc_user_cache_backend_state()
    oidc.reset_http_transport()
    auth_module.clear_revocations()


@pytest.fixture(scope="module")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


@pytest.fixture(scope="module")
def ec_keys():
    private_key = ec.generate_private_key(ec.SECP256R1())
    return private_key, private_key.public_key()


def _settings(**overrides):
    base = {
        "auth_enabled": True,
        "jwt_secret": "local-oidc-test-secret",
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 30,
        "allow_auth_disabled": False,
        "oidc_enabled": True,
        "oidc_issuer": ISSUER,
        "oidc_audience": "ippbx-api",
        "oidc_jwks_url": JWKS_URL,
        "oidc_algorithms": "RS256",
        "oidc_discovery_ttl_seconds": 3600,
        "oidc_jwks_ttl_seconds": 3600,
        "oidc_jwks_refresh_cooldown_seconds": 30,
        "oidc_http_timeout_seconds": 3.0,
        "oidc_introspection_enabled": False,
        "oidc_introspection_url": "https://idp.example.test/introspect",
        "oidc_introspection_client_id": "client-id",
        "oidc_introspection_client_secret": "client-secret",
        "oidc_introspection_cache_ttl_seconds": 60,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _rsa_jwk(public_key, kid: str = "k1") -> dict:
    jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return jwk


def _ec_jwk(public_key, kid: str = "e1") -> dict:
    jwk = ECAlgorithm.to_jwk(public_key, as_dict=True)
    jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return jwk


def _token(
    private_key,
    claims: dict,
    *,
    kid: str | None = "k1",
    algorithm: str = "RS256",
) -> str:
    payload = {
        "sub": "alice",
        "iss": ISSUER,
        "aud": "ippbx-api",
        "iat": int(datetime.now(timezone.utc).timestamp()),
        "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
    }
    payload.update(claims)
    headers = {"kid": kid} if kid else None
    return jwt.encode(payload, private_key, algorithm=algorithm, headers=headers)


def _discovery_doc(jwks_uri: str = JWKS_URL, issuer: str = ISSUER) -> dict:
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
        "jwks_uri": jwks_uri,
    }


def _install_get(monkeypatch, handler):
    calls: list[tuple[str, float]] = []

    def _fetch(url: str, timeout: float):
        calls.append((url, timeout))
        if callable(handler):
            return handler(url, len(calls))
        if isinstance(handler, Exception):
            raise handler
        return handler

    oidc.set_http_transport(get_fetcher=_fetch)
    return calls


def _install_post(monkeypatch, handler):
    calls: list[tuple[str, dict, float, dict]] = []

    def _post(url, form, timeout, headers):
        calls.append((url, dict(form), timeout, dict(headers)))
        if callable(handler):
            return handler(url, form, len(calls), headers)
        if isinstance(handler, Exception):
            raise handler
        return handler

    previous = oidc._http_get_transport
    oidc.set_http_transport(get_fetcher=previous, post_fetcher=_post)
    return calls


def test_oidc_disabled_by_default_rejects_verification(monkeypatch):
    settings = _settings(oidc_enabled=False)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token("not-a-token")


@pytest.mark.parametrize(
    "overrides",
    [{"oidc_issuer": ""}, {"oidc_audience": ""}],
)
def test_oidc_incomplete_config_rejected(monkeypatch, overrides):
    settings = _settings(**overrides)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token("not-a-token")


def test_oidc_verifies_token_and_maps_scope_and_roles(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    calls = _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    token = _token(
        private_key,
        {"scope": "case:write execution:write unknown", "roles": ["operator", "admin"]},
    )

    claims = oidc.verify_oidc_token(token)

    assert claims["sub"] == "alice"
    assert claims["role"] == "admin"
    assert claims["scopes"] == ["case:write", "execution:write", "unknown"]
    assert calls == [(JWKS_URL, 3.0)]


def test_oidc_maps_scp_scopes_lists_and_operator_role(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    token = _token(
        private_key,
        {
            "scp": ["plan:write", "plan:write", "device:write"],
            "scopes": ["case:write"],
            "roles": "operator",
        },
    )

    claims = oidc.verify_oidc_token(token)

    assert claims["role"] == "operator"
    assert claims["scopes"] == ["plan:write", "device:write", "case:write"]


def test_oidc_supports_ec_keys(monkeypatch, ec_keys):
    private_key, public_key = ec_keys
    settings = _settings(oidc_algorithms="ES256")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_ec_jwk(public_key)]})
    token = _token(
        private_key,
        {"scope": "case:write", "role": "operator", "sub": "ec-user"},
        kid="e1",
        algorithm="ES256",
    )

    claims = oidc.verify_oidc_token(token)

    assert claims["sub"] == "ec-user"
    assert claims["scopes"] == ["case:write"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "https://wrong-issuer.example.test"},
        {"aud": "wrong-audience"},
        {"exp": int((datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp())},
        {"nbf": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())},
        {"sub": ""},
        {"sub": None},
    ],
)
def test_oidc_rejects_bad_claims(monkeypatch, rsa_keys, overrides):
    private_key, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    token = _token(private_key, overrides)
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token(token)


def test_oidc_rejects_disallowed_algorithm_before_key_fetch(monkeypatch, rsa_keys):
    _, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    calls = _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    hs_token = jwt.encode(
        {
            "sub": "alice",
            "iss": ISSUER,
            "aud": "ippbx-api",
            "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
        },
        "symmetric-secret",
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token(hs_token)
    assert calls == []


def test_discovery_used_when_jwks_url_empty_and_cached(monkeypatch, rsa_keys, _isolated_oidc):
    private_key, public_key = rsa_keys
    clock = _isolated_oidc
    settings = _settings(oidc_jwks_url="", oidc_issuer=ISSUER)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)

    def handler(url, _count):
        if url == DISCOVERY_URL:
            return _discovery_doc(issuer=ISSUER)
        if url == JWKS_URL:
            return {"keys": [_rsa_jwk(public_key)]}
        raise AssertionError(f"unexpected url {url}")

    calls = _install_get(monkeypatch, handler)
    token = _token(private_key, {})

    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert [url for url, _ in calls] == [DISCOVERY_URL, JWKS_URL]
    assert all(timeout == 3.0 for _, timeout in calls)

    # TTL 内再次校验：发现文档与 JWKS 均命中缓存
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(calls) == 2

    # 超过发现文档 TTL 后重新获取
    clock.advance(3601)
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert [url for url, _ in calls] == [DISCOVERY_URL, JWKS_URL, DISCOVERY_URL, JWKS_URL]


def test_discover_oidc_direct_and_ttl_expiry(monkeypatch, _isolated_oidc):
    clock = _isolated_oidc
    settings = _settings(oidc_jwks_url="")
    calls = _install_get(monkeypatch, _discovery_doc())

    first = oidc.discover_oidc(ISSUER, settings)
    assert first["jwks_uri"] == JWKS_URL
    assert calls == [(DISCOVERY_URL, 3.0)]

    second = oidc.discover_oidc(ISSUER + "/", settings)
    assert second["jwks_uri"] == JWKS_URL
    assert len(calls) == 1

    clock.advance(3601)
    oidc.discover_oidc(ISSUER, settings)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "a", "dict"],
        {"issuer": ISSUER},
        {"issuer": "https://evil.example.test", "jwks_uri": JWKS_URL},
        {"issuer": ISSUER, "jwks_uri": "ftp://idp.example.test/jwks"},
        {"issuer": ISSUER, "jwks_uri": ""},
    ],
)
def test_discovery_payload_validation_rejects_malformed(monkeypatch, payload):
    settings = _settings(oidc_jwks_url="")
    _install_get(monkeypatch, payload)
    with pytest.raises(oidc.OIDCConfigurationError) as exc:
        oidc.discover_oidc(ISSUER, settings)
    assert isinstance(exc.value, AuthError)


@pytest.mark.parametrize("issuer", ["", "not-a-url", "ftp://idp.example.test"])
def test_discover_oidc_rejects_invalid_issuer(monkeypatch, issuer):
    settings = _settings(oidc_jwks_url="")
    with pytest.raises(oidc.OIDCConfigurationError):
        oidc.discover_oidc(issuer, settings)


@pytest.mark.parametrize("error", [TimeoutError("timeout"), OSError("dns"), RuntimeError("boom")])
def test_discovery_network_failure_is_auth_error_without_token_leak(
    monkeypatch, rsa_keys, error
):
    private_key, _ = rsa_keys
    settings = _settings(oidc_jwks_url="")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, error)
    token = _token(private_key, {})
    with pytest.raises(oidc.OIDCUnavailableError) as exc:
        oidc.verify_oidc_token(token)
    assert isinstance(exc.value, AuthError)
    assert token not in str(exc.value)


@pytest.mark.parametrize(
    "payload",
    [
        ["not-a-dict"],
        {},
        {"keys": []},
        {"keys": ["not-a-dict"]},
        {"keys": [{"kty": "RSA", "kid": "k1"}]},
        {"keys": [{"kty": "oct", "k": "c2VjcmV0", "kid": "k1"}]},
    ],
)
def test_malformed_jwks_raises_auth_error(monkeypatch, rsa_keys, payload):
    private_key, _ = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, payload)
    token = _token(private_key, {})
    with pytest.raises(oidc.OIDCConfigurationError) as exc:
        oidc.verify_oidc_token(token)
    assert isinstance(exc.value, AuthError)
    assert token not in str(exc.value)


def test_jwks_network_error_is_auth_error_and_never_leaks_token(monkeypatch, rsa_keys):
    private_key, _ = rsa_keys
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, RuntimeError("jwks unreachable"))
    token = _token(private_key, {})
    with pytest.raises(oidc.OIDCUnavailableError) as exc:
        oidc.verify_oidc_token(token)
    assert isinstance(exc.value, AuthError)
    assert token not in str(exc.value)


def test_jwks_ttl_cache_hit_and_expiry_refresh(monkeypatch, rsa_keys, _isolated_oidc):
    private_key, public_key = rsa_keys
    clock = _isolated_oidc
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    calls = _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    token = _token(private_key, {})

    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(calls) == 1
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(calls) == 1

    clock.advance(3601)
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(calls) == 2


def test_unknown_kid_triggers_one_rate_limited_forced_refresh(
    monkeypatch, rsa_keys, _isolated_oidc
):
    private_key, public_key = rsa_keys
    new_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    clock = _isolated_oidc
    settings = _settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    old_jwk = _rsa_jwk(public_key, "k1")
    rotated_jwk = _rsa_jwk(new_private_key.public_key(), "k2")

    def handler(_url, count):
        return {"keys": [old_jwk if count == 1 else rotated_jwk]}

    calls = _install_get(monkeypatch, handler)
    old_token = _token(private_key, {"sub": "old"}, kid="k1")
    rotated_token = _token(new_private_key, {"sub": "new"}, kid="k2")

    assert oidc.verify_oidc_token(old_token)["sub"] == "old"
    assert len(calls) == 1

    # 缓存命中旧 kid；新 kid 未命中触发一次强制刷新并重试成功
    assert oidc.verify_oidc_token(rotated_token)["sub"] == "new"
    assert len(calls) == 2

    # 冷却期内未知 kid 不再触发网络请求
    unknown_token = _token(private_key, {"sub": "unknown"}, kid="k-missing")
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token(unknown_token)
    assert len(calls) == 2

    # 冷却期过后允许再次刷新（仍找不到该 kid 则拒绝）
    clock.advance(31)
    with pytest.raises(InvalidTokenError):
        oidc.verify_oidc_token(unknown_token)
    assert len(calls) == 3


def test_decode_token_keeps_local_hs256_path_when_oidc_disabled(monkeypatch):
    settings = _settings(oidc_enabled=False)

    def _must_not_call(*_args, **_kwargs):
        raise AssertionError("OIDC adapter must not be used when disabled")

    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    monkeypatch.setattr(oidc, "_fetch_json", _must_not_call)

    token = auth_module.create_access_token(
        "local-user", extra_claims={"role": "admin", "scopes": ["admin:all"]}
    )
    claims = auth_module.decode_token(token)
    assert claims["sub"] == "local-user"
    assert claims["role"] == "admin"
    assert claims["jti"]


def test_decode_token_routes_rs256_to_oidc_and_keeps_local_token(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})

    oidc_token = _token(
        private_key,
        {"scope": "execution:write", "roles": ["operator"], "sub": "sso-user"},
    )
    claims = auth_module.decode_token(oidc_token)
    assert claims["sub"] == "sso-user"
    assert claims["role"] == "operator"
    assert claims["scopes"] == ["execution:write"]

    local_token = auth_module.create_access_token(
        "local-user", extra_claims={"role": "operator", "scopes": ["read:all"]}
    )
    local_claims = auth_module.decode_token(local_token)
    assert local_claims["sub"] == "local-user"

    bad_issuer = _token(private_key, {"iss": "https://evil.example.test"})
    with pytest.raises(InvalidTokenError):
        auth_module.decode_token(bad_issuer)


def test_decode_token_rejects_revoked_oidc_token(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings()
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    token = _token(private_key, {"jti": "sso-token-1", "sub": "sso-user"})

    claims = auth_module.decode_token(token)
    assert claims["jti"] == "sso-token-1"
    auth_module.revoke_token(jti="sso-token-1", ttl=300)
    with pytest.raises(InvalidTokenError):
        auth_module.decode_token(token)

    other = _token(private_key, {"jti": "sso-token-2", "sub": "sso-user"})
    assert auth_module.decode_token(other)["sub"] == "sso-user"


def test_introspection_disabled_by_default_never_calls_endpoint(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings(oidc_introspection_enabled=False)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})

    def _must_not_post(*_args, **_kwargs):
        raise AssertionError("introspection must not be called when disabled")

    _install_post(monkeypatch, _must_not_post)
    claims = oidc.verify_oidc_token(_token(private_key, {}))
    assert claims["sub"] == "alice"


def test_introspection_enabled_active_and_cached(monkeypatch, rsa_keys, _isolated_oidc):
    private_key, public_key = rsa_keys
    clock = _isolated_oidc
    settings = _settings(oidc_introspection_enabled=True)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    post_calls = _install_post(monkeypatch, {"active": True})
    token = _token(private_key, {})

    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(post_calls) == 1
    url, form, timeout, headers = post_calls[0]
    assert url == "https://idp.example.test/introspect"
    assert form == {"token": token, "token_type_hint": "access_token"}
    assert timeout == 3.0
    expected_auth = base64.b64encode(b"client-id:client-secret").decode("ascii")
    assert headers["Authorization"] == f"Basic {expected_auth}"

    # 同一 token 在 TTL 内命中 introspection 缓存
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(post_calls) == 1

    clock.advance(61)
    assert oidc.verify_oidc_token(token)["sub"] == "alice"
    assert len(post_calls) == 2


@pytest.mark.parametrize("response_payload", [{"active": False}, {"active": "yes"}, {}, ["bad"]])
def test_introspection_inactive_or_malformed_rejected(
    monkeypatch, rsa_keys, response_payload
):
    private_key, public_key = rsa_keys
    settings = _settings(oidc_introspection_enabled=True)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    _install_post(monkeypatch, response_payload)
    token = _token(private_key, {})
    if isinstance(response_payload, dict) and response_payload.get("active") is False:
        with pytest.raises(InvalidTokenError):
            oidc.verify_oidc_token(token)
    else:
        with pytest.raises(oidc.OIDCConfigurationError):
            oidc.verify_oidc_token(token)


def test_introspection_network_failure_is_fail_closed(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _settings(oidc_introspection_enabled=True)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})
    _install_post(monkeypatch, TimeoutError("introspect timeout"))
    token = _token(private_key, {})
    with pytest.raises(oidc.OIDCUnavailableError) as exc:
        oidc.verify_oidc_token(token)
    assert isinstance(exc.value, AuthError)
    assert token not in str(exc.value)


def test_introspection_rejects_invalid_url(monkeypatch, rsa_keys):
    settings = _settings(
        oidc_introspection_enabled=True, oidc_introspection_url="not-a-url"
    )
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    with pytest.raises(oidc.OIDCConfigurationError):
        oidc.introspect_token("some-token", settings)


def test_validate_auth_config_allows_discovered_jwks(monkeypatch):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "a-strong-test-password-123")
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(oidc_jwks_url=""),
    )
    auth_module.validate_auth_config()


@pytest.mark.parametrize("field", ["oidc_issuer", "oidc_audience"])
def test_validate_auth_config_checks_oidc_when_enabled(monkeypatch, field):
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "admin")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "a-strong-test-password-123")
    monkeypatch.setattr(auth_module, "_JWT_AVAILABLE", True)
    monkeypatch.setattr(
        auth_module,
        "_get_settings",
        lambda: _settings(**{field: ""}),
    )
    with pytest.raises(RuntimeError, match=field):
        auth_module.validate_auth_config()


# ---------------------------------------------------------------------------
# R-08: OIDC 主体 ↔ 本地 users 表禁用状态联动
# ---------------------------------------------------------------------------

OIDC_MARKER = {auth_module.AUTH_METHOD_CLAIM: auth_module.AUTH_METHOD_OIDC}
LOCAL_MARKER = {auth_module.AUTH_METHOD_CLAIM: auth_module.AUTH_METHOD_LOCAL}


def _user_settings(**overrides):
    base = _settings(
        oidc_user_cache_ttl_seconds=30.0,
        oidc_require_local_user=False,
    )
    values = vars(base).copy()
    values.update(overrides)
    return SimpleNamespace(**values)


def _oidc_claims(sub: str = "alice", **extra):
    claims = {"sub": sub, **OIDC_MARKER}
    claims.update(extra)
    return claims


def test_verify_oidc_token_marks_oidc_auth_method(monkeypatch, rsa_keys):
    private_key, public_key = rsa_keys
    settings = _user_settings()
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    _install_get(monkeypatch, {"keys": [_rsa_jwk(public_key)]})

    claims = oidc.verify_oidc_token(_token(private_key, {}))

    assert claims[auth_module.AUTH_METHOD_CLAIM] == auth_module.AUTH_METHOD_OIDC


async def test_oidc_disabled_user_rejected_and_active_allowed():
    settings = _user_settings()
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": subject == "disabled-user"}

    assert (
        await oidc.check_oidc_user_active(
            _oidc_claims("disabled-user"), settings=settings, lookup_user=lookup
        )
        is False
    )
    assert (
        await oidc.check_oidc_user_active(
            _oidc_claims("active-user"), settings=settings, lookup_user=lookup
        )
        is True
    )
    assert calls == ["disabled-user", "active-user"]


async def test_oidc_missing_local_user_allowed_by_default_denied_when_required():
    settings = _user_settings()
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return None

    assert (
        await oidc.check_oidc_user_active(
            _oidc_claims("external-user"), settings=settings, lookup_user=lookup
        )
        is True
    )

    strict = _user_settings(oidc_require_local_user=True)
    oidc.clear_oidc_user_cache()
    assert (
        await oidc.check_oidc_user_active(
            _oidc_claims("external-user"), settings=strict, lookup_user=lookup
        )
        is False
    )


async def test_oidc_local_user_lookup_cache_ttl(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _user_settings(oidc_user_cache_ttl_seconds=30)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert len(calls) == 1

    clock.advance(31)
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert len(calls) == 2

    # TTL=0 不缓存
    oidc.clear_oidc_user_cache()
    uncached = _user_settings(oidc_user_cache_ttl_seconds=0)
    assert await oidc.check_oidc_user_active(claims, settings=uncached, lookup_user=lookup) is True
    assert await oidc.check_oidc_user_active(claims, settings=uncached, lookup_user=lookup) is True
    assert len(calls) == 4


async def test_oidc_cache_reflects_newly_disabled_user_after_clear():
    settings = _user_settings()
    disabled = {"value": False}

    async def lookup(subject):
        return {"exists": True, "disabled": disabled["value"]}

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    disabled["value"] = True
    # 缓存期内仍为旧值；显式失效（用户管理写操作会调用）后立即拒绝
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False


async def test_oidc_local_hs256_token_skips_db_lookup():
    settings = _user_settings()
    calls = []

    async def lookup(subject):
        calls.append(subject)
        raise AssertionError("local token must not trigger OIDC local user lookup")

    assert (
        await oidc.check_oidc_user_active(
            {"sub": "alice", **LOCAL_MARKER}, settings=settings, lookup_user=lookup
        )
        is True
    )
    # OIDC 关闭且无 OIDC 标记（旧调用路径）同样跳过
    off_settings = _user_settings(oidc_enabled=False)
    assert (
        await oidc.check_oidc_user_active(
            {"sub": "alice"}, settings=off_settings, lookup_user=lookup
        )
        is True
    )
    assert calls == []


async def test_oidc_lookup_error_is_fail_closed_and_not_cached():
    settings = _user_settings()
    calls = []

    async def lookup(subject):
        calls.append(subject)
        raise RuntimeError("database unavailable")

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert len(calls) == 2


async def test_oidc_lookup_missing_is_fail_closed():
    settings = _user_settings()
    assert (
        await oidc.check_oidc_user_active(
            _oidc_claims("alice"), settings=settings, lookup_user=None
        )
        is False
    )


async def test_auth_middleware_rejects_disabled_oidc_local_user(monkeypatch):
    from unittest.mock import MagicMock

    from starlette.requests import Request

    import app.main as main_module

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    claims = {"sub": "alice", **OIDC_MARKER, "role": "operator"}
    monkeypatch.setattr(auth_module, "decode_token", MagicMock(return_value=claims))
    monkeypatch.setattr(oidc, "_get_settings", lambda: _user_settings())

    async def lookup(subject):
        assert subject == "alice"
        return {"exists": True, "disabled": True}

    monkeypatch.setattr(main_module, "_load_oidc_local_user", lookup)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/case/list",
        "headers": [(b"authorization", b"Bearer token")],
        "query_string": b"",
        "url": MagicMock(path="/api/case/list"),
    }
    request = Request(scope)
    sentinel = object()
    from unittest.mock import AsyncMock

    response = await main_module.AuthMiddleware(app=MagicMock()).dispatch(
        request, AsyncMock(return_value=sentinel)
    )
    assert response.status_code == 401
    assert "inactive" in response.body.decode("utf-8")


# ---------------------------------------------------------------------------
# R-08 follow-up: 多实例 OIDC 用户禁用状态共享缓存（Redis + 内存回退）
# ---------------------------------------------------------------------------

USER_CACHE_PREFIX = "ippbx:oidc:user:"


class _FakeUserCacheRedis:
    """最小同步 Redis 替身：支持 set(px)/get/delete 与 TTL 过期。"""

    def __init__(self, clock):
        self.clock = clock
        self.data: dict[str, tuple[str, float | None]] = {}
        self.set_calls: list[tuple[str, str, int | None]] = []
        self.get_calls: list[str] = []
        self.delete_calls: list[tuple[str, ...]] = []

    def set(self, key: str, value: str, px: int | None = None):
        expires_at = None if px is None else self.clock() + px / 1000.0
        self.data[key] = (value, expires_at)
        self.set_calls.append((key, value, px))
        return True

    def get(self, key: str):
        self.get_calls.append(key)
        entry = self.data.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and self.clock() >= expires_at:
            self.data.pop(key, None)
            return None
        return value

    def delete(self, *keys: str) -> int:
        self.delete_calls.append(tuple(keys))
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
        return removed


class _OutageUserCacheRedis:
    def __init__(self):
        self.get_calls = 0
        self.set_calls = 0
        self.delete_calls = 0

    def get(self, *_args, **_kwargs):
        self.get_calls += 1
        raise ConnectionError("redis down")

    def set(self, *_args, **_kwargs):
        self.set_calls += 1
        raise ConnectionError("redis down")

    def delete(self, *_args, **_kwargs):
        self.delete_calls += 1
        raise ConnectionError("redis down")


async def test_oidc_user_cache_propagates_across_instances_via_shared_redis(
    monkeypatch, _isolated_oidc
):
    from app.security import revocation_store

    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": True}

    claims = _oidc_claims("alice")
    # 实例 A：内存/Redis 均空 -> DB 查询并写入两者
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice"]
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    assert key == f"{USER_CACHE_PREFIX}alice"
    assert fake.set_calls and fake.set_calls[0][0] == key
    assert fake.set_calls[0][2] == 30000
    payload = json.loads(fake.set_calls[0][1])
    assert payload == {
        "version": 1,
        "exists": True,
        "disabled": True,
        "expires_at": clock() + 30.0,
        "epoch": "__missing__",
    }

    # 实例 B：本地内存为空，查询共享 Redis 命中 disabled=true，不查 DB
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice"]
    assert key in fake.get_calls

    # Redis 可缓存 exists=false（外部 OIDC 用户）供其他实例复用
    oidc.clear_oidc_user_cache()
    calls.clear()

    async def lookup_missing(subject):
        calls.append(subject)
        return None

    assert await oidc.check_oidc_user_active(
        _oidc_claims("external"), settings=settings, lookup_user=lookup_missing
    ) is True
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(
        _oidc_claims("external"), settings=settings, lookup_user=lookup
    ) is True
    assert calls == ["external"]

    status = oidc.oidc_user_cache_backend_status(settings)
    assert status["redis_enabled"] is True
    assert status["redis_client_injected"] is True
    assert status["redis_prefix"] == USER_CACHE_PREFIX
    assert revocation_store.oidc_user_cache_redis_key("alice", settings) == key


async def test_oidc_user_cache_invalidation_clears_memory_and_redis_for_db_relookup(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    state = {"exists": True, "disabled": True}
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return dict(state)

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice"]
    key = oidc.oidc_user_cache_redis_key("alice", settings)

    # 模拟实例 B 本地缓存为空、命中共享 Redis
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice"]

    # auth_api 更新/删除后调用 invalidate：Redis key 删除，本地内存清空
    state.update({"disabled": False})
    deleted = oidc.invalidate_oidc_user_cache("alice", settings=settings)
    assert deleted == 1
    assert key not in fake.data
    assert fake.delete_calls and fake.delete_calls[-1] == (key,)

    # 失效后本地内存已清空且 Redis key 已删除：重新查 DB 得到新状态
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice", "alice"]
    assert key in fake.data
    assert json.loads(fake.data[key][0])["disabled"] is False
    assert fake.set_calls[1][0] == key

    # 模拟另一实例本地缓存为空：命中已刷新的共享状态（disabled=false），不再返回旧值
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice", "alice"]


async def test_oidc_user_cache_redis_outage_falls_back_to_memory_and_db(
    monkeypatch, _isolated_oidc, caplog
):
    from app.security import revocation_store

    clock = _isolated_oidc
    monkeypatch.setattr(revocation_store, "_monotonic", clock)
    caplog.set_level("WARNING", logger=revocation_store.__name__)
    settings = _user_settings(
        oidc_user_cache_ttl_seconds=30.0,
        oidc_user_cache_backend="redis",
        oidc_user_cache_redis_url="redis://fake.invalid:6379/0",
        oidc_user_cache_key_prefix=USER_CACHE_PREFIX,
    )
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    outage = _OutageUserCacheRedis()
    oidc.set_oidc_user_cache_redis_client(outage)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _oidc_claims("alice")
    # Redis 读失败 -> 回退 DB，写入 Redis 因 backoff 跳过；请求不失败
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert outage.get_calls == 1
    assert outage.set_calls == 0
    # 本地内存命中，不再访问 Redis/DB
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert outage.get_calls == 1

    # backoff 期间清空本地内存：跳过 Redis，直接回退 DB 查询
    oidc.clear_oidc_user_cache()
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice", "alice"]
    assert outage.get_calls == 1

    # 失效操作在 Redis 故障下 best effort：本地内存清空，不抛异常，返回 0
    deleted = oidc.invalidate_oidc_user_cache("alice", settings=settings)
    assert deleted == 0
    assert outage.delete_calls == 0

    warnings = [
        r for r in caplog.records if "OIDC user cache Redis backend unavailable" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "redis://" not in warnings[0].getMessage()

    status = oidc.oidc_user_cache_backend_status(settings)
    assert status["redis_in_backoff"] is True
    assert status["redis_available"] is False
    assert status["redis_url_configured"] is True

    # backoff 冷却后恢复尝试（仍故障 -> 继续 backoff，仍不抛异常）；替换健康 fake 后恢复删除
    clock.advance(6)
    healthy = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(healthy)
    assert await oidc.check_oidc_user_active(
        _oidc_claims("bob"), settings=settings, lookup_user=lambda s: None
    ) is True
    assert healthy.set_calls and healthy.set_calls[0][0] == f"{USER_CACHE_PREFIX}bob"


@pytest.mark.parametrize(
    "corrupt",
    [
        "not-json",
        "[1,2,3]",
        json.dumps({"version": 99, "exists": True, "disabled": False, "expires_at": 99999}),
        json.dumps({"version": 1, "exists": "yes", "disabled": False, "expires_at": 99999}),
        json.dumps({"version": 1, "exists": True, "disabled": "no", "expires_at": 99999}),
        json.dumps({"version": 1, "exists": False, "disabled": True, "expires_at": 99999}),
        json.dumps({"version": 1, "exists": True, "disabled": False, "expires_at": "soon"}),
        json.dumps({"version": 1, "exists": True, "disabled": False, "expires_at": 500}),
    ],
)
async def test_oidc_user_cache_corrupt_or_stale_json_ignored(
    monkeypatch, _isolated_oidc, corrupt
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.set(key, corrupt, px=30000)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    assert await oidc.check_oidc_user_active(
        _oidc_claims("alice"), settings=settings, lookup_user=lookup
    ) is True
    assert calls == ["alice"]
    # 损坏值被 DB 结果覆盖为合法 JSON
    stored = json.loads(fake.data[key][0])
    assert stored["version"] == 1
    assert stored["exists"] is True and stored["disabled"] is False


async def test_oidc_user_cache_redis_ttl_expiry_and_memory_ttl(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    assert key in fake.data

    # 过期后 Redis 与本地内存均失效 -> 重新查 DB 并刷新缓存
    clock.advance(31)
    assert fake.get(key) is None
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice", "alice"]
    assert key in fake.data


async def test_oidc_user_cache_skip_when_oidc_disabled_local_token_or_memory_backend(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    # 本地 HS256 token：完全不触达缓存/Redis/DB
    settings = _user_settings(oidc_enabled=False)
    assert await oidc.check_oidc_user_active(
        {"sub": "alice", **LOCAL_MARKER}, settings=settings, lookup_user=lookup
    ) is True
    assert calls == []
    assert fake.get_calls == [] and fake.set_calls == []

    # OIDC 关闭且无标记：直接放行
    assert await oidc.check_oidc_user_active(
        {"sub": "alice"}, settings=settings, lookup_user=lookup
    ) is True
    assert calls == [] and fake.get_calls == []

    # OIDC 关闭时失效仅清内存，不删除 Redis
    oidc.invalidate_oidc_user_cache("alice", settings=settings)
    assert fake.delete_calls == []

    # memory 后端：即使注入 fake 也不读写 Redis
    mem_settings = _user_settings(oidc_user_cache_backend="memory")
    oidc.reset_oidc_user_cache_redis_client()
    oidc.set_oidc_user_cache_redis_client(fake)
    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(
        claims, settings=mem_settings, lookup_user=lookup
    ) is True
    assert await oidc.check_oidc_user_active(
        claims, settings=mem_settings, lookup_user=lookup
    ) is True
    assert calls == ["alice"]
    assert fake.get_calls == [] and fake.set_calls == []
    status = oidc.oidc_user_cache_backend_status(mem_settings)
    assert status["backend"] == "memory"
    assert status["redis_enabled"] is False


class _VersionedUserCacheRedis(_FakeUserCacheRedis):
    """支持 incr/publish 的同步 Redis 替身（跨实例 epoch/pubsub 失效）。"""

    def __init__(self, clock):
        super().__init__(clock)
        self.incr_calls: list[str] = []
        self.publish_calls: list[tuple[str, str]] = []

    def incr(self, key: str) -> int:
        self.incr_calls.append(key)
        entry = self.data.get(key)
        current = 0 if entry is None else int(str(entry[0]).strip())
        self.data[key] = (str(current + 1), None)
        return current + 1

    def publish(self, channel: str, payload: str) -> int:
        self.publish_calls.append((channel, payload))
        return 0


async def test_oidc_cross_instance_epoch_invalidation_clears_stale_local_cache(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(
        oidc_user_cache_ttl_seconds=30.0,
        oidc_user_cache_channel="custom:oidc:invalidate",
        oidc_user_cache_epoch_key="custom:oidc:epoch",
    )
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _VersionedUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    db_state = {"exists": True, "disabled": False}
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return dict(db_state)

    claims = _oidc_claims("alice")
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)

    # 实例 A：本地/共享均空 -> DB 查询并写入本地内存 + Redis（epoch 缺失记为 None）
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert key in fake.data
    assert epoch_key not in fake.data

    # 无失效时本地命中：不再查 DB，且 epoch 仍缺失保持一致
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]

    # 模拟实例 B：禁用用户后执行失效（清 B 本地 + 删共享 key + INCR epoch + publish）
    saved_instance_a_local = dict(oidc._user_state_cache)
    assert "alice" in saved_instance_a_local
    db_state["disabled"] = True
    deleted = oidc.invalidate_oidc_user_cache("  alice  ", settings=settings)
    assert deleted == 1
    assert key not in fake.data
    assert fake.incr_calls == [epoch_key]
    assert fake.publish_calls
    channel, payload = fake.publish_calls[-1]
    assert channel == "custom:oidc:invalidate"
    assert json.loads(payload) == {"version": 1, "subjects": ["alice"]}

    # 恢复实例 A 的旧本地缓存（模拟其进程内存未被 B 清理）
    oidc._user_state_cache.update(saved_instance_a_local)
    assert "alice" in oidc._user_state_cache

    # A 下次请求发现 epoch 不匹配 -> 丢弃旧本地值 -> 共享 key 已删 -> 查 DB 获知 disabled
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]
    assert json.loads(fake.data[key][0])["disabled"] is True

    # 失效后重新缓存 disabled=true：后续本地命中继续生效
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]


async def test_oidc_epoch_invalidation_defaults_and_normalized_subjects(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _VersionedUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)

    async def lookup(subject):
        return {"exists": True, "disabled": False}

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    deleted = oidc.invalidate_oidc_user_cache(" alice ", "alice", "", None, settings=settings)
    assert deleted == 1
    assert fake.incr_calls == ["ippbx:oidc:user:epoch"]
    channel, payload = fake.publish_calls[-1]
    assert channel == "ippbx:oidc:user:invalidate"
    assert json.loads(payload) == {"version": 1, "subjects": ["alice"]}


async def test_oidc_corrupt_epoch_never_serves_local_cache_and_recovers(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _VersionedUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    fake.set(epoch_key, "corrupt-value", px=None)
    state = {"exists": True, "disabled": False}
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return dict(state)

    claims = _oidc_claims("alice")
    # 损坏 epoch：不抛异常，正确返回（共享缓存仍可作为回退）
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert "alice" in oidc._user_state_cache

    # 禁用用户并失效：损坏 epoch 被重置为合法代次、共享 key 删除、本地失效 -> 回源 DB 拒绝
    state["disabled"] = True
    deleted = oidc.invalidate_oidc_user_cache("alice", settings=settings)
    assert deleted == 1
    assert fake.data[epoch_key][0] == "1"
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]
    # 新状态重新缓存后本地命中继续生效
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]


async def test_oidc_missing_or_corrupt_epoch_without_incr_does_not_break_legacy_client(
    monkeypatch, _isolated_oidc
):
    clock = _isolated_oidc
    settings = _user_settings(oidc_user_cache_ttl_seconds=30.0)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    # 旧 fake 无 incr/publish 方法：失效仍删除 key，不抛异常
    fake = _FakeUserCacheRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _oidc_claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    deleted = oidc.invalidate_oidc_user_cache("alice", settings=settings)
    assert deleted == 1
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice", "alice"]


def test_oidc_cache_settings_env_override(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_CHANNEL", "env:oidc:invalidate")
    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_EPOCH_KEY", "env:oidc:epoch")
    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_INVALIDATION", "both")
    settings = Settings(_env_file=None)
    assert settings.oidc_user_cache_channel == "env:oidc:invalidate"
    assert settings.oidc_user_cache_epoch_key == "env:oidc:epoch"
    assert settings.oidc_user_cache_invalidation == "both"


async def test_auth_middleware_skips_local_token_user_lookup(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from starlette.requests import Request

    import app.main as main_module

    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(
        auth_module,
        "decode_token",
        MagicMock(return_value={"sub": "alice", **LOCAL_MARKER}),
    )

    async def lookup(subject):
        raise AssertionError("local HS256 token must not hit local user DB lookup")

    monkeypatch.setattr(main_module, "_load_oidc_local_user", lookup)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/case/list",
        "headers": [(b"authorization", b"Bearer local-token")],
        "query_string": b"",
        "url": MagicMock(path="/api/case/list"),
    }
    request = Request(scope)
    sentinel = object()
    call_next = AsyncMock(return_value=sentinel)
    response = await main_module.AuthMiddleware(app=MagicMock()).dispatch(request, call_next)
    assert response is sentinel
    assert request.state.user["sub"] == "alice"
