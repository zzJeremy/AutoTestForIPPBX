"""OIDC-ready JWT verification adapter (R-08).

Disabled by default. When enabled via settings/environment:

* ``IPPBX_OIDC_ENABLED`` (default false)
* ``IPPBX_OIDC_ISSUER``
* ``IPPBX_OIDC_AUDIENCE``
* ``IPPBX_OIDC_JWKS_URL`` (optional; discovered from
  ``{issuer}/.well-known/openid-configuration`` when empty)
* ``IPPBX_OIDC_ALGORITHMS`` (comma separated, default ``RS256``)
* ``IPPBX_OIDC_DISCOVERY_TTL_SECONDS`` (default 3600)
* ``IPPBX_OIDC_JWKS_TTL_SECONDS`` (default 3600)
* ``IPPBX_OIDC_JWKS_REFRESH_COOLDOWN_SECONDS`` (default 30)
* ``IPPBX_OIDC_HTTP_TIMEOUT_SECONDS`` (default 3)
* ``IPPBX_OIDC_INTROSPECTION_ENABLED`` / ``_URL`` / ``_CLIENT_ID`` /
  ``_CLIENT_SECRET`` / ``_CACHE_TTL_SECONDS``
* ``IPPBX_OIDC_USER_CACHE_INVALIDATION`` (``epoch`` default / ``pubsub`` / ``both``)
* ``IPPBX_OIDC_USER_CACHE_EPOCH_KEY`` (default ``ippbx:oidc:user:epoch``)
* ``IPPBX_OIDC_USER_CACHE_CHANNEL`` (default ``ippbx:oidc:user:invalidate``)

The adapter verifies signature via a TTL JWKS cache (with one rate-limited
refresh on an unknown ``kid``), plus issuer, audience, expiry and not-before;
maps ``scope``/``scp``/``scopes`` to the internal ``scopes`` claim and optional
``roles``/``role`` to ``role``. Token/claims failures raise
``InvalidTokenError`` with a generic message that never contains the token.
Network/discovery/JWKS/introspection failures raise ``OIDCUnavailableError``
or ``OIDCConfigurationError`` (both ``AuthError``) so the API answers 503
instead of misreporting an infrastructure outage as a bad credential.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import jwt
from jwt import PyJWK, PyJWTError

from app.security import revocation_store
from app.security.auth import (
    AUTH_METHOD_CLAIM,
    AUTH_METHOD_LOCAL,
    AUTH_METHOD_OIDC,
    AuthError,
    InvalidTokenError,
)

logger = logging.getLogger(__name__)

_DEFAULT_ALGORITHMS = "RS256"
_DEFAULT_TIMEOUT_SECONDS = 3.0
_DEFAULT_DISCOVERY_TTL_SECONDS = 3600.0
_DEFAULT_JWKS_TTL_SECONDS = 3600.0
_DEFAULT_JWKS_COOLDOWN_SECONDS = 30.0
_DEFAULT_INTROSPECTION_TTL_SECONDS = 60.0
_DEFAULT_USER_CACHE_TTL_SECONDS = 30.0

_ALLOWED_JWK_KEY_TYPES = frozenset({"RSA", "EC", "OKP"})


class OIDCUnavailableError(AuthError):
    """OIDC discovery/JWKS/introspection endpoint is unreachable."""


class OIDCConfigurationError(AuthError):
    """OIDC discovery/JWKS/introspection returned an invalid payload."""


@dataclass
class _JWKSEntry:
    keys_by_kid: dict[str, PyJWK]
    keys: list[PyJWK]
    fetched_at: float
    expires_at: float
    # Monotonic timestamp of the last unknown-kid forced refresh attempt.
    # -inf allows the first unknown kid after a normal fetch to trigger one.
    last_forced_refresh_at: float = field(default_factory=lambda: float("-inf"))


_cache_lock = threading.RLock()
_clients_lock = _cache_lock  # backwards-compatible test helper alias
_discovery_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_jwks_cache: dict[str, _JWKSEntry] = {}
_introspection_cache: dict[str, tuple[float, dict[str, Any]]] = {}
# OIDC subject/username ->
#   (expires_at, {"exists": bool, "disabled": bool}, shared_epoch_token|None)
_user_state_cache: dict[str, tuple[float, dict[str, bool], Optional[str]]] = {}
_user_lookup_warning_at: float = float("-inf")

# 可选 Redis pub/sub 订阅者（后台 daemon 线程；epoch 默认机制不依赖它）
_invalidator_lock = threading.RLock()
_invalidator_thread: Optional[threading.Thread] = None
_invalidator_stop: Optional[threading.Event] = None
_invalidator_pubsub: Any = None
_invalidator_warning_at: float = float("-inf")

# Optional injectable transports. GET fetcher signature: (url, timeout) -> JSON
# value/str/bytes; POST fetcher signature:
# (url, form_dict, timeout, headers) -> JSON value/str/bytes.
_http_get_transport: Optional[Callable[[str, float], Any]] = None
_http_post_transport: Optional[Callable[[str, dict[str, str], float, dict[str, str]], Any]] = None


def _get_settings():
    """延迟加载 settings，避免循环导入并便于测试替换。"""
    from app.config import get_settings

    return get_settings()


def _monotonic() -> float:
    """单调时钟（测试可替换以验证 TTL/冷却）。"""
    return time.monotonic()


def set_http_transport(
    get_fetcher: Optional[Callable[[str, float], Any]] = None,
    post_fetcher: Optional[Callable[[str, dict[str, str], float, dict[str, str]], Any]] = None,
) -> None:
    """注入 OIDC HTTP 传输（测试用）；传 None 恢复标准库 urllib。"""
    global _http_get_transport, _http_post_transport
    _http_get_transport = get_fetcher
    _http_post_transport = post_fetcher


def reset_http_transport() -> None:
    set_http_transport(None, None)


def _as_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            raise OIDCConfigurationError("OIDC endpoint returned invalid JSON") from None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            raise OIDCConfigurationError("OIDC endpoint returned invalid JSON") from None
    return value


def _fetch_json(url: str, timeout: float) -> Any:
    """GET JSON；网络/超时统一收敛为 OIDCUnavailableError，不拼接 token。"""
    transport = _http_get_transport
    try:
        if transport is not None:
            raw = transport(url, timeout)
        else:
            request = urllib.request.Request(
                url, headers={"Accept": "application/json"}, method="GET"
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
    except AuthError:
        raise
    except Exception as exc:
        logger.warning("OIDC GET failed (%s)", type(exc).__name__)
        raise OIDCUnavailableError("OIDC endpoint unavailable") from None
    return _as_json(raw)


def _post_form_json(
    url: str,
    form: dict[str, str],
    timeout: float,
    headers: dict[str, str],
) -> Any:
    """POST application/x-www-form-urlencoded 并解析 JSON。"""
    transport = _http_post_transport
    try:
        if transport is not None:
            raw = transport(url, form, timeout, headers)
        else:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request = urllib.request.Request(
                url, data=data, headers=headers, method="POST"
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
    except AuthError:
        raise
    except Exception as exc:
        logger.warning("OIDC POST failed (%s)", type(exc).__name__)
        raise OIDCUnavailableError("OIDC endpoint unavailable") from None
    return _as_json(raw)


def _float_setting(settings: Any, name: str, default: float) -> float:
    raw = getattr(settings, name, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value != value:  # NaN
        return float(default)
    return value


def _http_timeout(settings: Any) -> float:
    timeout = _float_setting(settings, "oidc_http_timeout_seconds", _DEFAULT_TIMEOUT_SECONDS)
    return timeout if timeout > 0 else _DEFAULT_TIMEOUT_SECONDS


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    parsed = urllib.parse.urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _clear_client_cache() -> None:
    """测试辅助：清空发现文档、JWKS 与 introspection 缓存。"""
    with _cache_lock:
        _discovery_cache.clear()
        _jwks_cache.clear()
        _introspection_cache.clear()
        _user_state_cache.clear()


def clear_oidc_user_cache() -> None:
    """测试辅助：仅清空本进程 OIDC subject -> 本地用户状态内存缓存。

    不影响共享 Redis；用于模拟另一实例本地缓存为空的场景。
    """
    with _cache_lock:
        _user_state_cache.clear()


def _normalize_subject(subject: Any) -> str:
    return subject.strip() if isinstance(subject, str) else ""


def invalidate_oidc_user_cache(
    *subjects: Any,
    settings: Any = None,
) -> int:
    """用户创建/更新/删除后失效本地内存 + 共享 Redis 缓存（best effort）。

    - 始终清理本进程内存缓存；
    - OIDC 未启用时跳过 Redis（避免本地 HS256 路径/单测触发网络调用）；
    - Redis 不可用/异常时仅记录限流告警，不向上抛出。
    返回 Redis 删除的 key 数（memory 后端/失败为 0）。
    """
    resolved = settings if settings is not None else _get_settings()
    normalized = [name for name in (_normalize_subject(s) for s in subjects) if name]
    with _cache_lock:
        if not subjects:
            _user_state_cache.clear()
        for name in normalized:
            _user_state_cache.pop(name, None)
    if not normalized:
        return 0
    if not bool(getattr(resolved, "oidc_enabled", False)):
        return 0
    try:
        return revocation_store.oidc_user_cache_invalidate(normalized, settings=resolved)
    except Exception as exc:  # pragma: no cover - store 已内部兜底
        logger.warning(
            "OIDC user cache invalidation failed (%s); local memory cleared",
            type(exc).__name__,
        )
        return 0


def set_oidc_user_cache_redis_client(client: Any) -> None:
    """测试钩子：注入 OIDC 用户状态缓存 fake Redis 客户端。"""
    revocation_store.set_oidc_user_cache_redis_client(client)


def reset_oidc_user_cache_redis_client() -> None:
    """测试钩子：移除注入客户端并清理故障 backoff。"""
    revocation_store.reset_oidc_user_cache_redis_client()


def reset_oidc_user_cache_backend_state() -> None:
    """测试钩子：重置 OIDC 用户缓存 Redis 客户端缓存/backoff、订阅者与本地内存。"""
    stop_oidc_cache_invalidator()
    revocation_store.reset_oidc_user_cache_state()
    clear_oidc_user_cache()


def oidc_user_cache_backend_status(settings: Any = None) -> dict[str, Any]:
    """返回 OIDC 用户状态共享缓存后端观测状态（不含凭据）。"""
    resolved = settings if settings is not None else _get_settings()
    return revocation_store.oidc_user_cache_backend_status(settings=resolved)


def oidc_user_cache_redis_key(subject: str, settings: Any = None) -> str:
    """返回 subject 对应的共享 Redis key（测试/观测用）。"""
    resolved = settings if settings is not None else _get_settings()
    return revocation_store.oidc_user_cache_redis_key(subject, settings=resolved)


def oidc_user_cache_epoch_key(settings: Any = None) -> str:
    """返回全局失效代次 key（测试/观测用）。"""
    resolved = settings if settings is not None else _get_settings()
    return revocation_store.oidc_user_cache_epoch_key(settings=resolved)


def oidc_user_cache_invalidation_channel(settings: Any = None) -> str:
    """返回 pub/sub 失效频道（测试/观测用）。"""
    resolved = settings if settings is not None else _get_settings()
    return revocation_store.oidc_user_cache_invalidation_channel(settings=resolved)


def _parse_invalidation_event(data: Any) -> list[str]:
    """解析失效事件负载；返回归一化 subject 列表（空列表表示清理全部本地缓存）。"""
    if isinstance(data, (bytes, bytearray)):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError:
            return []
    if not isinstance(data, str):
        return []
    try:
        payload = json.loads(data)
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    raw_subjects = payload.get("subjects")
    if not isinstance(raw_subjects, list):
        return []
    normalized: list[str] = []
    for item in raw_subjects:
        if isinstance(item, str):
            name = item.strip()
            if name and name not in normalized:
                normalized.append(name)
    return normalized


def _apply_local_user_cache_invalidation(subjects: Optional[list[str]]) -> None:
    """按 subject 列表清理本地内存缓存；None/空列表清理全部。"""
    with _cache_lock:
        if not subjects:
            _user_state_cache.clear()
            return
        for name in subjects:
            _user_state_cache.pop(name, None)


def _handle_invalidator_message(message: Any) -> None:
    if not isinstance(message, dict):
        return
    msg_type = message.get("type")
    if isinstance(msg_type, (bytes, bytearray)):
        try:
            msg_type = msg_type.decode("utf-8")
        except UnicodeDecodeError:
            msg_type = None
    if msg_type is not None and msg_type != "message":
        return
    data = message.get("data")
    if data is None:
        return
    _apply_local_user_cache_invalidation(_parse_invalidation_event(data))


def _close_pubsub(pubsub: Any) -> None:
    if pubsub is None:
        return
    closer = getattr(pubsub, "close", None) or getattr(pubsub, "reset", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def _reconnect_wait(stop_event: threading.Event, seconds: float) -> bool:
    return stop_event.wait(max(0.0, seconds))


def _run_oidc_invalidator(
    stop_event: threading.Event, settings: Any, channel: str
) -> None:
    """订阅 Redis 失效频道并在每个进程中清理本地内存缓存（断线重连+退避）。"""
    global _invalidator_pubsub, _invalidator_warning_at
    backoff = 0.5
    while not stop_event.is_set():
        pubsub: Any = None
        try:
            client = revocation_store.get_oidc_user_cache_pubsub_client(settings)
            if client is None:
                if _reconnect_wait(stop_event, backoff):
                    break
                backoff = min(max(backoff * 2, 0.5), 30.0)
                continue
            try:
                try:
                    pubsub = client.pubsub(ignore_subscribe_messages=True)
                except TypeError:
                    pubsub = client.pubsub()
                with _invalidator_lock:
                    _invalidator_pubsub = pubsub
                pubsub.subscribe(channel)
                # 订阅/重连成功时清空本地缓存，弥补断线期间可能错过的事件。
                _apply_local_user_cache_invalidation(None)
                backoff = 0.5
                while not stop_event.is_set():
                    message = pubsub.get_message(timeout=0.5)
                    if message is None:
                        if stop_event.wait(0.05):
                            break
                        continue
                    _handle_invalidator_message(message)
            finally:
                with _invalidator_lock:
                    if _invalidator_pubsub is pubsub:
                        _invalidator_pubsub = None
                _close_pubsub(pubsub)
        except Exception as exc:
            if stop_event.is_set():
                break
            now = _monotonic()
            with _cache_lock:
                should_warn = now - _invalidator_warning_at >= 60.0
                if should_warn:
                    _invalidator_warning_at = now
            if should_warn:
                logger.warning(
                    "OIDC user cache invalidator disconnected (%s); retrying",
                    type(exc).__name__,
                )
            if _reconnect_wait(stop_event, backoff):
                break
            backoff = min(max(backoff * 2, 0.5), 30.0)


def oidc_cache_pubsub_enabled(settings: Any = None) -> bool:
    """当前配置是否需要 OIDC 用户缓存 pub/sub 订阅者（OIDC 启用且模式为 pubsub/both）。"""
    resolved = settings if settings is not None else _get_settings()
    if not bool(getattr(resolved, "oidc_enabled", False)):
        return False
    return revocation_store.oidc_user_cache_invalidation_mode(resolved) in (
        "pubsub",
        "both",
    )


def start_oidc_cache_invalidator(settings: Any = None) -> bool:
    """启动 OIDC 本地缓存 pub/sub 失效订阅线程（幂等、daemon）。

    - OIDC 未启用/非 pubsub|both 模式/未配置 Redis（且未注入客户端）时返回 False，不启动线程；
    - 已在运行返回 True；创建/启动异常安全降级返回 False。
    """
    resolved = settings if settings is not None else _get_settings()
    if not oidc_cache_pubsub_enabled(resolved):
        return False
    try:
        client = revocation_store.get_oidc_user_cache_pubsub_client(resolved)
    except Exception as exc:
        logger.warning(
            "OIDC user cache invalidator not started (%s)", type(exc).__name__
        )
        return False
    if client is None:
        return False
    channel = revocation_store.oidc_user_cache_invalidation_channel(resolved)
    global _invalidator_thread, _invalidator_stop, _invalidator_pubsub
    with _invalidator_lock:
        existing = _invalidator_thread
        if existing is not None and existing.is_alive():
            return True
        stop_event = threading.Event()
        thread = threading.Thread(
            target=_run_oidc_invalidator,
            args=(stop_event, resolved, channel),
            name="oidc-cache-invalidator",
            daemon=True,
        )
        _invalidator_stop = stop_event
        _invalidator_thread = thread
        _invalidator_pubsub = None
        try:
            thread.start()
        except Exception:
            _invalidator_thread = None
            _invalidator_stop = None
            return False
        return True


def stop_oidc_cache_invalidator(timeout: float = 2.0) -> bool:
    """停止 pub/sub 失效订阅线程（幂等）；返回线程是否已退出。"""
    global _invalidator_thread, _invalidator_stop, _invalidator_pubsub
    with _invalidator_lock:
        thread = _invalidator_thread
        stop_event = _invalidator_stop
        pubsub = _invalidator_pubsub
        _invalidator_thread = None
        _invalidator_stop = None
    if stop_event is not None:
        stop_event.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=max(0.0, timeout))
        if thread.is_alive():
            _close_pubsub(pubsub)
            thread.join(timeout=0.2)
    return thread is None or not thread.is_alive()


def oidc_cache_invalidator_status(settings: Any = None) -> dict[str, Any]:
    """返回 pub/sub 订阅者与失效配置状态（不含凭据）。"""
    resolved = settings if settings is not None else _get_settings()
    with _invalidator_lock:
        thread = _invalidator_thread
        running = bool(thread is not None and thread.is_alive())
    return {
        "running": running,
        "mode": revocation_store.oidc_user_cache_invalidation_mode(resolved),
        "channel": revocation_store.oidc_user_cache_invalidation_channel(resolved),
        "epoch_key": revocation_store.oidc_user_cache_epoch_key(resolved),
    }


clear_oidc_caches = _clear_client_cache


def is_oidc_enabled(settings: Any = None) -> bool:
    settings = settings if settings is not None else _get_settings()
    return bool(getattr(settings, "oidc_enabled", False))


def configured_algorithms(settings: Any = None) -> list[str]:
    settings = settings if settings is not None else _get_settings()
    raw = getattr(settings, "oidc_algorithms", _DEFAULT_ALGORITHMS)
    if isinstance(raw, (list, tuple, set)):
        algs = [str(item).strip() for item in raw if str(item).strip()]
    else:
        algs = [
            part.strip()
            for part in str(raw or _DEFAULT_ALGORITHMS).replace(",", " ").split()
            if part.strip()
        ]
    return algs or [_DEFAULT_ALGORITHMS]


def _map_scopes(claims: dict[str, Any]) -> list[str]:
    deduped: list[str] = []
    for key in ("scope", "scp", "scopes"):
        raw = claims.get(key)
        if isinstance(raw, str):
            items = raw.replace(",", " ").split()
        elif isinstance(raw, (list, tuple, set, frozenset)):
            items = [str(item).strip() for item in raw if str(item).strip()]
        else:
            items = []
        for item in items:
            if item and item not in deduped:
                deduped.append(item)
    return deduped


def _map_role(claims: dict[str, Any]) -> Optional[str]:
    roles: list[str] = []
    for key in ("roles", "role"):
        raw_roles = claims.get(key)
        if isinstance(raw_roles, str):
            roles.extend(
                part.strip().lower()
                for part in raw_roles.replace(",", " ").split()
                if part.strip()
            )
        elif isinstance(raw_roles, (list, tuple, set, frozenset)):
            roles.extend(
                str(item).strip().lower()
                for item in raw_roles
                if str(item).strip()
            )
    if "admin" in roles:
        return "admin"
    if "operator" in roles:
        return "operator"
    return roles[0] if roles else None


def discovery_url(issuer: str) -> str:
    """从 issuer 构造标准 OIDC 发现文档 URL。"""
    return issuer.strip().rstrip("/") + "/.well-known/openid-configuration"


def discover_oidc(
    issuer: Optional[str] = None,
    settings: Any = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """获取并校验 OIDC 发现文档（TTL 缓存）。"""
    settings = settings if settings is not None else _get_settings()
    resolved_issuer = str(
        issuer if issuer is not None else getattr(settings, "oidc_issuer", "") or ""
    ).strip()
    if not _is_http_url(resolved_issuer):
        raise OIDCConfigurationError("OIDC issuer is invalid")
    normalized_issuer = resolved_issuer.rstrip("/")
    url = discovery_url(normalized_issuer)
    ttl = _float_setting(
        settings, "oidc_discovery_ttl_seconds", _DEFAULT_DISCOVERY_TTL_SECONDS
    )
    now = _monotonic()
    if not force:
        with _cache_lock:
            cached = _discovery_cache.get(normalized_issuer)
            if cached is not None and now < cached[0]:
                return dict(cached[1])

    payload = _fetch_json(url, _http_timeout(settings))
    if not isinstance(payload, dict):
        raise OIDCConfigurationError("OIDC discovery payload invalid")
    document_issuer = payload.get("issuer")
    if (
        not isinstance(document_issuer, str)
        or not document_issuer.strip()
        or document_issuer.strip().rstrip("/") != normalized_issuer
    ):
        raise OIDCConfigurationError("OIDC discovery issuer mismatch")
    jwks_uri = payload.get("jwks_uri")
    if not _is_http_url(jwks_uri):
        raise OIDCConfigurationError("OIDC discovery jwks_uri invalid")
    result = dict(payload)
    result["issuer"] = document_issuer.strip()
    result["jwks_uri"] = jwks_uri.strip()
    if ttl > 0:
        with _cache_lock:
            _discovery_cache[normalized_issuer] = (now + ttl, result)
    return dict(result)


def _parse_jwks(payload: Any) -> tuple[dict[str, PyJWK], list[PyJWK]]:
    if not isinstance(payload, dict):
        raise OIDCConfigurationError("OIDC JWKS payload invalid")
    keys_raw = payload.get("keys")
    if not isinstance(keys_raw, list) or not keys_raw:
        raise OIDCConfigurationError("OIDC JWKS contains no keys")
    keys_by_kid: dict[str, PyJWK] = {}
    keys: list[PyJWK] = []
    for item in keys_raw:
        if not isinstance(item, dict):
            raise OIDCConfigurationError("OIDC JWKS key invalid")
        use = item.get("use")
        if use not in (None, "", "sig"):
            continue
        if item.get("kty") not in _ALLOWED_JWK_KEY_TYPES:
            raise OIDCConfigurationError("OIDC JWKS key type unsupported")
        try:
            jwk = PyJWK.from_dict(item)
        except Exception:
            raise OIDCConfigurationError("OIDC JWKS key invalid") from None
        keys.append(jwk)
        kid = item.get("kid")
        if isinstance(kid, str) and kid:
            keys_by_kid[kid] = jwk
    if not keys:
        raise OIDCConfigurationError("OIDC JWKS contains no signing keys")
    return keys_by_kid, keys


def _load_jwks(url: str, settings: Any) -> tuple[dict[str, PyJWK], list[PyJWK]]:
    payload = _fetch_json(url, _http_timeout(settings))
    return _parse_jwks(payload)


def _new_jwks_entry(
    keys_by_kid: dict[str, PyJWK],
    keys: list[PyJWK],
    settings: Any,
    now: float,
    *,
    last_forced_refresh_at: float = float("-inf"),
) -> _JWKSEntry:
    ttl = _float_setting(settings, "oidc_jwks_ttl_seconds", _DEFAULT_JWKS_TTL_SECONDS)
    return _JWKSEntry(
        keys_by_kid=keys_by_kid,
        keys=keys,
        fetched_at=now,
        expires_at=now + ttl if ttl > 0 else now,
        last_forced_refresh_at=last_forced_refresh_at,
    )


def _get_jwks_entry(url: str, settings: Any) -> _JWKSEntry:
    ttl = _float_setting(settings, "oidc_jwks_ttl_seconds", _DEFAULT_JWKS_TTL_SECONDS)
    now = _monotonic()
    with _cache_lock:
        entry = _jwks_cache.get(url)
        if entry is not None and ttl > 0 and now < entry.expires_at:
            return entry
        keys_by_kid, keys = _load_jwks(url, settings)
        entry = _new_jwks_entry(keys_by_kid, keys, settings, now)
        _jwks_cache[url] = entry
        return entry


def _refresh_jwks_on_kid_miss(
    url: str, settings: Any, previous: _JWKSEntry
) -> _JWKSEntry:
    """未知 kid 触发一次强制刷新；冷却期内不重复请求。"""
    cooldown = _float_setting(
        settings, "oidc_jwks_refresh_cooldown_seconds", _DEFAULT_JWKS_COOLDOWN_SECONDS
    )
    now = _monotonic()
    with _cache_lock:
        current = _jwks_cache.get(url, previous)
        last_attempt = current.last_forced_refresh_at
        if cooldown > 0 and now - last_attempt < cooldown:
            return current
        # 先记录尝试时间，即使抓取失败也不会被未知 kid 高频打爆。
        current.last_forced_refresh_at = now
        keys_by_kid, keys = _load_jwks(url, settings)
        refreshed = _new_jwks_entry(
            keys_by_kid, keys, settings, now, last_forced_refresh_at=now
        )
        _jwks_cache[url] = refreshed
        return refreshed


def _select_jwk(entry: _JWKSEntry, kid: Optional[str], algorithm: Optional[str]) -> Optional[PyJWK]:
    if isinstance(kid, str) and kid:
        return entry.keys_by_kid.get(kid)
    # 无 kid 时仅当只有一个可用公钥时回退（常见无 kid 的单密钥 JWKS）。
    candidates = [
        key
        for key in entry.keys
        if not getattr(key, "algorithm_name", None)
        or not algorithm
        or getattr(key, "algorithm_name", None) == algorithm
    ]
    if len(candidates) == 1:
        return candidates[0]
    if len(entry.keys) == 1:
        return entry.keys[0]
    return None


def _resolve_signing_key(
    token: str,
    header: dict[str, Any],
    jwks_url: str,
    settings: Any,
) -> Any:
    kid = header.get("kid")
    algorithm = header.get("alg")
    entry = _get_jwks_entry(jwks_url, settings)
    jwk = _select_jwk(entry, kid, algorithm)
    if jwk is None:
        refreshed = _refresh_jwks_on_kid_miss(jwks_url, settings, entry)
        jwk = _select_jwk(refreshed, kid, algorithm)
        if jwk is None:
            raise InvalidTokenError("OIDC token signing key not found")
    return getattr(jwk, "key", jwk)


def _resolve_jwks_url(settings: Any, issuer: str) -> str:
    configured = str(getattr(settings, "oidc_jwks_url", "") or "").strip()
    if configured:
        if not _is_http_url(configured):
            raise OIDCConfigurationError("OIDC jwks_url is invalid")
        return configured
    discovery = discover_oidc(issuer, settings)
    return str(discovery["jwks_uri"])


def introspect_token(token: str, settings: Any = None) -> dict[str, Any]:
    """RFC 7662 token introspection（带 TTL 缓存；失败 fail-closed）。"""
    settings = settings if settings is not None else _get_settings()
    if not isinstance(token, str) or not token.strip():
        raise InvalidTokenError("OIDC token is empty")
    url = str(getattr(settings, "oidc_introspection_url", "") or "").strip()
    if not _is_http_url(url):
        raise OIDCConfigurationError("OIDC introspection_url is invalid")

    cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    ttl = _float_setting(
        settings,
        "oidc_introspection_cache_ttl_seconds",
        _DEFAULT_INTROSPECTION_TTL_SECONDS,
    )
    now = _monotonic()
    if ttl > 0:
        with _cache_lock:
            cached = _introspection_cache.get(cache_key)
            if cached is not None and now < cached[0]:
                return dict(cached[1])

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    client_id = str(getattr(settings, "oidc_introspection_client_id", "") or "")
    client_secret = str(getattr(settings, "oidc_introspection_client_secret", "") or "")
    if client_id or client_secret:
        credentials = f"{client_id}:{client_secret}".encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(credentials).decode("ascii")
    form = {"token": token, "token_type_hint": "access_token"}
    payload = _post_form_json(url, form, _http_timeout(settings), headers)
    if not isinstance(payload, dict) or not isinstance(payload.get("active"), bool):
        raise OIDCConfigurationError("OIDC introspection response invalid")
    result = dict(payload)
    if ttl > 0:
        with _cache_lock:
            _introspection_cache[cache_key] = (now + ttl, result)
    return dict(result)


def verify_oidc_token(token: str, settings: Any = None) -> dict[str, Any]:
    """校验 OIDC JWT 并返回映射后的 claims；失败抛 InvalidTokenError/AuthError。"""
    settings = settings if settings is not None else _get_settings()
    if not getattr(settings, "oidc_enabled", False):
        raise InvalidTokenError("OIDC authentication is not enabled")

    issuer = str(getattr(settings, "oidc_issuer", "") or "").strip()
    audience = str(getattr(settings, "oidc_audience", "") or "").strip()
    algorithms = configured_algorithms(settings)
    if not issuer or not audience:
        raise InvalidTokenError("OIDC configuration is incomplete")
    if not isinstance(token, str) or not token.strip():
        raise InvalidTokenError("OIDC token is empty")

    try:
        header = jwt.get_unverified_header(token)
    except PyJWTError:
        logger.warning("OIDC token header invalid")
        raise InvalidTokenError("OIDC token invalid or expired") from None
    if not isinstance(header, dict):
        raise InvalidTokenError("OIDC token invalid or expired")
    token_alg = header.get("alg")
    if not isinstance(token_alg, str) or token_alg not in algorithms:
        logger.warning("OIDC token algorithm rejected (%s)", type(token_alg).__name__)
        raise InvalidTokenError("OIDC token algorithm not allowed")

    # 发现文档/JWKS 故障以 AuthError 抛出（API 返回 503）；token 本身问题 401。
    jwks_url = _resolve_jwks_url(settings, issuer)
    key = _resolve_signing_key(token, header, jwks_url, settings)

    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=algorithms,
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iss", "aud"]},
        )
    except PyJWTError as exc:
        logger.warning("OIDC token verification failed (%s)", type(exc).__name__)
        raise InvalidTokenError("OIDC token invalid or expired") from None
    except Exception as exc:  # key/verification errors: never leak token
        logger.warning("OIDC token verification error (%s)", type(exc).__name__)
        raise InvalidTokenError("OIDC token verification failed") from None

    if not isinstance(claims, dict):
        raise InvalidTokenError("OIDC token invalid or expired")
    raw_sub = claims.get("sub")
    if raw_sub is None or not str(raw_sub).strip():
        raise InvalidTokenError("OIDC token missing subject")

    mapped = dict(claims)
    mapped[AUTH_METHOD_CLAIM] = AUTH_METHOD_OIDC
    mapped["scopes"] = _map_scopes(claims)
    role = _map_role(claims)
    if role is not None:
        mapped["role"] = role
    mapped["sub"] = str(raw_sub)

    if getattr(settings, "oidc_introspection_enabled", False):
        info = introspect_token(token, settings)
        if info.get("active") is not True:
            raise InvalidTokenError("OIDC token is not active")

    return mapped


def _normalize_user_state(value: Any) -> dict[str, bool]:
    """将 lookup_user 返回值归一为 {"exists": bool, "disabled": bool}。"""
    if value is None:
        return {"exists": False, "disabled": False}
    if isinstance(value, dict):
        exists = bool(value.get("exists", True))
        disabled = bool(value.get("disabled", False)) if exists else False
        return {"exists": exists, "disabled": disabled}
    if isinstance(value, bool):
        return {"exists": True, "disabled": value}
    disabled = getattr(value, "disabled", None)
    if disabled is not None:
        return {"exists": True, "disabled": bool(disabled)}
    return {"exists": True, "disabled": False}


def _uses_epoch_invalidation(settings: Any, shared_enabled: bool) -> bool:
    if not shared_enabled:
        return False
    mode = revocation_store.oidc_user_cache_invalidation_mode(settings)
    return mode in ("epoch", "both")


def _cached_user_state(
    subject: str,
    now: float,
    ttl: float,
    *,
    settings: Optional[Any] = None,
    shared_enabled: bool = False,
) -> Optional[dict[str, bool]]:
    if ttl <= 0:
        return None
    key = _normalize_subject(subject)
    if not key:
        return None
    with _cache_lock:
        entry = _user_state_cache.get(key)
        if entry is None:
            return None
        expires_at, state, stored_epoch = entry
        if now >= expires_at:
            _user_state_cache.pop(key, None)
            return None
        cached_state = dict(state)
    if settings is not None and _uses_epoch_invalidation(settings, shared_enabled):
        available, current_epoch = revocation_store.oidc_user_cache_epoch_get(
            settings=settings
        )
        if not available:
            # Redis 不可用/backoff：回退进程内缓存，保证请求路径可用。
            return cached_state
        if (
            current_epoch == revocation_store.OIDC_EPOCH_INVALID
            or stored_epoch == revocation_store.OIDC_EPOCH_INVALID
            or current_epoch != stored_epoch
        ):
            with _cache_lock:
                if _user_state_cache.get(key) == entry:
                    _user_state_cache.pop(key, None)
            return None
    return cached_state


def _store_user_state(
    subject: str,
    state: dict[str, bool],
    now: float,
    ttl: float,
    *,
    epoch: Optional[str] = None,
) -> None:
    if ttl <= 0:
        return
    key = _normalize_subject(subject)
    if not key:
        return
    epoch_token = epoch if isinstance(epoch, str) else None
    with _cache_lock:
        _user_state_cache[key] = (now + ttl, dict(state), epoch_token)


async def _lookup_state(
    subject: str,
    lookup_user: Optional[Callable[[str], Any]],
    settings: Any,
    now: float,
) -> Optional[dict[str, bool]]:
    if lookup_user is None:
        return None
    normalized = _normalize_subject(subject)
    if not normalized:
        return None
    ttl = _float_setting(
        settings, "oidc_user_cache_ttl_seconds", _DEFAULT_USER_CACHE_TTL_SECONDS
    )
    shared_enabled = bool(getattr(settings, "oidc_enabled", False)) and ttl > 0
    cached = _cached_user_state(
        normalized, now, ttl, settings=settings, shared_enabled=shared_enabled
    )
    if cached is not None:
        return cached
    epoch_guard = _uses_epoch_invalidation(settings, shared_enabled)
    epoch_token: Optional[str] = None
    epoch_available = False
    if epoch_guard:
        # 先读 epoch 再读共享/DB，保证任何后续失效都会让本次写入的 epoch 失配。
        available, epoch_token = revocation_store.oidc_user_cache_epoch_get(
            settings=settings
        )
        epoch_available = bool(available)
        if not available:
            epoch_token = None
    if shared_enabled:
        shared, read_epoch_available, read_epoch_token = (
            revocation_store.oidc_user_cache_read(
                normalized,
                now,
                settings=settings,
                epoch_guard=epoch_guard,
            )
        )
        if shared is not None:
            _store_user_state(
                normalized,
                shared,
                now,
                ttl,
                epoch=(
                    read_epoch_token
                    if epoch_guard and read_epoch_available
                    else epoch_token
                ),
            )
            return shared
        if epoch_guard and read_epoch_available:
            # 原子读返回了当前 epoch（失配/损坏场景）：以最新 token 做后续 DB 写入 CAS。
            epoch_token = read_epoch_token
            epoch_available = True
    try:
        raw = lookup_user(normalized)
        if inspect.isawaitable(raw):
            raw = await raw
        state = _normalize_user_state(raw)
    except Exception as exc:
        global _user_lookup_warning_at
        warning = _monotonic()
        with _cache_lock:
            should_warn = warning - _user_lookup_warning_at >= 60.0
            if should_warn:
                _user_lookup_warning_at = warning
        if should_warn:
            logger.warning(
                "OIDC local user lookup failed (%s); denying request (fail-closed)",
                type(exc).__name__,
            )
        return None
    cache_allowed = True
    if shared_enabled:
        if epoch_guard and epoch_available:
            outcome = revocation_store.oidc_user_cache_write(
                normalized,
                state,
                now,
                ttl,
                settings=settings,
                expected_epoch=epoch_token,
            )
        else:
            outcome = revocation_store.oidc_user_cache_write(
                normalized, state, now, ttl, settings=settings
            )
        if outcome == revocation_store.OIDC_WRITE_EPOCH_MISMATCH:
            # DB 读取期间发生失效（epoch 已递增）：拒绝写入共享与本地缓存，
            # 避免陈旧状态在 TTL 内驻留/传播。
            cache_allowed = False
    if cache_allowed:
        _store_user_state(normalized, state, now, ttl, epoch=epoch_token)
    return state


async def check_oidc_user_active(
    claims: Any,
    *,
    settings: Any = None,
    lookup_user: Optional[Callable[[str], Any]] = None,
    now: Optional[float] = None,
) -> bool:
    """OIDC 主体 ↔ 本地 users 表禁用状态联动检查（fail-closed）。

    规则：
    - 本地 HS256 token（``AUTH_METHOD_CLAIM == "local"``）直接放行，不查库；
    - OIDC 关闭且非 OIDC 标记 token 直接放行（默认行为不变）；
    - OIDC token：按 sub/username 查本地 users 行（带 TTL 缓存）：
      * 存在且 ``disabled=true`` -> 拒绝（返回 False）；
      * 不存在 -> 默认允许外部 OIDC 用户；``oidc_require_local_user=true`` 时拒绝；
      * 查询异常/缺少 lookup -> 拒绝（fail-closed，避免禁用用户绕过）。
    """
    if not isinstance(claims, dict):
        return True
    resolved = settings if settings is not None else _get_settings()
    method = claims.get(AUTH_METHOD_CLAIM)
    if method == AUTH_METHOD_LOCAL:
        return True
    marked_oidc = method == AUTH_METHOD_OIDC
    if not marked_oidc and not getattr(resolved, "oidc_enabled", False):
        return True

    candidates: list[str] = []
    for key in ("sub", "username"):
        value = claims.get(key)
        if isinstance(value, str):
            value = value.strip()
            if value and value not in candidates:
                candidates.append(value)

    snapshot = _monotonic() if now is None else float(now)
    any_exists = False
    for candidate in candidates:
        state = await _lookup_state(candidate, lookup_user, resolved, snapshot)
        if state is None:
            # 无 lookup（调用方未提供查询）或查询异常：fail-closed
            return False
        if state["exists"]:
            any_exists = True
            if state["disabled"]:
                return False
    if not any_exists:
        if bool(getattr(resolved, "oidc_require_local_user", False)):
            return False
    return True
