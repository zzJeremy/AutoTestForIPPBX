"""用例级设备绑定（多设备对呼对测）API 校验测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routers.case_crud import _validate_device_bindings
from app.api.schemas import TestCaseCreate
from app.services.case_service import attach_device_bindings

pytestmark = pytest.mark.unit


def _device(device_id=7):
    return SimpleNamespace(id=device_id, name="PBX-1", device_type="ippbx")


def _repo(device=None):
    repo = MagicMock()
    repo.device = MagicMock()
    repo.device.get = AsyncMock(return_value=device)
    repo.get = AsyncMock(return_value=device)
    return repo


async def test_validate_bindings_accept_existing_devices():
    data = {"caller_device_id": 7, "callee_device_id": 7}
    errors = await _validate_device_bindings(_repo(_device()), data)
    assert errors == []


async def test_validate_bindings_reject_missing_device():
    errors = await _validate_device_bindings(_repo(None), {"caller_device_id": 99})
    assert len(errors) == 1
    assert errors[0].field == "caller_device_id"
    assert "99" in errors[0].message


async def test_validate_bindings_skip_empty_values():
    for value in (None, ""):
        errors = await _validate_device_bindings(_repo(), {"caller_device_id": value})
        assert errors == []


async def test_validate_bindings_reject_non_integer():
    errors = await _validate_device_bindings(_repo(), {"caller_device_id": "abc"})
    assert errors and errors[0].field == "caller_device_id"


def test_case_create_schema_accepts_device_binding_fields():
    case = TestCaseCreate(
        case_id="TC-CALL-900",
        case_name="跨机对呼",
        module="基本呼叫",
        test_req_id=None,
        caller_device_id=7,
        callee_device_id=9,
    )
    assert case.caller_device_id == 7
    assert case.callee_device_id == 9


async def test_attach_device_bindings_resolves_names_to_ids():
    repo = _repo(_device())
    repo.get_by_name = AsyncMock(return_value=_device())
    cases = [
        {"case_id": "TC-1", "caller_device_name": "PBX-1", "callee_device_name": "PBX-1"},
    ]

    errors = await attach_device_bindings(repo, cases)

    assert errors == []
    assert cases[0]["caller_device_id"] == 7
    assert cases[0]["callee_device_id"] == 7


async def test_attach_device_bindings_reports_unknown_name():
    repo = _repo(None)
    repo.get_by_name = AsyncMock(return_value=None)
    cases = [{"case_id": "TC-1", "caller_device_name": "不存在"}]

    errors = await attach_device_bindings(repo, cases)

    assert len(errors) == 1
    assert errors[0]["field"] == "caller_device_name"
    assert "不存在" in errors[0]["message"]
    assert cases[0].get("caller_device_id") is None


async def test_attach_device_bindings_keeps_explicit_ids():
    repo = _repo(_device())
    cases = [{"case_id": "TC-1", "caller_device_id": 7}]

    errors = await attach_device_bindings(repo, cases)

    assert errors == []
    assert cases[0]["caller_device_id"] == 7
