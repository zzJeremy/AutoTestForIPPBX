"""设备健康检查回归：探测结果必须来自真实探测，异常不得伪装为 ok。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api import device_api

pytestmark = pytest.mark.unit


def _device():
    return SimpleNamespace(
        id=1,
        name="IPPBX",
        ip_address="192.0.2.10",
        port=5060,
        web_url=None,
    )


@pytest.mark.asyncio
async def test_probe_device_reports_probe_results(monkeypatch):
    monkeypatch.setattr(
        device_api, "_ping", AsyncMock(return_value={"status": "reachable"})
    )
    monkeypatch.setattr(
        device_api,
        "_sip_options_sync",
        lambda host, port: {"status": "ok", "code": 200},
    )
    monkeypatch.setattr(
        device_api, "_web_probe", AsyncMock(return_value={"status": "ok", "code": 200})
    )

    result = await device_api._probe_device(_device())  # type: ignore[arg-type]

    assert result["ping_status"] == "reachable"
    assert result["sip_status"] == "ok"
    assert result["sip_code"] == 200
    assert result["web_status"] == "ok"
    assert result["web_code"] == 200
    assert result["response_time"] >= 0


@pytest.mark.asyncio
async def test_probe_device_exceptions_are_not_ok(monkeypatch):
    monkeypatch.setattr(
        device_api, "_ping", AsyncMock(side_effect=RuntimeError("ping failed"))
    )
    monkeypatch.setattr(
        device_api,
        "_sip_options_sync",
        lambda host, port: (_ for _ in ()).throw(RuntimeError("sip failed")),
    )
    monkeypatch.setattr(
        device_api, "_web_probe", AsyncMock(side_effect=RuntimeError("web failed"))
    )

    result = await device_api._probe_device(_device())  # type: ignore[arg-type]

    assert result["ping_status"] == "unreachable"
    assert result["sip_status"] == "fail"
    assert result["sip_code"] is None
    assert result["web_status"] == "fail"
    assert result["web_code"] is None
