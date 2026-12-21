"""执行前用例号码自愈回归测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.test_case import InterfaceType, Module, TrunkDirection
from app.services.case_number_healing import (
    CaseNumberHealer,
    NoReplacementError,
    NumberKind,
    heal_test_case_numbers,
)

pytestmark = pytest.mark.unit


class FakePool:
    def __init__(self, registrations: dict[str, dict], candidates: list[str]):
        self.registrations = registrations
        self.candidates = candidates
        self.registration_queries: list[str] = []
        self.candidate_queries: list[tuple[bool, int]] = []
        self.candidate_prefixes: list[str | None] = []
        self.closed = False

    async def get_number_registration(self, number: str) -> dict | None:
        self.registration_queries.append(number)
        return self.registrations.get(number)

    async def list_valid_numbers(
        self,
        *,
        fxs: bool,
        length: int,
        exclude: set[str] | None = None,
        limit: int = 1000,
        prefix: str | None = None,
    ) -> list[str]:
        self.candidate_queries.append((fxs, length))
        self.candidate_prefixes.append(prefix)
        excluded = exclude or set()
        return [
            number
            for number in sorted(self.candidates, key=int, reverse=True)
            if len(number) == length
            and number not in excluded
            and (not prefix or number.startswith(prefix))
        ]

    async def close(self) -> None:
        self.closed = True


def _case(**overrides):
    values = dict(
        id=1,
        case_id="TC-CALL-001",
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        module=Module.BASIC_CALL,
        trunk_direction=TrunkDirection.LOCAL,
        caller_number="489999",
        callee_number="489998",
        caller_device_id=None,
        case_name="489999 呼叫 489998",
        precondition="主叫 489999 正常；被叫 489998 可达",
        test_steps="1.主叫489999摘机; 2.拨号489998; 3.应答。",
        expected_result="489999 与 489998 接通",
        verify_points="14899980 不应被误改",
        verify_method=None,
        remark=None,
        parameters={"callee": "489998"},
        steps=[{"action": "call", "params": {"callee": "sip:489998@pbx"}}],
        exception_scenarios=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    ("interface", "expected"),
    [
        (InterfaceType.IP_SIP, True),
        (InterfaceType.FXS, False),
    ],
)
async def test_registration_kind_is_checked_against_case_interface(interface, expected):
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=[],
    )
    healer = CaseNumberHealer(pool)
    kind = NumberKind.FXS if interface is InterfaceType.FXS else NumberKind.IP_SIP

    assert await healer._registration_matches("489999", kind) is expected


@pytest.mark.parametrize(
    ("module", "direction"),
    [
        (Module.BASIC_CALL, TrunkDirection.OUTBOUND),
        (Module.BASIC_CALL, TrunkDirection.INBOUND),
        (Module.BASIC_CALL, TrunkDirection.TRANSIT),
        (Module.TRUNK, TrunkDirection.LOCAL),
        (Module.ROUTE, None),
    ],
)
async def test_routed_callee_prefix_is_preserved_without_local_healing(module, direction):
    """中继/路由被叫的字冠拨号串不得查本局号码池，也不得被同长度分机替换。"""
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=["489999", "481002"],
    )
    healer = CaseNumberHealer(pool)
    case = _case(
        module=module,
        trunk_direction=direction,
        callee_interface=InterfaceType.FXS,
        callee_number="646800004",
        case_name="489999 呼叫 646800004",
        test_steps="拨号646800004",
        parameters={"callee": "646800004"},
    )

    replacements = await healer.heal_case(case)

    assert replacements == []
    assert case.callee_number == "646800004"
    assert case.case_name == "489999 呼叫 646800004"
    assert case.test_steps == "拨号646800004"
    assert case.parameters == {"callee": "646800004"}
    assert pool.registration_queries == ["489999"]
    assert pool.candidate_queries == []


async def test_routed_case_still_heals_local_caller_but_not_prefixed_callee():
    pool = FakePool(
        registrations={},
        candidates=["489999", "481002"],
    )
    case = _case(
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        caller_number="489998",
        callee_interface=InterfaceType.FXS,
        callee_number="646800004",
        case_name="489998 呼叫 646800004",
        test_steps="拨号646800004",
    )

    replacements = await CaseNumberHealer(pool).heal_case(case)

    assert [(item.role, item.old_number, item.new_number) for item in replacements] == [
        ("caller", "489998", "489999")
    ]
    assert case.callee_number == "646800004"
    assert case.case_name == "489999 呼叫 646800004"
    assert case.test_steps == "拨号646800004"
    assert pool.registration_queries == ["489998"]
    assert pool.candidate_queries == [(False, 6)]


@pytest.mark.parametrize("number", ["646800004", "+1646800004", "64*6800004#"])
async def test_routed_callee_accepts_legal_outbound_dial_string(number):
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=[],
    )
    case = _case(
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        callee_interface=InterfaceType.FXS,
        callee_number=number,
    )

    assert await CaseNumberHealer(pool).heal_case(case) == []
    assert case.callee_number == number
    assert pool.registration_queries == ["489999"]
    assert pool.candidate_queries == []


@pytest.mark.parametrize("number", [None, "", "   "])
async def test_missing_routed_callee_is_reported_instead_of_extension_healing(number):
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=["489999"],
    )
    case = _case(
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        callee_interface=InterfaceType.FXS,
        callee_number=number,
    )

    with pytest.raises(NoReplacementError, match="被叫出局拨号号码缺失"):
        await CaseNumberHealer(pool).heal_case(case)

    assert case.callee_number == number
    assert pool.registration_queries == ["489999"]
    assert pool.candidate_queries == []


@pytest.mark.parametrize("number", ["sip:646800004@pbx", "646 800004", "646-800004", "abc"])
async def test_invalid_routed_callee_is_reported_without_local_healing(number):
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=["489999"],
    )
    case = _case(
        module=Module.ROUTE,
        trunk_direction=TrunkDirection.OUTBOUND,
        callee_interface=InterfaceType.FXS,
        callee_number=number,
    )

    with pytest.raises(NoReplacementError, match="不是合法出局拨号串"):
        await CaseNumberHealer(pool).heal_case(case)

    assert case.callee_number == number
    assert pool.registration_queries == ["489999"]
    assert pool.candidate_queries == []


async def test_invalid_callee_is_replaced_by_next_largest_same_kind_number():
    pool = FakePool(
        registrations={
            "489999": {"number": "489999", "fxs_port": None},
            "489995": {"number": "489995", "fxs_port": None},
            "489994": {"number": "489994", "fxs_port": None},
        },
        candidates=["489999", "489995", "489994"],
    )
    healer = CaseNumberHealer(pool)
    case = _case()

    replacements = await healer.heal_case(case)

    assert [(item.role, item.old_number, item.new_number) for item in replacements] == [
        ("callee", "489998", "489995")
    ]
    assert case.callee_number == "489995"
    assert case.case_name == "489999 呼叫 489995"
    assert case.test_steps == "1.主叫489999摘机; 2.拨号489995; 3.应答。"
    assert case.parameters == {"callee": "489995"}
    assert case.steps[0]["params"]["callee"] == "sip:489995@pbx"
    # 全号替换不能命中更长数字串。
    assert case.verify_points == "14899980 不应被误改"


async def test_two_invalid_numbers_are_allocated_descending_without_collision():
    pool = FakePool(
        registrations={},
        candidates=["489999", "489995", "489994"],
    )
    healer = CaseNumberHealer(pool)
    case = _case(caller_number="489997", callee_number="489998")

    replacements = await healer.heal_case(case)

    assert [(item.old_number, item.new_number) for item in replacements] == [
        ("489997", "489999"),
        ("489998", "489995"),
    ]
    assert case.caller_number == "489999"
    assert case.callee_number == "489995"


async def test_fxs_case_receives_fxs_candidate():
    pool = FakePool(
        registrations={
            "481000": {"number": "481000", "fxs_port": 0},
            "481002": {"number": "481002", "fxs_port": 2},
        },
        candidates=["481000", "481002"],
    )
    healer = CaseNumberHealer(pool)
    case = _case(
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        caller_number="481000",
        callee_number="489998",
    )

    replacements = await healer.heal_case(case)

    assert [(item.old_number, item.new_number) for item in replacements] == [
        ("489998", "481002")
    ]
    assert case.callee_number == "481002"


async def test_case_without_replacement_is_reported_without_mutation():
    pool = FakePool(registrations={}, candidates=[])
    healer = CaseNumberHealer(pool)
    case = _case(caller_number="489998", callee_number="489998")

    with pytest.raises(NoReplacementError, match="无可用的IP用户\\(SIP\\)替换号码"):
        await healer.heal_case(case)

    assert case.caller_number == "489998"
    assert case.callee_number == "489998"


async def test_heal_test_case_numbers_updates_repo_and_reports_unhealable():
    pool = FakePool(
        registrations={
            "489999": {"number": "489999", "fxs_port": None},
            "489995": {"number": "489995", "fxs_port": None},
        },
        candidates=["489999", "489995"],
    )
    healer_case = _case()
    invalid_case = _case(
        id=2,
        case_id="TC-CALL-999",
        caller_number="489997",
        callee_number="489998",
        test_steps="拨号489998",
    )
    repos = MagicMock()
    repos.test_case.update = AsyncMock()

    def fake_from_settings(_settings):
        return pool

    import app.services.case_number_healing as module
    original_from_settings = module.DeviceDb.from_settings
    module.DeviceDb.from_settings = staticmethod(fake_from_settings)
    try:
        summary = await heal_test_case_numbers(repos, [healer_case, invalid_case])
    finally:
        module.DeviceDb.from_settings = original_from_settings

    assert [(item.old_number, item.new_number) for item in summary.replacements] == [
        ("489998", "489995")
    ]
    assert [case_id for case_id, _reason in summary.unhealable] == ["TC-CALL-999"]
    repos.test_case.update.assert_awaited_once()
    assert repos.test_case.update.await_args.args[0] == 1
    assert repos.test_case.update.await_args.kwargs["callee_number"] == "489995"
    assert repos.test_case.update.await_args.kwargs["test_steps"] == (
        "1.主叫489999摘机; 2.拨号489995; 3.应答。"
    )
    assert pool.closed is True


async def test_routed_callee_is_preserved_and_missing_one_is_reported():
    pool = FakePool(
        registrations={"489999": {"number": "489999", "fxs_port": None}},
        candidates=[],
    )
    valid_case = _case(
        id=1,
        case_id="TC-PBXTRK-014",
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        callee_interface=InterfaceType.FXS,
        callee_number="646800004",
    )
    missing_case = _case(
        id=2,
        case_id="TC-PBXTRK-015",
        module=Module.TRUNK,
        trunk_direction=TrunkDirection.OUTBOUND,
        callee_interface=InterfaceType.FXS,
        callee_number="",
    )
    repos = MagicMock()
    repos.test_case.update = AsyncMock()

    import app.services.case_number_healing as module

    original_from_settings = module.DeviceDb.from_settings
    module.DeviceDb.from_settings = staticmethod(lambda _settings: pool)
    try:
        summary = await heal_test_case_numbers(repos, [valid_case, missing_case])
    finally:
        module.DeviceDb.from_settings = original_from_settings

    assert summary.replacements == []
    assert valid_case.callee_number == "646800004"
    assert [case_id for case_id, _reason in summary.unhealable] == ["TC-PBXTRK-015"]
    assert "被叫出局拨号号码缺失" in summary.unhealable[0][1]
    repos.test_case.update.assert_not_awaited()
    assert pool.registration_queries == ["489999", "489999"]
    assert pool.candidate_queries == []
    assert pool.closed is True


async def test_heal_groups_cases_by_bound_device():
    """多设备：用例绑定设备各自连对应 ippbx 库取号（同号不同库互不干扰）"""
    device_a = SimpleNamespace(id=7, ip_address="192.0.2.10", db_user="ua", db_port=3306)
    device_b = SimpleNamespace(id=8, ip_address="192.0.2.20", db_user="ub", db_port=3306)
    repos = MagicMock()
    repos.test_case.update = AsyncMock()
    repos.device.get = AsyncMock(side_effect=lambda device_id: {7: device_a, 8: device_b}.get(device_id))
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": None, "web_password": None,
                      "ssh_password": None, "db_password": "pw"}
    )

    case_a = _case(id=1, caller_number="489997", callee_number=None, caller_device_id=7)
    case_b = _case(id=2, case_id="TC-CALL-002", caller_number="489997", callee_number=None,
                   caller_device_id=8)

    import app.services.case_number_healing as module

    class FakeDeviceDb:
        closed = False
        def __init__(self, *, host, port=3306, user="", password="", database="ippbx", **kw):
            self.host = host
        @classmethod
        def from_settings(cls, settings):
            return cls(host="settings-fallback")
        async def get_number_registration(self, number):
            # 489997 在两台设备上都无效（触发自愈）
            return {"number": number, "fxs_port": None} if number != "489997" else None
        async def list_valid_numbers(self, *, fxs, length, exclude=None, limit=1000, prefix=None):
            # A 库给 489999，B 库给 489995（同号不同库）
            pool = ["489999"] if self.host == "192.0.2.10" else ["489995"]
            return [n for n in pool if not exclude or n not in exclude]
        async def close(self):
            self.closed = True

    original = module.DeviceDb
    module.DeviceDb = FakeDeviceDb
    try:
        summary = await heal_test_case_numbers(repos, [case_a, case_b], default_device_id=None)
    finally:
        module.DeviceDb = original

    # A 设备用 A 库的 489999，B 设备用 B 库的 489995——按绑定设备分组取号
    assert [(item.case_id, item.new_number) for item in summary.replacements] == [
        ("TC-CALL-001", "489999"),
        ("TC-CALL-002", "489995"),
    ]
    assert repos.test_case.update.await_count == 2


async def test_sip_registration_flow_with_fxs_interface_heals_to_ip_number():
    """硬规则：FXS 接口但步骤注册 SIP UA 时，已有 FXS 号码（如 485xxx/486xxx）
    必须被替换为 IP 用户(SIP) 号码，不能再作为 SIP UA 使用。"""
    pool = FakePool(
        registrations={
            "485087": {"number": "485087", "fxs_port": 599},
            "485086": {"number": "485086", "fxs_port": 598},
            "489999": {"number": "489999", "fxs_port": None},
            "489995": {"number": "489995", "fxs_port": None},
        },
        candidates=["489999", "489995"],
    )
    case = _case(
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        caller_number="485087",
        callee_number="485086",
        steps={
            "format": "flow-v1",
            "nodes": [
                {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
                {"type": "action", "action": "register", "params": {"extension": "${callee}"}},
            ],
        },
    )

    replacements = await CaseNumberHealer(pool).heal_case(case)

    assert sorted((item.role, item.new_number, item.kind) for item in replacements) == [
        ("callee", "489995", NumberKind.IP_SIP),
        ("caller", "489999", NumberKind.IP_SIP),
    ]
    assert case.caller_number == "489999"
    assert case.callee_number == "489995"
    assert pool.candidate_queries == [(False, 6), (False, 6)]


async def test_documented_fxs_sip_exception_keeps_fxs_number_in_healing():
    pool = FakePool(
        registrations={
            "485087": {"number": "485087", "fxs_port": 599},
            "489999": {"number": "489999", "fxs_port": None},
        },
        candidates=["489999"],
    )
    case = _case(
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.IP_SIP,
        caller_number="485087",
        callee_number="489999",
        parameters={"fxs_sip_exception": "异常测试：FXS 非法注册"},
        steps={
            "format": "flow-v1",
            "nodes": [
                {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
            ],
        },
    )

    assert await CaseNumberHealer(pool).heal_case(case) == []
    assert case.caller_number == "485087"
    assert pool.candidate_queries == []


async def test_heal_sip_ua_case_moves_legacy_ip_numbers_to_dedicated_range():
    """平台 SIP UA 专用号段：6U 用例自愈时旧 489xxx 也应换到 487xxx 并排他分配。"""
    pool = FakePool(
        registrations={
            "489999": {"number": "489999", "fxs_port": None},
            "489995": {"number": "489995", "fxs_port": None},
            "487999": {"number": "487999", "fxs_port": None},
            "487995": {"number": "487995", "fxs_port": None},
        },
        candidates=["489999", "489995", "487999", "487995"],
    )
    case = _case(
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        caller_number="489999",
        callee_number="489995",
        steps={
            "format": "flow-v1",
            "nodes": [
                {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
                {"type": "action", "action": "register", "params": {"extension": "${callee}"}},
            ],
        },
    )

    replacements = await CaseNumberHealer(pool, sip_ua_prefix="487").heal_case(case)

    assert sorted((item.role, item.new_number, item.kind) for item in replacements) == [
        ("callee", "487995", NumberKind.IP_SIP),
        ("caller", "487999", NumberKind.IP_SIP),
    ]
    assert case.caller_number == "487999"
    assert case.callee_number == "487995"
    assert pool.candidate_prefixes == ["487", "487"]
    assert pool.candidate_queries == [(False, 6), (False, 6)]


async def test_heal_skips_numbers_already_used_by_other_cases():
    """每个用例尽量独占号码：其他用例已占用的号码不参与新分配。"""
    pool = FakePool(
        registrations={
            "487999": {"number": "487999", "fxs_port": None},
            "487995": {"number": "487995", "fxs_port": None},
            "487994": {"number": "487994", "fxs_port": None},
            "489995": {"number": "489995", "fxs_port": None},
        },
        candidates=["487999", "487995", "487994"],
    )
    case = _case(
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        caller_number="489999",
        callee_number="489995",
        steps={
            "format": "flow-v1",
            "nodes": [
                {"type": "action", "action": "call", "params": {"from_ua": "${caller}"}},
            ],
        },
    )

    replacements = await CaseNumberHealer(
        pool, sip_ua_prefix="487", global_used={"487999", "487995"}
    ).heal_case(case)

    assert [(item.role, item.new_number) for item in replacements] == [
        ("caller", "487994")
    ]
    assert case.caller_number == "487994"


async def test_heal_test_case_numbers_applies_device_prefix_and_global_used(monkeypatch):
    device = SimpleNamespace(
        id=7, name="IPPBX-6U-198.51.100.6", ip_address="192.0.2.10",
        db_user="u", db_port=3306, description="6U 被测设备",
    )

    class FakeDeviceDb:
        def __init__(self, *, host, port=3306, user="", password="", database="ippbx"):
            self.host = host

        async def get_number_registration(self, number):
            return {"number": number, "fxs_port": None}

        async def list_valid_numbers(self, *, fxs, length, exclude=None, limit=1000, prefix=None):
            self.seen_prefix = prefix
            pool = ["487999", "487995", "487994"]
            if prefix:
                pool = [n for n in pool if n.startswith(prefix)]
            return [n for n in pool if n not in (exclude or set())]

        async def close(self):
            return None

    http_pool = FakeDeviceDb(host="x")
    monkeypatch.setattr("app.services.case_number_healing.DeviceDb", lambda **kw: http_pool)
    monkeypatch.setattr(
        "app.services.device_access.db_params_for_case",
        AsyncMock(return_value={"host": "192.0.2.10", "port": 3306, "user": "u",
                                "password": "p", "db": "ippbx"}),
    )
    case = _case(
        id=1, case_id="TC-CALL-001",
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        caller_number="489999",
        callee_number="489995",
        caller_device_id=7,
        steps={
            "format": "flow-v1",
            "nodes": [
                {"type": "action", "action": "call", "params": {"from_ua": "${caller}"}},
            ],
        },
    )
    repos = MagicMock()
    repos.test_case.update = AsyncMock()
    repos.test_case.list_used_numbers = AsyncMock(return_value={"487999", "489999", "489995"})
    repos.device.get = AsyncMock(return_value=device)
    repos.device.decrypt_credentials = MagicMock(return_value={"db_password": "p"})

    summary = await heal_test_case_numbers(repos, [case], default_device_id=None)

    assert [(item.role, item.new_number) for item in summary.replacements] == [
        ("caller", "487995")
    ]
    assert http_pool.seen_prefix == "487"
    assert repos.test_case.update.await_args.kwargs["caller_number"] == "487995"
