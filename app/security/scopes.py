"""Fine-grained RBAC scopes (R-08).

Canonical scopes are the only scopes honored by authorization checks; unknown
scope names are ignored. A JWT may carry a ``scopes`` claim (list) that grants
explicit scopes even for an ``operator`` token. ``role=admin`` always expands
to every canonical scope. ``admin:all`` (and ``*`` in a token claim) act as a
wildcard granting all scopes.

Operator default scopes are read-only (``read:all``) unless configured via the
``IPPBX_OPERATOR_SCOPES`` environment variable (comma or whitespace separated).
This keeps existing behavior: an operator token without explicit scopes is
still rejected on all write endpoints.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional

SCOPE_READ_ALL = "read:all"
SCOPE_CASE_WRITE = "case:write"
SCOPE_PLAN_WRITE = "plan:write"
SCOPE_FLOW_WRITE = "flow:write"
SCOPE_EXECUTION_WRITE = "execution:write"
SCOPE_DEVICE_WRITE = "device:write"
SCOPE_SETTINGS_WRITE = "settings:write"
SCOPE_PBX_LOG_WRITE = "pbx_log:write"
SCOPE_NOTIFICATION_WRITE = "notification:write"
SCOPE_EVIDENCE_WRITE = "evidence:write"
SCOPE_ADMIN_ALL = "admin:all"

CANONICAL_SCOPES: tuple[str, ...] = (
    SCOPE_READ_ALL,
    SCOPE_CASE_WRITE,
    SCOPE_PLAN_WRITE,
    SCOPE_FLOW_WRITE,
    SCOPE_EXECUTION_WRITE,
    SCOPE_DEVICE_WRITE,
    SCOPE_SETTINGS_WRITE,
    SCOPE_PBX_LOG_WRITE,
    SCOPE_NOTIFICATION_WRITE,
    SCOPE_EVIDENCE_WRITE,
    SCOPE_ADMIN_ALL,
)

ALL_SCOPES: frozenset[str] = frozenset(CANONICAL_SCOPES)
WRITE_SCOPES: frozenset[str] = frozenset(
    scope for scope in CANONICAL_SCOPES if scope.endswith(":write")
)

_OPERATOR_SCOPES_ENV = "IPPBX_OPERATOR_SCOPES"
_WILDCARD_ALIASES = frozenset({"*", SCOPE_ADMIN_ALL})


def _role_value(role: Any) -> str:
    value = getattr(role, "value", role)
    return value.strip().lower() if isinstance(value, str) else ""


def _iter_scope_items(raw: Any) -> Iterable[str]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return raw.replace(",", " ").split()
    if isinstance(raw, (list, tuple, set, frozenset)):
        items: list[str] = []
        for entry in raw:
            if isinstance(entry, str):
                items.extend(entry.replace(",", " ").split())
        return items
    return ()


def _normalize_scope(scope: str) -> Optional[str]:
    cleaned = scope.strip().lower()
    if not cleaned:
        return None
    if cleaned in _WILDCARD_ALIASES:
        return SCOPE_ADMIN_ALL
    if cleaned in ALL_SCOPES:
        return cleaned
    # Unknown scopes are ignored (forward compatible, fail closed).
    return None


def normalize_scopes(raw: Any) -> frozenset[str]:
    """把任意输入（列表/空格分隔字符串）归一为已知 scope 集合。"""
    normalized = set()
    for item in _iter_scope_items(raw):
        scope = _normalize_scope(item)
        if scope is not None:
            normalized.add(scope)
    return frozenset(normalized)


def _configured_operator_scopes() -> frozenset[str]:
    raw: Optional[str] = os.getenv(_OPERATOR_SCOPES_ENV)
    if raw is None:
        try:
            from app.config import get_settings

            raw = str(getattr(get_settings(), "operator_scopes", "") or "")
        except Exception:
            raw = ""
    if raw is None or not str(raw).strip():
        return frozenset({SCOPE_READ_ALL})
    return normalize_scopes(raw)


def role_scopes(role: Any) -> frozenset[str]:
    """角色默认 scope 集合（不含 token 显式 scopes）。"""
    role_name = _role_value(role)
    if role_name == "admin":
        return ALL_SCOPES
    if role_name == "operator":
        return _configured_operator_scopes()
    return frozenset()


def expand_scopes(role: Any, explicit_scopes: Any = None) -> frozenset[str]:
    """展开用户的最终 scope 集合。

    - admin 始终拥有全部 scope（含 admin:all）。
    - operator 拥有角色默认 scope（默认 read:all），并与 token 显式携带的
      已知 scopes 取并集。
    - 任意 token 的 ``*`` / ``admin:all`` 均展开为全部 scope。
    """
    base = set(role_scopes(role))
    explicit = normalize_scopes(explicit_scopes)
    if SCOPE_ADMIN_ALL in explicit:
        return ALL_SCOPES
    base |= explicit
    if base & _WILDCARD_ALIASES:
        return ALL_SCOPES
    return frozenset(base)


def extract_explicit_scopes(user: dict[str, Any]) -> frozenset[str]:
    """从 claims 中提取显式 scopes（兼容 scopes/scope/scp）。"""
    for key in ("scopes", "scope", "scp"):
        value = user.get(key)
        if value:
            normalized = normalize_scopes(value)
            if normalized:
                return normalized
    return frozenset()


def has_scope(user: Any, required: str) -> bool:
    """判断用户 claims 是否满足指定 scope；admin:all 为通配。"""
    if not isinstance(user, dict) or not required:
        return False
    expanded = expand_scopes(user.get("role"), extract_explicit_scopes(user))
    if not expanded:
        return False
    if SCOPE_ADMIN_ALL in expanded:
        return True
    if required in _WILDCARD_ALIASES:
        return SCOPE_ADMIN_ALL in expanded
    if required.endswith(":*"):
        prefix = required[:-1]
        return any(scope.startswith(prefix) for scope in expanded)
    return required in expanded
