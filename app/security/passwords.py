"""
密码哈希工具模块（SEC-003 修复）

使用 passlib[bcrypt] 实现安全的密码哈希与校验。
所有设备密码（sip_password / web_password）应通过 hash_password 入库、
通过 verify_password 校验，不再以明文形式持久化。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    from passlib.context import CryptContext

    # bcrypt 是 industry-standard 密码哈希算法
    # - 自带 salt（无需单独存储）
    # - 可调 cost factor（默认 12，安全且性能可接受）
    _pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

    _BCRYPT_AVAILABLE = True
except ImportError:  # pragma: no cover
    logger.warning(
        "passlib[bcrypt] not installed; password hashing falls back to SHA-256. "
        "Install with: pip install 'passlib[bcrypt]'"
    )
    import hashlib
    import os

    _BCRYPT_AVAILABLE = False


def hash_password(plain_password: str) -> str:
    """将明文密码哈希为可持久化的字符串。

    Args:
        plain_password: 明文密码

    Returns:
        哈希后的密码字符串（包含算法/salt/cost）
    """
    if not plain_password:
        return ""
    if _BCRYPT_AVAILABLE:
        return _pwd_context.hash(plain_password)
    # Fallback：仅用于未安装 passlib 的开发环境，不应在生产使用
    salt = os.urandom(16).hex()
    digest = hashlib.sha256(f"{salt}:{plain_password}".encode()).hexdigest()
    return f"sha256${salt}${digest}"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """校验明文密码与已哈希密码是否匹配。

    Args:
        plain_password: 明文密码
        hashed_password: 已哈希的密码字符串

    Returns:
        True 若匹配，False 若不匹配或任一参数为空
    """
    if not plain_password or not hashed_password:
        return False
    if _BCRYPT_AVAILABLE:
        # 兼容历史明文：若 hashed_password 不是 bcrypt 格式且与明文相等，则视为匹配
        # 这样旧数据可平滑迁移到哈希存储
        if not hashed_password.startswith(("$2a$", "$2b$", "$2y$")):
            return plain_password == hashed_password
        try:
            return _pwd_context.verify(plain_password, hashed_password)
        except Exception:
            return False
    # Fallback SHA-256
    if hashed_password.startswith("sha256$"):
        try:
            _, salt, digest = hashed_password.split("$", 2)
            return hashlib.sha256(f"{salt}:{plain_password}".encode()).hexdigest() == digest
        except ValueError:
            return False
    return plain_password == hashed_password


def needs_hash(stored_value: str) -> bool:
    """判断已存储的密码是否仍为明文，需要重新哈希。

    Args:
        stored_value: 已存储的密码字符串

    Returns:
        True 若需要重新哈希（即仍为明文）
    """
    if not _BCRYPT_AVAILABLE:
        return False
    return bool(stored_value) and not stored_password_is_hashed(stored_value)


def stored_password_is_hashed(stored_value: str) -> bool:
    """判断已存储的密码是否已哈希。"""
    if not stored_value:
        return False
    if _BCRYPT_AVAILABLE and stored_value.startswith(("$2a$", "$2b$", "$2y$")):
        return True
    if stored_value.startswith("sha256$"):
        return True
    return False
