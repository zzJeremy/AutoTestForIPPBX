"""写操作角色门禁（F-07）回归。"""

import pytest
from fastapi import HTTPException

from app.security import auth as auth_module
from app.security.deps import require_admin_when_enabled


@pytest.mark.asyncio
async def test_admin_guard_allows_when_auth_disabled(monkeypatch):
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: False)
    claims = {"sub": "anonymous"}
    assert await require_admin_when_enabled(claims) is claims


@pytest.mark.asyncio
async def test_admin_guard_rejects_operator_when_auth_enabled(monkeypatch):
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    with pytest.raises(HTTPException) as exc:
        await require_admin_when_enabled({"sub": "op", "role": "operator"})
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_guard_allows_admin_when_auth_enabled(monkeypatch):
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    claims = {"sub": "root", "role": "admin"}
    assert await require_admin_when_enabled(claims) is claims
