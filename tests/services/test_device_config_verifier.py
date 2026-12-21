"""设备配置生效验证器单元测试（mock DB，不触真机）。"""

from types import SimpleNamespace

import pytest

from app.models.test_case import InterfaceType, Module, TrunkDirection
from app.services.verifiers.device_config import DeviceConfigVerifier

pytestmark = pytest.mark.unit

DB_PARAMS = {"host": "192.0.2.10", "port": 3306, "user": "u", "password": "p", "db": "ippbx"}


async def test_local_numbers_both_checked(monkeypatch):
    calls = []
    async def fake_get(params, number):
        calls.append(number)
        return {"number": number}
    monkeypatch.setattr("app.services.device_access.db_get_number_registration", fake_get)
    case = SimpleNamespace(module=Module.BASIC_CALL, trunk_direction=TrunkDirection.LOCAL,
                           callee_interface=InterfaceType.IP_SIP)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "489001", "callee_number": "489002",
        "verify_points": "", "device_db": DB_PARAMS,
    })

    assert result.status == "passed"
    assert calls == ["489001", "489002"]


async def test_outbound_callee_skips_local_number_check(monkeypatch):
    """中继出局被叫是外部字冠号码，不查本局 num_list（真机回归）"""
    calls = []
    async def fake_get(params, number):
        calls.append(number)
        return {"number": number}
    monkeypatch.setattr("app.services.device_access.db_get_number_registration", fake_get)
    case = SimpleNamespace(module=Module.TRUNK, trunk_direction=TrunkDirection.OUTBOUND,
                           callee_interface=InterfaceType.IP_SIP)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "489001", "callee_number": "24489979",
        "verify_points": "", "device_db": DB_PARAMS,
    })

    assert result.status == "passed"
    assert calls == ["489001"]


async def test_inbound_callee_is_local_and_checked(monkeypatch):
    calls = []
    async def fake_get(params, number):
        calls.append(number)
        return {"number": number}
    monkeypatch.setattr("app.services.device_access.db_get_number_registration", fake_get)
    case = SimpleNamespace(module=Module.TRUNK, trunk_direction=TrunkDirection.INBOUND,
                           callee_interface=InterfaceType.IP_SIP)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "008612000", "callee_number": "489002",
        "verify_points": "", "device_db": DB_PARAMS,
    })

    assert result.status == "passed"
    assert calls == ["489002"]


async def test_num_business_judge_mismatch(monkeypatch):
    async def fake_get(params, number):
        return {"number": number}
    async def fake_business(params, *, number, business_id, expected_enable=True, expected_value=None):
        return {"ok": False, "number": number, "business_id": business_id,
                "actual_enable": False, "actual_value": "",
                "expected_enable": expected_enable, "expected_value": expected_value}
    monkeypatch.setattr("app.services.device_access.db_get_number_registration", fake_get)
    monkeypatch.setattr("app.services.device_access.db_verify_business", fake_business)
    case = SimpleNamespace(module=Module.BASIC_CALL, trunk_direction=TrunkDirection.LOCAL,
                           callee_interface=InterfaceType.IP_SIP)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "489001", "callee_number": "489002",
        "verify_points": "num_business(489001,15)", "device_db": DB_PARAMS,
    })

    assert result.status == "failed"
    assert "未开通" in result.message


@pytest.mark.parametrize("policy", ["strict", "lenient"])
async def test_empty_numbers_without_business_judge_neutral_skip(policy):
    case = SimpleNamespace(module=Module.BASIC_CALL, trunk_direction=TrunkDirection.LOCAL,
                           callee_interface=InterfaceType.NONE)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "", "callee_number": "",
        "verify_points": "页面显示正常", "device_db": {},
    }, policy=policy)

    assert result.status == "skipped"
    assert result.details["reason"] == "not_applicable"
    assert result.details["checks"] == []


async def test_transit_numbers_without_business_judge_neutral_skip():
    case = SimpleNamespace(module=Module.TRUNK, trunk_direction=TrunkDirection.TRANSIT,
                           callee_interface=InterfaceType.SIP_TRUNK)

    result = await DeviceConfigVerifier().verify({
        "test_case": case, "caller_number": "008612000", "callee_number": "646800004",
        "verify_points": "", "device_db": DB_PARAMS,
    })

    assert result.status == "skipped"
    assert result.details["reason"] == "not_applicable"
