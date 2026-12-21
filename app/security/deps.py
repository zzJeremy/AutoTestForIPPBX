"""
FastAPI 依赖注入：API 鉴权（SEC-002 修复）

提供 `get_current_user` 依赖，从 Authorization Bearer header 提取并校验 JWT。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.security.auth import AuthError, InvalidTokenError, decode_token, is_auth_enabled
from app.security.scopes import has_scope

logger = logging.getLogger(__name__)

# auto_error=False 让依赖在缺 token 时返回 None 而非直接 403，
# 这样可以在中间件层统一处理鉴权失败，避免依赖项硬编码行为。
_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> dict:
    """获取当前登录用户。

    从 Authorization: Bearer <token> header 提取 JWT，校验后返回 claims。

    Args:
        credentials: HTTPBearer 自动提取的凭证

    Returns:
        JWT claims dict（至少包含 sub 字段）

    Raises:
        HTTPException 401: 若鉴权启用但 token 缺失/无效
    """
    # 若鉴权未启用，直接返回匿名用户
    if not is_auth_enabled():
        return {"sub": "anonymous"}

    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_token(credentials.credentials)
    except InvalidTokenError as e:
        logger.warning(f"Invalid token: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalid or expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except AuthError as e:
        # OIDC discovery/JWKS/introspection 不可用或配置错误：fail-closed 503。
        logger.error(f"Auth service unavailable: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None

    return claims


async def _require_admin(current_user: dict, detail: str) -> dict:
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )
    return current_user


async def get_current_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """要求 JWT 明确携带 admin 角色；旧 token 与匿名用户一律拒绝。"""
    return await _require_admin(current_user, "Administrator privileges required")


async def require_admin_when_enabled(current_user: dict = Depends(get_current_user)) -> dict:
    """写操作的角色门禁：鉴权启用时要求 admin，未启用时保持开发/测试兼容。

    `atip unit` 与本地无鉴权环境默认 `IPPBX_AUTH_ENABLED=false`，此时依赖
    不能把匿名请求判 403，否则所有既有 API 单测都会失效；生产开启鉴权后
    只允许 admin 执行设备/设置等破坏性写操作。
    """
    from app.security.auth import is_auth_enabled as _is_auth_enabled

    if not _is_auth_enabled():
        return current_user
    return await _require_admin(
        current_user, "Administrator privileges required for this write operation"
    )


def require_scope_when_enabled(required_scope: str):
    """细粒度写操作门禁工厂（R-08）。

    鉴权关闭时放行（保持本地/单测兼容）；鉴权启用时要求当前用户 claims
    拥有指定 scope（admin 角色或 admin:all 通配始终通过）。返回的依赖函数
    保持统一 ``__name__ == "require_scope_when_enabled"``，便于路由契约测试。
    """

    async def _require_scope(current_user: dict = Depends(get_current_user)) -> dict:
        from app.security.auth import is_auth_enabled as _is_auth_enabled

        if not _is_auth_enabled():
            return current_user
        if not has_scope(current_user, required_scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {required_scope}",
            )
        return current_user

    _require_scope.__name__ = "require_scope_when_enabled"
    _require_scope.__qualname__ = "require_scope_when_enabled"
    _require_scope.required_scope = required_scope  # type: ignore[attr-defined]
    return _require_scope


def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> Optional[dict]:
    """可选鉴权 — token 缺失时返回 None，不抛 401。

    适用于既允许公开访问又可携带 token 的接口（如健康检查）。
    """
    if not is_auth_enabled():
        return {"sub": "anonymous"}
    if credentials is None or not credentials.credentials:
        return None
    try:
        return decode_token(credentials.credentials)
    except AuthError:
        return None
