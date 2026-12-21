"""Opt-in live authentication/security smoke test for the 181 deployment."""

import os

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live security smoke",
    ),
]


@pytest.mark.asyncio
async def test_live_auth_fail_closed_and_settings_masked():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password, "live API credentials are required"

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15) as client:
        protected = await client.get("/case/list", params={"page_size": 1})
        assert protected.status_code == 401
        assert protected.json()["code"] == 401
        assert protected.headers.get("WWW-Authenticate") == "Bearer"

        wrong = await client.post(
            "/auth/login", json={"username": username, "password": "definitely-wrong-password"}
        )
        assert wrong.status_code == 401

        unknown = await client.post(
            "/auth/login", json={"username": "no-such-live-user", "password": "anything-at-all"}
        )
        assert unknown.status_code == 401

        login = await client.post(
            "/auth/login", json={"username": username, "password": password}
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        cases = await client.get("/case/list", params={"page_size": 1})
        assert cases.status_code == 200

        settings = await client.get("/settings")
        assert settings.status_code == 200, settings.text
        data = settings.json()
        assert data["port"] == 8003
        for key in ("databaseUrl", "sipPassword", "ippbxPassword"):
            assert data[key] in (None, "********")
        assert data["has_secret"]["databaseUrl"] is True
        assert password not in settings.text
        assert token not in settings.text

        users = await client.get("/auth/users")
        logs = await client.get("/logs", params={"limit": 1})
        assert users.status_code == 200, users.text
        assert logs.status_code == 200, logs.text
        assert users.json()["total"] >= 1
        assert login.json()["role"] == "admin"

        missing_pcap = await client.get("/signaling/pcap/definitely-missing.pcap")
        assert missing_pcap.status_code == 404
