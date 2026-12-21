"""前转网管会话复用（WebForwardApi）/ build_rig(shared=) 回归。"""

from __future__ import annotations

import asyncio
import json

import pytest

import app.capabilities.analog_rig as analog_rig_mod

pytestmark = pytest.mark.unit


class FakePage:
    def __init__(self, page_id: str = "active-1"):
        self.page_id = page_id
        self.closed = False
        self.evaluated: list[str] = []

    def is_closed(self):
        return self.closed

    async def evaluate(self, expression: str):
        self.evaluated.append(str(expression))
        if "location.href" in expression:
            return "http://198.51.100.6/pbx/views/routeConfig/routeConfig"
        if "getWsInfo" in expression:
            return {"status": 200, "body": json.dumps({"code": 200, "data": {"port": 8888}})}
        if "setOneNumberConfig" in expression:
            return {"status": 200, "body": json.dumps({"code": 200, "msg": "ok"})}
        if "notifyAll" in expression:
            return {"status": 200, "body": json.dumps({"code": 200})}
        return None


class FakePlugin:
    def __init__(self):
        self.teardown_calls = 0

    async def teardown(self):
        self.teardown_calls += 1


@pytest.mark.asyncio
async def test_web_forward_api_uses_active_pbx_page_without_launching_browser(monkeypatch):
    from app.core import web_session

    async def fast_sleep(seconds, *args, **kwargs):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    page = FakePage()
    web_session.set_active_web_page(page)
    api = analog_rig_mod.WebForwardApi(
        "198.51.100.6", {"web_user": "admin", "web_password": "pw"}, shared=True
    )

    async def forbidden_ensure():
        raise AssertionError("active page must be reused without own browser")

    api._ensure = forbidden_ensure

    try:
        await api.close("489904", "unconditional", notify=False)
        result = await api.open("489904", "unconditional", "489905")
        assert result["status"] == "applied"
        assert any("setOneNumberConfig" in expr for expr in page.evaluated)
        assert sum("notifyAll" in expr for expr in page.evaluated) == 1
        await api.close("489904", "unconditional", notify=False)
        await api.stop()
        # 批次末统一补一次 notifyAll 清理
        assert sum("notifyAll" in expr for expr in page.evaluated) == 2
    finally:
        web_session.clear_active_web_page(page)


@pytest.mark.asyncio
async def test_web_forward_api_revalidates_active_page_and_falls_back_when_logged_out(monkeypatch):
    from app.core import web_session

    async def fast_sleep(seconds, *args, **kwargs):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    logged_out = FakePage("logged-out")
    logged_out.evaluate = lambda expr: _async_value(
        "http://198.51.100.6/pbx/views/login"
        if "location.href" in str(expr)
        else {"status": 200, "body": json.dumps({"code": 200, "data": {"port": 8888}})}
    )
    web_session.set_active_web_page(logged_out)
    api = analog_rig_mod.WebForwardApi(
        "198.51.100.6", {"web_user": "admin", "web_password": "pw"}, shared=True
    )
    own = FakePage("own-1")

    async def fake_own():
        return own

    api._own_page = fake_own
    try:
        result = await api.open("489904", "unconditional", "489905")
        assert result["status"] == "applied"
        assert any("setOneNumberConfig" in expr for expr in own.evaluated)
        assert any("notifyAll" in expr for expr in own.evaluated)
        await api.stop()
    finally:
        web_session.clear_active_web_page(logged_out)


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_build_rig_passes_shared_to_rig_and_forward_api(monkeypatch):
    captured: dict = {}

    class FakeAnalogRig:
        def __init__(self, cfg, credentials, **kwargs):
            captured.update(kwargs)
            captured["started"] = False

        async def start(self):
            captured["started"] = True

    class FakeSip:
        async def connect(self):
            return None

    monkeypatch.setattr(analog_rig_mod, "AnalogRig", FakeAnalogRig)
    monkeypatch.setattr(analog_rig_mod, "SipClient", FakeSip)

    rig = await analog_rig_mod.build_rig(
        host="198.51.100.6",
        credentials={"ssh_password": "x"},
        shared=True,
    )
    assert isinstance(rig, FakeAnalogRig)
    assert captured["started"] is True
    assert captured["shared"] is True
    assert isinstance(captured["forward_api"], analog_rig_mod.WebForwardApi)
    assert captured["forward_api"].shared is True

    captured.clear()
    await analog_rig_mod.build_rig(
        host="198.51.100.6",
        credentials={"ssh_password": "x"},
    )
    assert captured["shared"] is False
    assert captured["forward_api"].shared is False
