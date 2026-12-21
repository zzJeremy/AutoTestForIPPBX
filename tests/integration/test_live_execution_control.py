"""Opt-in live API regression for F011 pause/resume on 181.

Creates and removes one temporary wait-only case and its execution.  Enable with
``IPPBX_RUN_LIVE_API_TESTS=1`` and explicit API credentials; never uses a device.
"""

import asyncio
import os
import uuid

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live pause/resume API regression",
    ),
]


@pytest.mark.asyncio
async def test_live_pause_resume_wait_only_case():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password, "live API credentials are required"

    case_id = f"TC-CALL-{uuid.uuid4().int % 1_000_000:06d}"
    execution_id = None
    batch_id = None
    test_case_id = None
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        login = await client.post(
            "/auth/login", json={"username": username, "password": password}
        )
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

        try:
            created = await client.post(
                "/case/create",
                json={
                    "case_id": case_id,
                    "case_name": "F011 live pause/resume smoke",
                    "module": "基本呼叫",
                    "priority": "P2",
                    "case_type": "功能测试",
                    "device_model": "全系列",
                    "caller_interface": "无",
                    "callee_interface": "无",
                    "protocol": "SIP",
                    "access_mode": "SIP终端注册",
                    "precondition": "无设备交互",
                    "test_steps": "1.等待15秒",
                    "expected_result": "等待完成后用例结束",
                    "verify_points": "无",
                    "verify_method": "",
                    "timeout_sec": 30,
                    "is_concurrent": "否",
                    "need_capture": "否",
                    "status": "已激活",
                },
            )
            assert created.status_code == 200, created.text
            assert created.json().get("success") is True, created.text
            test_case_id = created.json()["data"]["id"]

            submitted = await client.post(
                "/test/run",
                json={"test_case_ids": [test_case_id], "triggered_by": "live-pause-smoke"},
            )
            assert submitted.status_code == 200, submitted.text
            execution_id = submitted.json()["data"]["execution_id"]
            batch_id = submitted.json()["data"]["batch_id"]

            await asyncio.sleep(1)
            paused = await client.post(f"/test/pause/{batch_id}")
            assert paused.status_code == 200, paused.text
            assert paused.json()["data"]["status"] == "paused"

            # Let the already-running wait-only case reach its boundary before
            # resuming, avoiding the documented cooperative-pause overlap window.
            await asyncio.sleep(16)
            status = await client.get(f"/test/status/{batch_id}")
            assert status.status_code == 200
            assert status.json()["status"] == "paused"

            resumed = await client.post(f"/test/resume/{batch_id}")
            assert resumed.status_code == 200, resumed.text
            assert resumed.json()["data"]["execution_id"] == execution_id
            assert resumed.json()["data"]["batch_id"] == batch_id

            for _ in range(30):
                status = await client.get(f"/test/status/{batch_id}")
                assert status.status_code == 200
                if status.json()["status"] in {"passed", "failed", "error", "timeout"}:
                    break
                await asyncio.sleep(1)
            else:
                pytest.fail("resumed execution did not reach a terminal state")
        finally:
            if batch_id:
                await client.delete(f"/test/delete/{batch_id}")
            if test_case_id is not None:
                for _ in range(5):
                    response = await client.delete(f"/case/delete/{test_case_id}")
                    if response.status_code == 200:
                        break
                    await asyncio.sleep(0.5)
                assert response.status_code == 200, response.text
