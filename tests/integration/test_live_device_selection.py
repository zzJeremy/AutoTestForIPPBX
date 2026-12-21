"""Opt-in live device-selection smoke test for the 181 deployment."""

import asyncio
import os
import uuid

import aiomysql
import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live device-selection smoke",
    ),
]


async def account_password():
    conn = await aiomysql.connect(
        host=os.environ["IPPBX_IPPBX_MYSQL_HOST"],
        port=int(os.getenv("IPPBX_IPPBX_MYSQL_PORT", "3306")),
        user=os.environ["IPPBX_IPPBX_MYSQL_USER"],
        password=os.environ["IPPBX_IPPBX_MYSQL_PASSWORD"],
        db=os.getenv("IPPBX_IPPBX_MYSQL_DATABASE", "ippbx"),
    )
    try:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT password FROM num_account WHERE username=%s", ("481000",))
            row = await cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise AssertionError("real test account 481000 unavailable")
    return row["password"]


@pytest.mark.asyncio
async def test_live_device_selection_resolves_registrar_and_credentials():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password
    sip_password = await account_password()
    case_id = f"TC-CALL-{uuid.uuid4().int % 1_000_000:06d}"
    device_id = None
    test_case_id = None
    batch_id = None
    execution_id = None

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        login = await client.post("/auth/login", json={"username": username, "password": password})
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        try:
            device = await client.post(
                "/device/create",
                json={
                    "name": f"live-device-{uuid.uuid4().hex[:8]}",
                    "device_type": "ippbx",
                    "ip_address": "198.51.100.6",
                    "port": 5060,
                    "sip_user": "481000",
                    "sip_password": sip_password,
                    "sip_extension": "481000",
                    "web_url": "http://198.51.100.6",
                },
            )
            assert device.status_code == 200, device.text
            device_id = device.json()["data"]["id"]
            assert sip_password not in device.text

            case = await client.post(
                "/case/create",
                json={
                    "case_id": case_id,
                    "case_name": "live device selection smoke",
                    "module": "基本呼叫",
                    "priority": "P2",
                    "case_type": "功能测试",
                    "device_model": "全系列",
                    "caller_interface": "FXS模拟用户",
                    "callee_interface": "无",
                    "protocol": "SIP",
                    "access_mode": "SIP终端注册",
                    "precondition": "真实测试账号已开通",
                    "caller_number": "481000",
                    "test_steps": "1.注册481000",
                    "expected_result": "注册成功",
                    "verify_points": "无",
                    "verify_method": "",
                    "timeout_sec": 30,
                    "is_concurrent": "否",
                    "need_capture": "否",
                    "status": "已激活",
                },
            )
            assert case.status_code == 200 and case.json().get("success") is True, case.text
            test_case_id = case.json()["data"]["id"]

            submitted = await client.post(
                "/test/run",
                json={"test_case_ids": [test_case_id], "device_id": device_id, "triggered_by": "live-device-selection"},
            )
            assert submitted.status_code == 200, submitted.text
            batch_id = submitted.json()["data"]["batch_id"]
            execution_id = submitted.json()["data"]["execution_id"]

            for _ in range(60):
                status = await client.get(f"/test/status/{batch_id}")
                assert status.status_code == 200
                state = status.json()["status"]
                if state in {"passed", "failed", "error", "timeout"}:
                    break
                await asyncio.sleep(1)
            if state != "passed":
                detail = await client.get(f"/test/results/{execution_id}")
                pytest.fail(f"device-selection execution {state}: {detail.text}")
            assert state == "passed", status.text
        finally:
            if batch_id:
                await client.delete(f"/test/delete/{batch_id}")
            if test_case_id:
                await client.delete(f"/case/delete/{test_case_id}")
            if device_id:
                await client.delete(f"/device/delete/{device_id}")
