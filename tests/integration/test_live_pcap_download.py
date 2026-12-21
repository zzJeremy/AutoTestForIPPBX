"""Opt-in live PCAP download smoke test for the 181 deployment."""

import os
import struct
import uuid
from pathlib import Path

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
PCAP_DIR = Path(os.getenv("IPPBX_PCAP_DIR", "/opt/AutoTestForIPPBX/data/pcap"))
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live PCAP download smoke",
    ),
]


@pytest.mark.asyncio
async def test_live_pcap_download_returns_real_binary():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password
    filename = f"live-smoke-{uuid.uuid4().hex}.pcap"
    path = PCAP_DIR / filename
    content = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    preexisting = set(PCAP_DIR.iterdir())
    path.write_bytes(content)

    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=15) as client:
            login = await client.post(
                "/auth/login", json={"username": username, "password": password}
            )
            assert login.status_code == 200
            client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
            response = await client.get(f"/signaling/pcap/{filename}")
            assert response.status_code == 200, response.text
            assert response.headers["content-type"] == "application/vnd.tcpdump.pcap"
            assert response.content == content
            assert "attachment" in response.headers["content-disposition"]
    finally:
        path.unlink(missing_ok=True)
        # export_pcap writes a timestamped export_*.pcap copy; remove any file
        # created by this run so the live smoke leaves the pcap dir untouched.
        for created in set(PCAP_DIR.iterdir()) - preexisting:
            created.unlink(missing_ok=True)
