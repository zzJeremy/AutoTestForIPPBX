"""用例号码/字冠自动填充（多设备免手改号码）单元测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import case_number_autofill as autofill

pytestmark = pytest.mark.unit


def _case(case_id=1, *, caller=None, callee=None, caller_interface="IP用户(SIP)",
          callee_interface="IP用户(SIP)", module="基本呼叫", trunk_direction=None,
          caller_device_id=None, protocol="SIP"):
    return SimpleNamespace(
        id=case_id, case_id=f"TC-X-{case_id:03d}", case_name="c",
        caller_number=caller, callee_number=callee,
        caller_interface=caller_interface, callee_interface=callee_interface,
        module=module, trunk_direction=trunk_direction, protocol=protocol,
        caller_device_id=caller_device_id, callee_device_id=None,
    )


def _device():
    return SimpleNamespace(id=7, name="6U", ip_address="192.0.2.10", db_user="voxera", db_port=3306)


def _repos(cases):
    repos = MagicMock()
    repos.test_case.get = AsyncMock(side_effect=lambda cid: cases.get(cid))
    repos.test_case.update = AsyncMock(return_value=None)
    repos.test_case.list_used_numbers = AsyncMock(return_value=set())
    repos.session.commit = AsyncMock()
    return repos


def _patch_pools(monkeypatch, fxs_pool=None, sip_pool=None, prefixes=None):
    """mock 设备访问层（不触真机）"""
    async def fake_numbers(conn_params, *, fxs, length, limit, exclude=None, prefix=None):
        pool = list(sip_pool if fxs is False else (fxs_pool or []))
        if prefix:
            pool = [n for n in pool if str(n).startswith(str(prefix))]
        return pool
    async def fake_prefixes(conn_params):
        return prefixes or []
    monkeypatch.setattr(autofill.device_access, "db_list_valid_numbers", fake_numbers)
    monkeypatch.setattr(autofill.device_access, "db_list_prefixes", fake_prefixes)


async def test_fill_empty_numbers_binds_caller_device(monkeypatch):
    _patch_pools(monkeypatch, sip_pool=["487995", "487994"])
    repos = _repos({1: _case(1)})
    device = _device()

    result = await autofill.auto_fill_case_numbers(repos, device, {}, case_ids=[1])

    assert len(result["filled"]) == 1
    assert result["filled"][0]["changes"]["caller_number"]["after"] == "487995"
    assert result["filled"][0]["changes"]["callee_number"]["after"] == "487994"
    assert result["filled"][0]["changes"]["caller_device_id"]["after"] == 7
    repos.test_case.update.assert_awaited_once()
    repos.session.commit.assert_awaited_once()


async def test_fill_skips_existing_numbers_without_overwrite(monkeypatch):
    _patch_pools(monkeypatch, sip_pool=["487995"])
    repos = _repos({1: _case(1, caller="489001", callee="489002")})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"] == []
    assert result["skipped"] == [{"case_id": 1, "reason": "号码已存在（overwrite=False）"}]
    repos.test_case.update.assert_not_awaited()


async def test_overwrite_refills_for_different_device(monkeypatch):
    """换设备场景：overwrite=True 重新取号并改写设备绑定"""
    _patch_pools(monkeypatch, sip_pool=["487995", "487994"])
    repos = _repos({1: _case(1, caller="489001", callee="489002", caller_device_id=3)})

    result = await autofill.auto_fill_case_numbers(
        repos, _device(), {}, case_ids=[1], overwrite=True
    )

    assert len(result["filled"]) == 1
    assert result["filled"][0]["changes"]["caller_number"]["after"] == "487995"
    assert result["filled"][0]["changes"]["callee_number"]["after"] == "487994"
    assert result["filled"][0]["changes"]["caller_device_id"]["after"] == 7


async def test_trunk_case_callee_uses_outbound_prefix(monkeypatch):
    """中继/路由类用例：被叫 = 出局字冠 + 本机号码"""
    _patch_pools(
        monkeypatch,
        sip_pool=["487995", "487994"],
        prefixes=[{"route_id": 1, "route_name": "出局", "dial_rule": "9xxxxxx", "prefix": "9"}],
    )
    repos = _repos({1: _case(1, module="中继对接", trunk_direction="出局")})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert len(result["filled"]) == 1
    assert result["filled"][0]["prefix"] == "9"
    assert result["filled"][0]["callee_number"].startswith("9")


async def test_trunk_interface_caller_is_skipped(monkeypatch):
    """主叫为中继/外部对端（FXO/E1/SIP中继/无）：不填充本机号码"""
    _patch_pools(monkeypatch, sip_pool=["487995"])
    repos = _repos({1: _case(1, caller_interface="SIP中继")})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"] == []
    assert "中继/外部对端" in result["skipped"][0]["reason"]


async def test_fxs_interface_picks_fxs_pool(monkeypatch):
    _patch_pools(monkeypatch, fxs_pool=["631000", "631001"])
    repos = _repos({1: _case(1, caller_interface="FXS模拟用户", callee_interface="FXS模拟用户")})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"][0]["caller_number"] == "631000"
    assert result["filled"][0]["callee_number"] == "631001"


async def test_enum_interface_objects_are_supported(monkeypatch):
    """真机 ORM 路径：接口是 InterfaceType 枚举对象，不是中文字符串"""
    from app.models.test_case import InterfaceType

    _patch_pools(monkeypatch, fxs_pool=["631000", "631001"])
    repos = _repos({
        1: _case(1, caller_interface=InterfaceType.FXS, callee_interface=InterfaceType.FXS),
    })

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"][0]["caller_number"] == "631000"
    assert result["filled"][0]["callee_number"] == "631001"


async def test_numbers_not_reused_across_cases(monkeypatch):
    """同批次多用例排他分配，不撞号"""
    _patch_pools(monkeypatch, sip_pool=["487995", "487994", "487596", "487597"])
    repos = _repos({1: _case(1), 2: _case(2)})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1, 2])

    callers = [f["caller_number"] for f in result["filled"]]
    assert len(callers) == len(set(callers)) == 2


async def test_missing_device_marks_skipped(monkeypatch):
    repos = _repos({})
    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[99])

    assert result["filled"] == []
    assert result["skipped"][0]["reason"] == "用例不存在"


async def test_used_numbers_do_not_consume_candidate_window(monkeypatch):
    """回归：先 LIMIT 再排除时，窗口内全是用过号码会假性无候选。"""
    numbers = [str(486000 + i) for i in range(201, -1, -1)]
    used = set(numbers[:200])
    initially_used = set(used)
    observed: list[tuple[int, set[str]]] = []

    async def fake_numbers(conn_params, *, fxs, length, limit, exclude=None):
        excluded = set(exclude or set())
        observed.append((limit, excluded))
        return [number for number in numbers if number not in excluded][:limit]

    monkeypatch.setattr(autofill.device_access, "db_list_valid_numbers", fake_numbers)
    repos = _repos({
        1: _case(
            1,
            caller_interface="FXS模拟用户",
            callee_interface="FXS模拟用户",
        )
    })
    repos.test_case.list_used_numbers.return_value = used

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert len(result["filled"]) == 1
    assert result["filled"][0]["caller_number"] == "486001"
    assert result["filled"][0]["callee_number"] == "486000"
    assert observed[0][0] == autofill.MAX_PICK
    assert initially_used <= observed[0][1]


async def test_candidate_window_scales_with_batch_size(monkeypatch):
    """167 条全 FXS 用例需要 334 个候选，不能被固定 200 窗口提前截断（避开保留号段）。"""
    numbers = [str(487000 + i) for i in range(339, -1, -1)]
    cases = {
        case_id: _case(
            case_id,
            caller_interface="FXS模拟用户",
            callee_interface="FXS模拟用户",
        )
        for case_id in range(1, 168)
    }
    limits: list[int] = []

    async def fake_numbers(conn_params, *, fxs, length, limit, exclude=None):
        limits.append(limit)
        excluded = set(exclude or set())
        return [number for number in numbers if number not in excluded][:limit]

    monkeypatch.setattr(autofill.device_access, "db_list_valid_numbers", fake_numbers)

    result = await autofill.auto_fill_case_numbers(
        _repos(cases), _device(), {}, case_ids=list(cases)
    )

    assert len(result["filled"]) == 167
    assert limits == [334]
    allocated = [
        number
        for item in result["filled"]
        for number in (item["caller_number"], item["callee_number"])
    ]
    assert len(allocated) == len(set(allocated)) == 334


async def test_injected_prefix_source_selects_by_protocol_and_target(monkeypatch):
    """权威来源按协议/目标局取字冠，不读取也不回退 route_list 首项。"""
    from app.models.test_case import ProtocolType

    _patch_pools(
        monkeypatch,
        sip_pool=["487995", "487994"],
        prefixes=[{"route_id": 1, "route_name": "其他路由", "dial_rule": "9@", "prefix": "9"}],
    )
    prefix_loader = AsyncMock(return_value=[])
    monkeypatch.setattr(autofill.device_access, "db_list_prefixes", prefix_loader)
    config_rows = [
        {"to": "6局", "signaling": "SIP", "prefix": "48", "direction_code": 2},
        {"to": "6局", "signaling": "NO.1", "prefix": "47", "direction_code": 2},
    ]
    calls = []

    async def prefix_source(*, protocol, target_office):
        calls.append((protocol, target_office))
        return autofill.device_access.select_route_prefix(
            config_rows, protocol=protocol, target_office=target_office
        )

    repos = _repos({1: _case(1, module="中继对接", trunk_direction="出局", protocol=ProtocolType.CHINA1)})
    result = await autofill.auto_fill_case_numbers(
        repos,
        _device(),
        {},
        case_ids=[1],
        prefix_source=prefix_source,
        target_office="6局",
    )

    assert calls == [("中国1号", "6局")]
    assert result["filled"][0]["prefix"] == "47"
    assert result["filled"][0]["callee_number"] == "47487994"
    prefix_loader.assert_not_awaited()


async def test_injected_prefix_source_missing_match_skips_instead_of_first_route(monkeypatch):
    _patch_pools(monkeypatch, sip_pool=["487995", "487994"])
    prefix_loader = AsyncMock(return_value=[{"prefix": "9"}])
    monkeypatch.setattr(autofill.device_access, "db_list_prefixes", prefix_loader)
    prefix_source = AsyncMock(return_value=None)
    repos = _repos({1: _case(1, module="路由呼叫", trunk_direction="出局", protocol="SIP")})

    result = await autofill.auto_fill_case_numbers(
        repos,
        _device(),
        {},
        case_ids=[1],
        prefix_source=prefix_source,
        target_office="未知局",
    )

    assert result["filled"] == []
    assert "未找到协议 SIP / 目标局 未知局 的出局字冠" in result["skipped"][0]["reason"]
    prefix_source.assert_awaited_once_with(protocol="SIP", target_office="未知局")
    prefix_loader.assert_not_awaited()
    repos.test_case.update.assert_not_awaited()


async def test_sip_registration_flow_case_uses_sip_pool_even_if_interface_says_fxs(monkeypatch):
    """硬规则：FXS 接口但步骤把主/被叫注册为 SIP UA 时，必须从 IP 池取号。"""
    _patch_pools(
        monkeypatch,
        fxs_pool=["485087", "485086"],
        sip_pool=["487999", "487995"],
    )
    case = _case(1, caller_interface="FXS模拟用户", callee_interface="FXS模拟用户")
    case.steps = {
        "format": "flow-v1",
        "nodes": [
            {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
            {"type": "action", "action": "register", "params": {"extension": "${callee}"}},
            {
                "type": "action",
                "action": "call",
                "params": {"from_ua": "${caller}", "callee": "${callee}"},
            },
        ],
    }
    case.parameters = {}
    repos = _repos({1: case})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"][0]["caller_number"] == "487999"
    assert result["filled"][0]["callee_number"] == "487995"


async def test_documented_fxs_sip_exception_keeps_fxs_pool(monkeypatch):
    """特殊说明的异常测试用例：显式登记原因才允许继续使用 FXS 号码池。"""
    _patch_pools(
        monkeypatch,
        fxs_pool=["485087", "485086"],
        sip_pool=["487999", "487995"],
    )
    case = _case(1, caller_interface="FXS模拟用户", callee_interface="FXS模拟用户")
    case.steps = {
        "format": "flow-v1",
        "nodes": [
            {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
        ],
    }
    case.parameters = {"fxs_sip_exception": "异常测试：验证 FXS 号码非法注册拦截"}
    repos = _repos({1: case})

    result = await autofill.auto_fill_case_numbers(repos, _device(), {}, case_ids=[1])

    assert result["filled"][0]["caller_number"] == "485087"
    assert result["filled"][0]["callee_number"] == "485086"


@pytest.mark.parametrize(
    ("device_name", "prefix", "pool", "expected"),
    [
        ("IPPBX-6U-198.51.100.6", "487", ["487999", "487995"], ("487999", "487995")),
        ("IPPBX-3U-198.51.100.1", "387", ["387999", "387995"], ("387999", "387995")),
        ("IPPBX-1U-198.51.100.21", "287", ["287999", "287995"], ("287999", "287995")),
    ],
)
async def test_sip_ua_numbers_use_device_model_dedicated_range(
    monkeypatch, device_name, prefix, pool, expected
):
    """6U=487xxx / 3U=387xxx / 1U=287xxx 专用号段按设备型号选择。"""
    calls: list[tuple[bool, str | None]] = []

    async def fake_numbers(conn_params, *, fxs, length, limit, exclude=None, prefix=None):
        calls.append((fxs, prefix))
        return [n for n in pool if not prefix or str(n).startswith(str(prefix))]

    monkeypatch.setattr(autofill.device_access, "db_list_valid_numbers", fake_numbers)
    device = SimpleNamespace(
        id=7, name=device_name, ip_address="192.0.2.10", db_user="voxera", db_port=3306,
        description="",
    )
    repos = _repos({1: _case(1)})

    result = await autofill.auto_fill_case_numbers(repos, device, {}, case_ids=[1])

    assert calls == [(False, prefix)]
    assert result["filled"][0]["caller_number"] == expected[0]
    assert result["filled"][0]["callee_number"] == expected[1]
