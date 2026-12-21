"""测试方案服务单元测试（TestPlanService）

执行投递通过注入替换，不依赖 Celery / 数据库；repos 为 MagicMock 容器。
覆盖：dynamic_filter 白名单校验、case_items 解析（存在性/去重）、resolve 合并规则
（静态优先/动态补充/废弃排除/未激活告警）、run 投递（plan_id/device 透传、空方案拒绝）。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.models.test_case import CaseStatus, Module, Priority
from app.services.test_plan_service import TestPlanService

pytestmark = pytest.mark.unit


def _case(db_id, case_id, module=Module.BASIC_CALL, priority=Priority.P0,
          status=CaseStatus.ACTIVE, name=None):
    return SimpleNamespace(
        id=db_id, case_id=case_id, case_name=name or f"用例{case_id}",
        module=module, priority=priority, status=status,
        caller_number="633001", callee_number="633002",
    )


def _repos(cases_by_id=None, cases_by_case_id=None, devices=None):
    repos = MagicMock()
    repos.test_case.get = AsyncMock(
        side_effect=lambda cid: (cases_by_id or {}).get(cid)
    )
    repos.test_case.get_by_case_id_str = AsyncMock(
        side_effect=lambda cid: (cases_by_case_id or {}).get(cid)
    )
    repos.device.get = AsyncMock(side_effect=lambda did: (devices or {}).get(did))
    repos.test_plan.create = AsyncMock(
        side_effect=lambda **kw: SimpleNamespace(id=7, cases=[], **kw)
    )
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=None)
    repos.test_plan.replace_cases = AsyncMock(side_effect=lambda _pid, items: items)
    repos.test_plan.resolve_dynamic_cases = AsyncMock(return_value=[])
    repos.test_plan.delete_by_plan_id_str = AsyncMock(return_value=True)
    repos.session.commit = AsyncMock()
    repos.session.refresh = AsyncMock()
    return repos


def _service(repos, submit=None):
    return TestPlanService(repos, submit=submit or AsyncMock())


def _plan(cases, dynamic_filter=None, device_id=None, plan_id="TP-TEST-1"):
    """构造带静态用例包的方案（cases: [(seq, case)]）"""
    return SimpleNamespace(
        id=7, plan_id=plan_id, name="回归方案", objective="回归",
        dynamic_filter=dynamic_filter, device_id=device_id,
        status=SimpleNamespace(value="已激活"),
        cases=[SimpleNamespace(seq=seq, id=i, test_case=case, test_case_id=case.id)
               for i, (seq, case) in enumerate(cases)],
    )


# ---------------------------------------------------------------------------
# dynamic_filter 校验
# ---------------------------------------------------------------------------

async def test_dynamic_filter_rejects_unknown_keys():
    with pytest.raises(InvalidInputError, match="未知字段"):
        TestPlanService.validate_dynamic_filter({"nope": []})


async def test_dynamic_filter_rejects_bad_enum_value():
    with pytest.raises(InvalidInputError, match="非法值"):
        TestPlanService.validate_dynamic_filter({"modules": ["不存在的模块"]})


async def test_dynamic_filter_rejects_deprecated_status():
    with pytest.raises(InvalidInputError, match="已废弃"):
        TestPlanService.validate_dynamic_filter({"statuses": ["已废弃"]})


async def test_dynamic_filter_accepts_valid_values():
    result = TestPlanService.validate_dynamic_filter({
        "modules": [Module.BASIC_CALL.value],
        "priorities": [Priority.P0.value],
        "keyword": "呼叫",
    })
    assert result["modules"] == [Module.BASIC_CALL.value]


# ---------------------------------------------------------------------------
# case_items 解析
# ---------------------------------------------------------------------------

async def test_case_items_reject_missing_case():
    repos = _repos()
    with pytest.raises(InvalidInputError, match="不存在"):
        await _service(repos)._resolve_case_items([{"case_id": "TC-NOPE"}])


async def test_case_items_reject_duplicate():
    case = _case(1, "TC-1")
    repos = _repos(cases_by_case_id={"TC-1": case}, cases_by_id={1: case})
    with pytest.raises(InvalidInputError, match="重复提交"):
        await _service(repos)._resolve_case_items([{"case_id": "TC-1"}, {"case_id": "TC-1"}])


async def test_case_items_resolved_with_seq_and_note():
    case_a = _case(1, "TC-1")
    case_b = _case(2, "TC-2")
    repos = _repos(cases_by_id={2: case_b}, cases_by_case_id={"TC-1": case_a})
    items = await _service(repos)._resolve_case_items(
        [{"case_id": "TC-1", "note": "先打基础呼叫"}, {"test_case_id": 2}]
    )
    assert items == [
        {"test_case_id": 1, "seq": 1, "note": "先打基础呼叫"},
        {"test_case_id": 2, "seq": 2, "note": None},
    ]


# ---------------------------------------------------------------------------
# resolve 合并规则
# ---------------------------------------------------------------------------

async def test_resolve_static_only_keeps_seq_order_and_warns_inactive():
    active = _case(1, "TC-1")
    draft = _case(2, "TC-2", status=CaseStatus.DRAFT)
    plan = _plan([(2, active), (1, draft)])
    repos = _repos()
    repos.test_plan.resolve_dynamic_cases = AsyncMock(return_value=[])

    resolution = await _service(repos).resolve(plan)

    # seq 排序：draft(seq=1) 在前
    assert resolution.case_ids == [2, 1]
    assert resolution.static_ids == [2, 1]
    assert resolution.dynamic_ids == []
    assert any("TC-2" in w and "未激活" in w for w in resolution.warnings)
    assert resolution.by_module["基本呼叫"] == 2


async def test_resolve_excludes_deprecated_static_case():
    deprecated = _case(1, "TC-1", status=CaseStatus.DEPRECATED)
    plan = _plan([(1, deprecated)])
    repos = _repos()

    resolution = await _service(repos).resolve(plan)

    assert resolution.case_ids == []
    assert any("已废弃" in w for w in resolution.warnings)
    assert any("解析结果为空" in w for w in resolution.warnings)


async def test_resolve_appends_dynamic_and_excludes_static_duplicates():
    static_case = _case(1, "TC-1")
    dynamic_case_a = _case(2, "TC-D1", module=Module.TRUNK)
    duplicated_dynamic = _case(1, "TC-1")
    plan = _plan([(1, static_case)], dynamic_filter={"modules": ["中继对接"]})
    repos = _repos()
    repos.test_plan.resolve_dynamic_cases = AsyncMock(
        return_value=[dynamic_case_a, duplicated_dynamic]
    )

    resolution = await _service(repos).resolve(plan)

    assert resolution.case_ids == [1, 2]
    assert resolution.dynamic_ids == [2]
    assert resolution.by_module == {"基本呼叫": 1, "中继对接": 1}


async def test_resolve_included_nonexistent_static_link_warns():
    broken_link = SimpleNamespace(seq=1, id=9, test_case=None, test_case_id=999)
    plan = SimpleNamespace(
        id=7, plan_id="TP-X", name="n", objective=None, dynamic_filter=None,
        device_id=None, status=SimpleNamespace(value="已激活"), cases=[broken_link],
    )
    repos = _repos()
    resolution = await _service(repos).resolve(plan)
    assert resolution.case_ids == []
    assert any("不存在" in w for w in resolution.warnings)


# ---------------------------------------------------------------------------
# run 投递
# ---------------------------------------------------------------------------

async def test_run_submits_with_plan_id_and_default_device():
    case = _case(1, "TC-1")
    plan = _plan([(1, case)], device_id=3)
    repos = _repos()
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=plan)
    submit = AsyncMock(return_value=SimpleNamespace(batch_id="EXEC-1", execution_id=42, total_cases=1))

    result = await _service(repos, submit).run("TP-TEST-1", notes=None, triggered_by=None)

    assert result.batch_id == "EXEC-1"
    kw = submit.await_args.kwargs
    assert kw["plan_id"] == "TP-TEST-1"
    assert kw["device_id"] == 3
    assert kw["triggered_by"] == "plan"
    assert "TP-TEST-1" in kw["notes"]
    assert submit.await_args.args == ([1],)


async def test_run_device_override_wins():
    case = _case(1, "TC-1")
    plan = _plan([(1, case)], device_id=3)
    repos = _repos()
    repos.device.get = AsyncMock(return_value=SimpleNamespace(id=5))
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=plan)
    submit = AsyncMock(return_value=SimpleNamespace(batch_id="EXEC-2", execution_id=43, total_cases=1))

    await _service(repos, submit).run("TP-TEST-1", device_id=5)

    assert submit.await_args.kwargs["device_id"] == 5


async def test_run_rejects_empty_resolution():
    plan = _plan([], dynamic_filter={"modules": ["中继对接"]})
    repos = _repos()
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=plan)
    repos.test_plan.resolve_dynamic_cases = AsyncMock(return_value=[])

    with pytest.raises(InvalidInputError, match="解析结果为空"):
        await _service(repos).run("TP-TEST-1")


async def test_run_rejects_unknown_plan():
    repos = _repos()
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=None)
    with pytest.raises(NotFoundError):
        await _service(repos).run("TP-NOPE")


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

async def test_create_generates_plan_id_and_rejects_conflict():
    repos = _repos()
    calls = {"n": 0}

    async def _get_by_plan_id(pid):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # 冲突检查：不存在
        return SimpleNamespace(id=7, plan_id=pid, name="冒烟方案", objective=None,
                               dynamic_filter=None, device_id=None, execution_config=None,
                               status=SimpleNamespace(value="草稿"), designer=None, remark=None,
                               created_at=None, updated_at=None, cases=[])

    repos.test_plan.get_by_plan_id_str = AsyncMock(side_effect=_get_by_plan_id)
    plan = await _service(repos).create({"name": "冒烟方案", "case_items": []})
    assert plan.plan_id.startswith("TP-")
    assert repos.session.commit.await_count == 1

    repos2 = _repos()
    repos2.test_plan.get_by_plan_id_str = AsyncMock(
        return_value=SimpleNamespace(plan_id="TP-EXISTS")
    )
    with pytest.raises(ConflictError, match="已存在"):
        await _service(repos2).create({"name": "x", "plan_id": "TP-EXISTS"})


async def test_create_rejects_unknown_device():
    repos = _repos()
    with pytest.raises(InvalidInputError, match="不存在"):
        await _service(repos).create({"name": "x", "device_id": 999})


async def test_update_empty_payload_rejected():
    repos = _repos()
    with pytest.raises(InvalidInputError):
        await _service(repos).update("TP-1", {})


async def test_set_cases_replaces_and_commits():
    case = _case(1, "TC-1")
    plan = _plan([(1, case)])
    repos = _repos(cases_by_case_id={"TC-1": case}, cases_by_id={1: case})
    repos.test_plan.get_by_plan_id_str = AsyncMock(return_value=plan)
    count = await _service(repos).set_cases("TP-TEST-1", [{"case_id": "TC-1"}])
    assert count == 1
    repos.test_plan.replace_cases.assert_awaited_once()
    assert repos.session.commit.await_count == 1
