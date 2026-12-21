"""认证与 FB03 用户权限管理 API。"""

from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime
from typing import Annotated, AsyncGenerator, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.db.session import get_async_session_factory
from app.models.user import User, UserRole
from app.security.auth import (
    SUPER_ADMIN_PASSWORD,
    SUPER_ADMIN_USERNAME,
    AuthError,
    create_access_token,
    decode_token,
    is_auth_enabled,
    is_builtin_super_admin,
    revoke_token,
)
from app.security.deps import get_current_admin, get_current_user
from app.security.passwords import hash_password, needs_hash, verify_password
from app.security.scopes import expand_scopes

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 未知用户也执行一次 bcrypt 校验，降低用户枚举时序差。
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def _strip_username(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("username must not be blank")
    return value


def _validate_password_bytes(value: str | None) -> str | None:
    """bcrypt 只使用前 72 字节，超长直接拒绝。"""
    if value is not None and len(value.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 UTF-8 bytes")
    return value


class LoginRequest(BaseModel):
    """登录请求。"""

    username: str = Field(..., min_length=1, max_length=100, description="用户名")
    password: str = Field(..., min_length=1, description="密码")


class LoginResponse(BaseModel):
    """登录响应。"""

    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Token 有效期（秒）")
    username: str
    role: UserRole


class LogoutResponse(BaseModel):
    """登出/吊销当前 token 响应。"""

    success: bool = True
    revoked: bool = False
    message: str = "Logged out"


class UserCreate(BaseModel):
    """新建用户请求。"""

    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=16)
    role: UserRole = UserRole.OPERATOR
    disabled: bool = False

    _strip_username = field_validator("username")(_strip_username)
    _validate_password = field_validator("password")(_validate_password_bytes)


class UserUpdate(BaseModel):
    """更新用户请求；未提供密码时保留原哈希。"""

    username: Optional[str] = Field(None, min_length=1, max_length=100)
    password: Optional[str] = Field(None, min_length=16)
    role: Optional[UserRole] = None
    disabled: Optional[bool] = None

    _strip_username = field_validator("username")(_strip_username)
    _validate_password = field_validator("password")(_validate_password_bytes)


class UserResponse(BaseModel):
    """用户响应；不包含 password_hash。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: UserRole
    disabled: bool
    created_at: datetime
    updated_at: datetime


class UserListResponse(BaseModel):
    """用户列表响应。"""

    items: list[UserResponse]
    total: int


async def get_login_session() -> AsyncGenerator[Optional[AsyncSession], None]:
    """登录使用可选 DB session；未初始化数据库时保留旧环境用户登录兼容性。"""
    try:
        factory = get_async_session_factory()
    except RuntimeError:
        yield None
        return

    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _bootstrap_credentials() -> Optional[tuple[str, str]]:
    username = os.getenv("IPPBX_AUTH_USERNAME", "").strip()
    password = os.getenv("IPPBX_AUTH_PASSWORD", "")
    if username and password:
        return username, password
    return None


def _load_users() -> dict[str, str]:
    """加载旧环境用户；单用户环境配置优先于同名多用户条目。"""
    users: dict[str, str] = {}
    multi = os.getenv("IPPBX_AUTH_USERS", "")
    for pair in multi.split(","):
        pair = pair.strip()
        if ":" not in pair:
            continue
        username, password = pair.split(":", 1)
        username = username.strip()
        if username and password:
            users[username] = password

    bootstrap = _bootstrap_credentials()
    if bootstrap:
        users[bootstrap[0]] = bootstrap[1]
    return users


def _passwords_equal(password: str, expected: str) -> bool:
    """UTF-8 字节常量时间比较，避免非 ASCII 密码触发 TypeError。"""
    return secrets.compare_digest(password.encode("utf-8"), expected.encode("utf-8"))


def _verify_credentials(username: str, password: str) -> bool:
    """校验旧环境凭据；已知与未知用户都执行字节常量时间比较。"""
    expected = _load_users().get(username)
    if expected is None:
        secrets.compare_digest(password.encode("utf-8"), b"x" * 32)
        return False
    return _passwords_equal(password, expected)


async def _create_user_if_missing(
    session: AsyncSession, username: str, password: str, role: UserRole,
) -> User:
    """不存在则创建用户；并发首登冲突时回滚重读，不覆盖已存在密码。"""
    user = await session.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            disabled=False,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            # 并发首登可能由另一个请求插入；回滚后重新读取，不覆盖其密码。
            await session.rollback()
            user = await session.scalar(select(User).where(User.username == username))
            if user is None:
                raise
    return user


async def _ensure_bootstrap_admin(session: AsyncSession) -> Optional[User]:
    """仅在用户不存在时创建环境管理员；已有 DB 角色、禁用状态与密码均不覆盖。"""
    credentials = _bootstrap_credentials()
    if credentials is None:
        return None
    username, password = credentials
    return await _create_user_if_missing(session, username, password, UserRole.ADMIN)


async def _find_user_by_username(session: AsyncSession, username: str) -> Optional[User]:
    return await session.scalar(select(User).where(User.username == username))


async def _ensure_super_admin(session: AsyncSession) -> User:
    """自愈内置超级管理员：不存在则创建；存在则复位角色/状态/密码，保证 ExampleUser/ExampleSshPass01 固定不变。"""
    user = await _create_user_if_missing(
        session, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD, UserRole.ADMIN
    )
    changed = False
    if user.role != UserRole.ADMIN:
        user.role = UserRole.ADMIN
        changed = True
    if user.disabled:
        user.disabled = False
        changed = True
    if not verify_password(SUPER_ADMIN_PASSWORD, user.password_hash):
        user.password_hash = hash_password(SUPER_ADMIN_PASSWORD)
        changed = True
    if changed:
        await session.flush()
    return user


async def _verify_db_credentials(
    username: str,
    password: str,
    session: AsyncSession,
) -> tuple[bool, Optional[User]]:
    """返回 (是否匹配且启用, 数据库用户)；用于阻止 DB 用户回退到环境密码。"""
    if is_builtin_super_admin(username, password):
        user = await _ensure_super_admin(session)
        return True, user
    bootstrap = _bootstrap_credentials()
    if bootstrap and username == bootstrap[0]:
        user = await _ensure_bootstrap_admin(session)
    else:
        user = await _find_user_by_username(session, username)

    if user is None:
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return False, None

    matched = verify_password(password, user.password_hash)
    if not matched or user.disabled:
        return False, user
    if needs_hash(user.password_hash):
        user.password_hash = hash_password(password)
        await session.flush()
    return True, user


async def _authenticate(
    username: str,
    password: str,
    session: Optional[AsyncSession],
) -> Optional[UserRole]:
    if session is not None:
        matched, user = await _verify_db_credentials(username, password, session)
        if matched and user is not None:
            await session.commit()
            return user.role
        if user is not None:
            return None
        bootstrap = _bootstrap_credentials()
        if bootstrap and username == bootstrap[0]:
            return None
        expected = _load_users().get(username)
        if expected is not None and _passwords_equal(password, expected):
            return UserRole.OPERATOR
        return None

    # 直接调用或数据库未初始化时，保留既有环境账号登录行为。
    if not _verify_credentials(username, password):
        return None
    bootstrap = _bootstrap_credentials()
    if bootstrap and username == bootstrap[0]:
        return UserRole.ADMIN
    return UserRole.OPERATOR


@router.post("/login", response_model=LoginResponse)
async def login(
    req: LoginRequest,
    session: Annotated[Optional[AsyncSession], Depends(get_login_session)] = None,
):
    """校验数据库/环境引导用户，签发包含 role claim 的 JWT。"""
    try:
        role = await _authenticate(req.username, req.password, session)
    except (SQLAlchemyError, ValueError) as exc:
        logger.error("Login credential lookup failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None

    if role is None:
        logger.warning("Failed login attempt for username: %r", req.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        token = create_access_token(
            subject=req.username,
            extra_claims={
                "role": role.value,
                "scopes": sorted(expand_scopes(role.value, None)),
            },
        )
        claims = decode_token(token)
    except AuthError:
        logger.error("Login failed due to auth configuration error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None

    logger.info("User %r logged in with role %s", req.username, role.value)
    return LoginResponse(
        access_token=token,
        expires_in=int(claims["exp"] - claims["iat"]),
        username=req.username,
        role=role,
    )


@router.post("/logout", response_model=LogoutResponse)
@router.post("/revoke", response_model=LogoutResponse, include_in_schema=False)
async def logout(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> LogoutResponse:
    """吊销当前 Bearer token 直到其 exp；鉴权关闭时为 no-op。"""
    if not is_auth_enabled():
        return LogoutResponse(
            success=True, revoked=False, message="Authentication disabled; no-op"
        )
    subject = current_user.get("sub")
    jti = current_user.get("jti")
    exp = current_user.get("exp")
    ttl = None
    try:
        if exp is not None:
            ttl = max(0.0, float(exp) - datetime.now().timestamp())
    except (TypeError, ValueError):
        ttl = None
    try:
        revoke_token(
            subject=subject if isinstance(subject, str) and subject else None,
            ttl=ttl,
            jti=jti if isinstance(jti, str) and jti else None,
            exp=float(exp) if isinstance(exp, (int, float)) else None,
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
        ) from None
    logger.info("User %r logged out; token revoked", subject)
    return LogoutResponse(success=True, revoked=True, message="Token revoked")


async def get_admin_user(
    current_user: Annotated[dict, Depends(get_current_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    """除 JWT role 外，再核对数据库中的当前角色与 disabled 状态。"""
    username = current_user.get("sub")
    if not isinstance(username, str) or not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject")
    try:
        if username == SUPER_ADMIN_USERNAME:
            await _ensure_super_admin(session)
        else:
            await _ensure_bootstrap_admin(session)
        user = await _find_user_by_username(session, username)
    except (SQLAlchemyError, ValueError) as exc:
        logger.error("Administrator lookup failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="User management unavailable",
        ) from None
    if user is None or user.disabled:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account is inactive")
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator privileges required")
    return current_user


async def _username_exists(session: AsyncSession, username: str, exclude_id: Optional[int] = None) -> bool:
    statement = select(User.id).where(User.username == username)
    if exclude_id is not None:
        statement = statement.where(User.id != exclude_id)
    return await session.scalar(statement) is not None


def _reject_builtin_super_admin(username: str, action: str) -> None:
    """内置超级管理员 ExampleUser/ExampleSshPass01 固定不变，禁止创建/修改/删除。"""
    if username == SUPER_ADMIN_USERNAME:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Built-in super administrator cannot be {action}",
        )


async def _get_user_for_update(session: AsyncSession, user_id: int) -> Optional[User]:
    result = await session.execute(select(User).where(User.id == user_id).with_for_update())
    return result.scalar_one_or_none()


async def _prevent_last_active_admin_removal(session: AsyncSession, target: User) -> None:
    if target.role != UserRole.ADMIN or target.disabled:
        return
    result = await session.execute(
        select(User)
        .where(User.role == UserRole.ADMIN, User.disabled.is_(False))
        .with_for_update()
    )
    if len(result.scalars().all()) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot remove or disable the last active administrator",
        )


async def _flush_user(session: AsyncSession, user: User) -> User:
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists") from None
    await session.refresh(user)
    await session.commit()
    return user


@router.get("/users", response_model=UserListResponse)
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _admin: Annotated[dict, Depends(get_admin_user)],
):
    result = await session.execute(select(User).order_by(User.username))
    users = list(result.scalars().all())
    return UserListResponse(items=[UserResponse.model_validate(user) for user in users], total=len(users))


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    _admin: Annotated[dict, Depends(get_admin_user)],
):
    _reject_builtin_super_admin(payload.username, "created")
    if await _username_exists(session, payload.username):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")
    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        disabled=payload.disabled,
    )
    session.add(user)
    flushed = await _flush_user(session, user)
    from app.security.oidc import invalidate_oidc_user_cache

    invalidate_oidc_user_cache(flushed.username)
    return flushed


@router.put("/users/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: Annotated[int, Path(ge=1)],
    payload: UserUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    _admin: Annotated[dict, Depends(get_admin_user)],
):
    user = await _get_user_for_update(session, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    _reject_builtin_super_admin(user.username, "modified")

    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "username" in changes and await _username_exists(session, changes["username"], exclude_id=user_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")
    removes_active_admin = (
        user.role == UserRole.ADMIN
        and not user.disabled
        and (
            changes.get("role", UserRole.ADMIN) != UserRole.ADMIN
            or changes.get("disabled", False) is True
        )
    )
    if removes_active_admin:
        await _prevent_last_active_admin_removal(session, user)

    previous_username = user.username
    for field, value in changes.items():
        if field == "password":
            user.password_hash = hash_password(value)
        else:
            setattr(user, field, value)
    flushed = await _flush_user(session, user)
    from app.security.oidc import invalidate_oidc_user_cache

    invalidate_oidc_user_cache(previous_username, flushed.username)
    return flushed


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: Annotated[int, Path(ge=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
    _admin: Annotated[dict, Depends(get_admin_user)],
) -> Response:
    user = await _get_user_for_update(session, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    _reject_builtin_super_admin(user.username, "deleted")
    await _prevent_last_active_admin_removal(session, user)
    await session.delete(user)
    await session.flush()
    await session.commit()
    from app.security.oidc import invalidate_oidc_user_cache

    invalidate_oidc_user_cache(user.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
