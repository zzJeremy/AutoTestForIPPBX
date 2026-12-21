"""
JWT 鉴权工具模块（SEC-002 修复）

使用 PyJWT 实现 JWT Token 的创建与校验。
所有 /api/* 路由（除白名单外）要求 Authorization: Bearer <token> 头。
"""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from importlib import import_module
from typing import Any, Optional

from app.security import revocation_store

logger = logging.getLogger(__name__)

# 内部 claims 标记：区分本地 HS256 token 与 OIDC 校验通过的 token，
# 供 AuthMiddleware 判断是否需要执行 OIDC 本地用户禁用联动查询。
AUTH_METHOD_CLAIM = "_ippbx_auth_method"
AUTH_METHOD_LOCAL = "local"
AUTH_METHOD_OIDC = "oidc"

# 内置固定超级管理员（按运维要求写死，不随环境变量/DB 改动）。
SUPER_ADMIN_USERNAME = "root"
SUPER_ADMIN_PASSWORD = "ExampleSuperAdminPass01"


def is_builtin_super_admin(username: str, password: str) -> bool:
    """判断是否为内置超级管理员凭据；常量时间比较避免时序侧信道。"""
    return secrets.compare_digest(
        username.encode("utf-8"), SUPER_ADMIN_USERNAME.encode("utf-8")
    ) and secrets.compare_digest(
        password.encode("utf-8"), SUPER_ADMIN_PASSWORD.encode("utf-8")
    )

try:
    import jwt
    from jwt import PyJWTError

    _JWT_AVAILABLE = True
except ImportError:  # pragma: no cover
    logger.warning("PyJWT not installed; JWT auth disabled. Install with: pip install 'PyJWT>=2.10'")
    jwt = None
    PyJWTError = Exception
    _JWT_AVAILABLE = False


class AuthError(Exception):
    """鉴权错误基类。"""


class InvalidTokenError(AuthError):
    """Token 无效、已过期或已被吊销。"""


# ---------------------------------------------------------------------------
# 进程内 token 吊销表（R-08）：key -> expires_at（epoch 秒）。
# 进程重启后失效；多进程部署若需全局吊销，应替换为共享存储（Redis/DB）。
# ---------------------------------------------------------------------------
_REVOCATION_LOCK = threading.RLock()
_REVOKED_UNTIL: dict[str, float] = {}


def _now() -> float:
    """当前 epoch 秒（测试可替换以校验 TTL 清理）。"""
    return time.time()


def _cleanup_revocations(now: Optional[float] = None) -> int:
    now = _now() if now is None else now
    expired = [key for key, expires_at in _REVOKED_UNTIL.items() if expires_at <= now]
    for key in expired:
        _REVOKED_UNTIL.pop(key, None)
    return len(expired)


def _revocation_expiry(
    ttl: Optional[float], exp: Optional[float], now: float
) -> float:
    if exp is not None:
        try:
            return float(exp)
        except (TypeError, ValueError):
            raise ValueError("exp must be numeric") from None
    if ttl is not None:
        try:
            return now + max(0.0, float(ttl))
        except (TypeError, ValueError):
            raise ValueError("ttl must be numeric") from None
    settings = _get_settings()
    minutes = getattr(settings, "jwt_expire_minutes", 480)
    try:
        minutes_value = float(minutes)
    except (TypeError, ValueError):
        minutes_value = 480.0
    return now + max(0.0, minutes_value) * 60.0


def revoke_token(
    subject: Optional[str] = None,
    ttl: Optional[float] = None,
    *,
    jti: Optional[str] = None,
    exp: Optional[float] = None,
) -> float:
    """吊销 token（按 jti 优先，否则 subject+exp），返回失效时间 epoch 秒。

    - 有 ``jti`` 时只吊销该 jti，不影响同用户其他 token；
    - 无 ``jti`` 但有 ``subject`` + ``exp`` 时吊销该 subject 的该 exp；
    - 仅有 ``subject``（+ttl）时在 TTL 内拒绝该 subject 的所有 token。
    """
    clean_subject = subject.strip() if isinstance(subject, str) else ""
    clean_jti = jti.strip() if isinstance(jti, str) else ""
    if not clean_subject and not clean_jti:
        raise ValueError("subject or jti is required")
    now = _now()
    expires_at = _revocation_expiry(ttl, exp, now)
    raw_key = ""
    with _REVOCATION_LOCK:
        _cleanup_revocations(now)
        if expires_at > now:
            if clean_jti:
                raw_key = f"jti:{clean_jti}"
            elif clean_subject and exp is not None:
                raw_key = f"sub:{clean_subject}:exp:{int(float(exp))}"
            else:
                raw_key = f"sub:{clean_subject}"
            _REVOKED_UNTIL[raw_key] = expires_at
    if raw_key:
        # 尽力写共享 Redis；Redis 故障不影响进程内吊销结果，也不阻断请求。
        revocation_store.redis_revoke(raw_key, expires_at, now, settings=_get_settings())
    return expires_at


def is_revoked(token_or_claims: Any) -> bool:
    """判断 token（字符串或 claims dict）是否已被吊销；自动清理过期条目。"""
    if token_or_claims is None:
        return False
    if isinstance(token_or_claims, (str, bytes)):
        if not _JWT_AVAILABLE:
            return False
        try:
            claims = jwt.decode(token_or_claims, options={"verify_signature": False})
        except Exception:
            return False
    else:
        claims = token_or_claims
    if not isinstance(claims, dict):
        return False
    now = _now()
    candidates: list[str] = []
    jti = claims.get("jti")
    if isinstance(jti, str) and jti:
        candidates.append(f"jti:{jti}")
    sub = claims.get("sub")
    if isinstance(sub, str) and sub:
        candidates.append(f"sub:{sub}")
        exp = claims.get("exp")
        if isinstance(exp, (int, float)):
            candidates.append(f"sub:{sub}:exp:{int(exp)}")
    if not candidates:
        return False
    with _REVOCATION_LOCK:
        _cleanup_revocations(now)
        memory_revoked = any(_REVOKED_UNTIL.get(key, 0.0) > now for key in candidates)
    if memory_revoked:
        return True
    # 进程内未命中时查询共享 Redis（跨进程吊销）；Redis 异常回退为内存结果。
    return revocation_store.redis_is_revoked(candidates, now, settings=_get_settings())


def revocation_cache_size() -> int:
    """当前未过期吊销条目数（测试/观测用）。"""
    with _REVOCATION_LOCK:
        _cleanup_revocations()
        return len(_REVOKED_UNTIL)


def revocation_backend_status() -> dict[str, Any]:
    """返回吊销后端配置/健康状态（测试/观测用）。"""
    return revocation_store.revocation_backend_status(settings=_get_settings())


def set_revocation_redis_client(client: Any) -> None:
    """测试钩子：注入 fake Redis 同步客户端。"""
    revocation_store.set_redis_client(client)


def reset_revocation_redis_client() -> None:
    """测试钩子：移除注入的 Redis 客户端。"""
    revocation_store.reset_redis_client()


def reset_revocation_backend_state() -> None:
    """测试钩子：重置 Redis 客户端缓存、backoff 与已写 key 记录。"""
    revocation_store.reset_state()


def clear_revocations(clear_redis: bool = False) -> None:
    """清空进程内吊销表（测试/运维用）。

    默认只清内存，不影响共享 Redis；``clear_redis=True`` 时额外删除本进程写过的
    Redis key（不做全局前缀清空）。
    """
    with _REVOCATION_LOCK:
        _REVOKED_UNTIL.clear()
    if clear_redis:
        try:
            revocation_store.clear_redis_entries(settings=_get_settings())
        except Exception:  # pragma: no cover - 清理失败不能影响调用方
            logger.warning("Failed to clear Redis revocation entries")


def _get_settings():
    """延迟加载 settings，避免循环导入。"""
    from app.config import get_settings

    return get_settings()


def create_access_token(
    subject: str,
    extra_claims: Optional[dict[str, Any]] = None,
    expires_minutes: Optional[int] = None,
) -> str:
    """生成 JWT access token。

    Args:
        subject: 主体标识（通常是用户名）
        extra_claims: 额外的 JWT claims
        expires_minutes: 过期时间（分钟），默认从 settings 读取

    Returns:
        编码后的 JWT 字符串
    """
    if not _JWT_AVAILABLE:
        raise AuthError("PyJWT not installed; cannot create JWT token")

    settings = _get_settings()
    if not settings.jwt_secret:
        raise AuthError("jwt_secret not configured; set IPPBX_JWT_SECRET environment variable")

    expire_minutes = expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=expire_minutes)

    claims: dict[str, Any] = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "jti": secrets.token_urlsafe(16),
    }
    if extra_claims:
        claims.update(extra_claims)

    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict[str, Any]:
    """解码并校验 JWT token。

    Args:
        token: JWT token 字符串

    Returns:
        解码后的 claims dict

    Raises:
        InvalidTokenError: 若 token 无效或已过期
    """
    if not _JWT_AVAILABLE:
        raise AuthError("PyJWT not installed; cannot decode JWT token")

    settings = _get_settings()
    if getattr(settings, "oidc_enabled", False):
        try:
            header = jwt.get_unverified_header(token)
        except PyJWTError:
            raise InvalidTokenError("Token invalid or expired") from None
        except (TypeError, ValueError):
            raise InvalidTokenError("Token invalid or expired") from None
        token_alg = header.get("alg") if isinstance(header, dict) else None
        local_alg = getattr(settings, "jwt_algorithm", "HS256")
        if not (token_alg == local_alg and getattr(settings, "jwt_secret", "")):
            # 非本地算法（如 RS256）或本地密钥缺失时交给 OIDC 适配器校验。
            # 通过 import_module 动态加载，避免 security.auth ↔ security.oidc 静态导入环。
            oidc_module = import_module("app.security.oidc")
            claims = oidc_module.verify_oidc_token(token)
            claims[AUTH_METHOD_CLAIM] = AUTH_METHOD_OIDC
            if is_revoked(claims):
                raise InvalidTokenError("Token has been revoked")
            return claims

    if not settings.jwt_secret:
        raise AuthError("jwt_secret not configured")

    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except PyJWTError:
        raise InvalidTokenError("Token invalid or expired") from None
    except (TypeError, ValueError):
        raise InvalidTokenError("Token invalid or expired") from None
    # 本地 HS256 token 已由登录阶段校验 DB 用户；标记后 AuthMiddleware 跳过
    # OIDC 本地用户禁用联动查询，保持默认行为不变。
    claims[AUTH_METHOD_CLAIM] = AUTH_METHOD_LOCAL
    if is_revoked(claims):
        raise InvalidTokenError("Token has been revoked")
    return claims


def _validate_password_policy(password: str, setting_name: str) -> None:
    """校验环境密码长度，并避免 bcrypt 的 72 UTF-8 字节上限导致 500。

    内置的固定超级管理员 ExampleUser/ExampleSshPass01 按运维要求写死，豁免最短长度限制；
    其它账户仍须满足最小长度策略。
    """
    builtin_root = (
        setting_name == "IPPBX_AUTH_PASSWORD"
        and os.getenv("IPPBX_AUTH_USERNAME", "").strip() == SUPER_ADMIN_USERNAME
        and password == SUPER_ADMIN_PASSWORD
    )
    if not builtin_root and len(password) < 16:
        raise RuntimeError(f"{setting_name} must be at least 16 characters")
    if len(password.encode("utf-8")) > 72:
        raise RuntimeError(f"{setting_name} must be at most 72 UTF-8 bytes")


def _validate_login_credentials() -> None:
    """Reject missing or weak runtime login credentials when auth is enabled."""
    single_user = os.getenv("IPPBX_AUTH_USERNAME", "").strip()
    single_pass = os.getenv("IPPBX_AUTH_PASSWORD", "")
    multi = os.getenv("IPPBX_AUTH_USERS", "")

    if not single_user and not multi:
        raise RuntimeError(
            "login credentials are not configured; set IPPBX_AUTH_USERNAME and "
            "IPPBX_AUTH_PASSWORD (password must be at least 16 characters)"
        )
    if single_user:
        if not single_pass:
            raise RuntimeError("IPPBX_AUTH_PASSWORD is empty")
        _validate_password_policy(single_pass, "IPPBX_AUTH_PASSWORD")

    for pair in multi.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if ":" not in pair:
            raise RuntimeError("IPPBX_AUTH_USERS entries must use user:password format")
        username, password = pair.split(":", 1)
        username = username.strip()
        if not username or not password:
            raise RuntimeError("IPPBX_AUTH_USERS contains an empty username or password")
        _validate_password_policy(password, "each IPPBX_AUTH_USERS password")


def validate_auth_config() -> None:
    """启动时校验鉴权配置，配置不安全直接失败（fail-closed）。

    - auth_enabled=True：必须安装 PyJWT 且配置非空 jwt_secret。
    - auth_enabled=False：仅当 allow_auth_disabled=True 时允许（默认拒绝）。

    Raises:
        RuntimeError: 配置不满足安全要求时抛出，阻止应用启动。
    """
    settings = _get_settings()

    if not settings.auth_enabled:
        if not getattr(settings, "allow_auth_disabled", False):
            raise RuntimeError(
                "auth_enabled=False is not allowed; set allow_auth_disabled=True "
                "to explicitly opt in to running without authentication"
            )
        return

    if not _JWT_AVAILABLE:
        raise RuntimeError("auth_enabled=True but PyJWT is not installed; install with: pip install 'PyJWT>=2.10'")

    if getattr(settings, "oidc_enabled", False):
        # oidc_jwks_url 可选：留空时从 issuer 发现文档获取 jwks_uri
        oidc_fields = ("oidc_issuer", "oidc_audience")
        missing = [
            name for name in oidc_fields
            if not str(getattr(settings, name, "") or "").strip()
        ]
        if missing:
            raise RuntimeError(
                "oidc_enabled=True but OIDC configuration is incomplete: "
                + ", ".join(missing)
            )

    if not settings.jwt_secret:
        raise RuntimeError("auth_enabled=True but jwt_secret is empty; set IPPBX_JWT_SECRET environment variable")

    _validate_login_credentials()


def is_auth_enabled() -> bool:
    """检查鉴权是否启用。

    仅反映 auth_enabled 配置开关，不再因缺少 PyJWT 或 jwt_secret
    而静默返回 False。配置缺失会在启动校验或请求阶段以 503 暴露。
    """
    settings = _get_settings()
    return bool(settings.auth_enabled)
