"""执行编排层的中继/路由被叫号码自愈回归测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.case_number_healing import heal_case_numbers
from app.models.test_case import InterfaceType, Module, TrunkDirection
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit


class FakePool:
    def __init__(self):
        self.registration_queries: list[str] = []
        self.candidate_queries: list[tuple[bool, int]] = []
        self.closed = False

    async def get_number_registration(self, number: str) -> dict | None:
        self.registration_queries.append(number)
        if number == "489999":
            return {"number": number, "fxs_port": None}
        return None

    async def list_valid_numbers(
        self,
        *,
        fxs: bool,
        length: int,
        exclude: set[str] | None = None,
        limit: int = 1000,
    ) -> list[str]:
        self.candidate_queries.append((fxs, length))
        return []

    async def close(self) -> None:
        self.closed = True


def _case(case_id: int, callee_number: str | None):
    return SimpleNamespace(
        id=case_id,
        case_id=f"TC-PBXTRK-{case_id:03d}",
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.FXS,
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        caller_number="489999",
        callee_number=callee_number,
        caller_device_id=None,
        case_name="c",
        precondition=None,
        test_steps=None,
        expected_result=None,
        verify_points=None,
        verify_method=None,
        remark=None,
        parameters=None,
        steps=None,
        exception_scenarios=None,
    )


async def test_engine_keeps_routed_callee_and_skips_only_missing_one(monkeypatch):
    pool = FakePool()
    valid_case = _case(14, "646800004")
    missing_case = _case(15, "")

    import app.services.case_number_healing as service_module

    monkeypatch.setattr(
        service_module.DeviceDb,
        "from_settings",
        staticmethod(lambda _settings: pool),
    )
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(case_number_self_healing=True),
    )

    repos = MagicMock()
    repos.test_case.update = AsyncMock()
    context = SimpleNamespace(device_config={}, add_result=AsyncMock())
    session = SimpleNamespace(commit=AsyncMock())
    execution = SimpleNamespace(notes=None)

    runnable, skipped = await heal_case_numbers(
        repos,
        [valid_case, missing_case],
        context,
        session,
        execution,
        227,
    )

    assert runnable == [valid_case]
    assert skipped == 1
    assert valid_case.callee_number == "646800004"
    assert pool.registration_queries == ["489999", "489999"]
    assert pool.candidate_queries == []
    repos.test_case.update.assert_not_awaited()
    context.add_result.assert_awaited_once()
    assert context.add_result.await_args.kwargs["test_case_id"] == 15
    assert context.add_result.await_args.kwargs["status"] is ResultStatus.SKIPPED
    assert "被叫出局拨号号码缺失" in context.add_result.await_args.kwargs["error_message"]
    session.commit.assert_awaited_once()
    assert execution.notes is None
    assert pool.closed is True
