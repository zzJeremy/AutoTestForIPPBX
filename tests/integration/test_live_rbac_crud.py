"""Opt-in live RBAC CRUD smoke test for the 181 deployment."""

import os
import uuid

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live RBAC CRUD smoke",
    ),
]


@pytest.mark.asyncio
async def test_live_rbac_user_crud_and_last_admin_protection():
    admin_username = os.getenv("IPPBX_AUTH_USERNAME")
    admin_password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert admin_username and admin_password

    username = f"live-op-{uuid.uuid4().hex[:8]}"
    password = f"Temp-{uuid.uuid4().hex}-Aa1!"
    replacement = f"Temp-{uuid.uuid4().hex}-Bb2!"
    user_id = None

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15) as client:
        admin_login = await client.post(
            "/auth/login", json={"username": admin_username, "password": admin_password}
        )
        assert admin_login.status_code == 200
        assert admin_login.json()["role"] == "admin"
        client.headers["Authorization"] = f"Bearer {admin_login.json()['access_token']}"

        try:
            created = await client.post(
                "/auth/users",
                json={"username": username, "password": password, "role": "operator"},
            )
            assert created.status_code == 201, created.text
            user_id = created.json()["id"]
            assert "password_hash" not in created.text

            duplicate = await client.post(
                "/auth/users",
                json={"username": username, "password": password, "role": "operator"},
            )
            assert duplicate.status_code == 409

            async with httpx.AsyncClient(base_url=BASE_URL, timeout=15) as operator:
                login = await operator.post(
                    "/auth/login", json={"username": username, "password": password}
                )
                assert login.status_code == 200
                assert login.json()["role"] == "operator"
                operator.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
                forbidden = await operator.get("/auth/users")
                assert forbidden.status_code == 403

            disabled = await client.put(f"/auth/users/{user_id}", json={"disabled": True})
            assert disabled.status_code == 200
            disabled_login = await client.post(
                "/auth/login", json={"username": username, "password": password}
            )
            assert disabled_login.status_code == 401

            updated = await client.put(
                f"/auth/users/{user_id}",
                json={"disabled": False, "password": replacement},
            )
            assert updated.status_code == 200
            old_login = await client.post(
                "/auth/login", json={"username": username, "password": password}
            )
            assert old_login.status_code == 401
            new_login = await client.post(
                "/auth/login", json={"username": username, "password": replacement}
            )
            assert new_login.status_code == 200

            users = await client.get("/auth/users")
            assert users.status_code == 200
            admin = next(item for item in users.json()["items"] if item["username"] == admin_username)
            last_admin = await client.delete(f"/auth/users/{admin['id']}")
            assert last_admin.status_code == 409
        finally:
            if user_id is not None:
                deleted = await client.delete(f"/auth/users/{user_id}")
                assert deleted.status_code == 204, deleted.text
