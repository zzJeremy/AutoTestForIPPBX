"""Opt-in live device CRUD smoke test for the 181 deployment."""

import os
import uuid

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live device CRUD smoke",
    ),
]


@pytest.mark.asyncio
async def test_live_device_crud_commits_before_response():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password
    name = f"live-device-{uuid.uuid4().hex[:8]}"
    device_id = None

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15) as client:
        login = await client.post(
            "/auth/login", json={"username": username, "password": password}
        )
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        try:
            created = await client.post(
                "/device/create",
                json={
                    "name": name,
                    "device_type": "ippbx",
                    "ip_address": "127.0.0.1",
                    "port": 5060,
                    "sip_user": "live-user",
                    "sip_password": "live-sip-password-123",
                    "web_url": "http://127.0.0.1",
                    "web_user": "live-admin",
                    "web_password": "live-web-password-123",
                },
            )
            assert created.status_code == 200, created.text
            device_id = created.json()["data"]["id"]

            detail = await client.get(f"/device/detail/{device_id}")
            assert detail.status_code == 200, detail.text
            assert "live-sip-password-123" not in detail.text
            assert "live-web-password-123" not in detail.text

            updated = await client.put(
                f"/device/update/{device_id}",
                json={"device_type": "peer_pbx", "ip_address": "127.0.0.2", "port": 5080},
            )
            assert updated.status_code == 200, updated.text
            detail = await client.get(f"/device/detail/{device_id}")
            assert detail.status_code == 200
            assert detail.json()["data"]["device_type"] == "peer_pbx"
            assert detail.json()["data"]["ip_address"] == "127.0.0.2"
            assert detail.json()["data"]["port"] == 5080
        finally:
            if device_id is not None:
                deleted = await client.delete(f"/device/delete/{device_id}")
                assert deleted.status_code == 200, deleted.text
