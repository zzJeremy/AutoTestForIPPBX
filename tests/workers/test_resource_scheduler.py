"""流式资源调度器 + case_final 唯一终态 + 租约排队/续租 单元测试（T-003）。

依据 docs/design/refactor-case-execution-10x-20261218.md §3.1 / §3.4 / §6.3。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.errors import ResourceBusyError
from app.engine.case_resources import (
    ANALOG_INBOUND_LOCK,
    ANALOG_PORT_PREFIX,
    CAPACITY_LOCK,
    EXTENSION_PREFIX,
    FORWARD_LOCK,
    RIG_EXCLUSIVE_LOCK,
    WEB_LOCK,
    case_resource_plan,
    iter_case_steps,
)
from app.models.test_case import CaseStatus, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks
from app.workers.test_tasks import (
    CASE_FINAL_STEP_INDEX,
    CASE_FINAL_STEP_NAME,
    _filter_done_cases,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 资源键派生（engine.case_resources）
# ---------------------------------------------------------------------------

def _flow_case(case_pk, nodes, *, caller=None, callee=None, status=CaseStatus.ACTIVE,
               concurrent=False, **extra):
    return SimpleNamespace(
        id=case_pk,
        case_id=f"TC-{case_pk}",
        status=status,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=caller,
        callee_number=callee,
        steps={"format": "flow-v1", "nodes": nodes, "edges": [], "assertions": []},
        retry_count=1,
        timeout_sec=60,
        **extra,
    )


def _action(action, **params):
    return {"id": f"n-{action}-{abs(hash(str(params))) % 10000}", "type": "action",
            "action": action, "params": params}


def test_iter_case_steps_supports_structured_and_flow_formats():
    structured = SimpleNamespace(
        steps={"format": "structured-v1", "steps": [
            {"action": "web_sub", "params": {"sub_action": "登录"}},
            {"action": "verify", "params": {}},
        ]}
    )
    assert [a for a, _ in iter_case_steps(structured)] == ["web_sub", "verify"]

    flow_case = _flow_case(1, [_action("call", from_ua="633001"), _action("hangup", ua_id="633001")])
    assert [a for a, _ in iter_case_steps(flow_case)] == ["call", "hangup"]

    spec = SimpleNamespace(steps={
        "format": "case-spec-v2",
        "scenario_id": "sip.basic_call",
        "slots": {},
        "compiled": {"steps": [{"action": "capacity_load", "params": {"codec": "g711a"}}]},
    })
    assert [a for a, _ in iter_case_steps(spec)] == ["capacity_load"]


def test_case_spec_compiled_plugin_actions_keep_capacity_and_web_locks():
    """case-spec-v2 编译快照 action 为插件动作名，仍须派生容量/Web 锁（exec380 回归）。"""
    capacity_spec = SimpleNamespace(steps={
        "format": "case-spec-v2",
        "compiled": {"steps": [
            {"action": "run_capacity_load", "plugin": "SIPp",
             "params": {"codec": "g711a", "ncalls": "100"}},
        ]},
    })
    sipp_spec = SimpleNamespace(steps={
        "format": "case-spec-v2",
        "compiled": {"steps": [
            {"action": "run_scenario", "plugin": "SIPp",
             "params": {"scenario_id": "sip_register"}},
        ]},
    })
    web_spec = SimpleNamespace(steps={
        "format": "case-spec-v2",
        "compiled": {"steps": [
            {"action": "pbx_call_page_method", "plugin": "PBXWeb", "params": {}},
        ]},
    })
    cap_plan = case_resource_plan(capacity_spec)
    sip_plan = case_resource_plan(sipp_spec)
    web_plan = case_resource_plan(web_spec)
    assert CAPACITY_LOCK in cap_plan.locks
    assert CAPACITY_LOCK in sip_plan.locks
    assert WEB_LOCK in web_plan.locks


def test_capacity_case_serializes_on_lock_but_overlaps_others():
    capacity_case = _flow_case(10, [_action("capacity_load", codec="g711a", ncalls=100)])
    sipp_case = _flow_case(11, [_action("sipp", template="register")])
    sip_case = _flow_case(12, [_action("register", ua_id="633001")], caller="633001", callee="633002")

    plan = test_tasks._case_resource_plan(capacity_case)
    assert plan.locks == (CAPACITY_LOCK,)

    assert test_tasks._case_resource_plan(sipp_case).locks == (CAPACITY_LOCK,)
    sip_plan = test_tasks._case_resource_plan(sip_case)
    assert CAPACITY_LOCK not in sip_plan.locks
    assert EXTENSION_PREFIX + "633001" in sip_plan.locks
    assert EXTENSION_PREFIX + "633002" in sip_plan.locks


def test_web_cases_share_device_web_lock():
    web_case = _flow_case(
        20,
        [_action("web_sub", sub_action="查询告警"), _action("web_sub", sub_action="导出")],
    )
    plan = test_tasks._case_resource_plan(web_case)
    assert WEB_LOCK in plan.locks


def test_single_port_analog_uses_shard_port_and_ignores_generic_db_numbers():
    case = _flow_case(
        30,
        [_action("analog_case", scenario="fxs_inbound_answer", port=0, talk_seconds=2)],
        caller="489992", callee="486016",
    )
    plan = case_resource_plan(case, shard_port=3, sharding_enabled=True, shard_count=8)
    assert plan.shard_eligible is True
    assert plan.shard_port == 3
    assert plan.analog_port == 3
    assert plan.locks == (f"{ANALOG_PORT_PREFIX}3",)
    # 通用 DB 号码不参与锁键（否则 71 条模拟线路会被 489992/486016 全串行化）
    assert EXTENSION_PREFIX + "489992" not in plan.locks
    assert EXTENSION_PREFIX + "486016" not in plan.locks

    # 分片关闭：按声明端口加锁且不可轮转
    disabled = case_resource_plan(case, shard_port=3, sharding_enabled=False, shard_count=8)
    assert disabled.shard_eligible is False
    assert disabled.shard_port is None
    assert disabled.locks == (f"{ANALOG_PORT_PREFIX}0",)


def test_outbound_dial_locks_lower_ports_prefix_for_shard_port():
    case = _flow_case(
        36,
        [_action("analog_case", scenario="fxs_outbound_dial", port=0)],
    )
    plan = case_resource_plan(case, shard_port=3, sharding_enabled=True)
    # occupy_below 类出局场景固定 port0 串行，不再轮转高位口
    assert plan.shard_eligible is False
    assert plan.shard_port is None
    assert plan.analog_port == 0
    assert plan.locks == (f"{ANALOG_PORT_PREFIX}0",)
    plan0 = case_resource_plan(case, shard_port=0, sharding_enabled=True)
    assert plan0.locks == (f"{ANALOG_PORT_PREFIX}0",)


def test_sharded_analog_cases_on_distinct_ports_do_not_conflict():
    case_a = _flow_case(31, [_action("analog_case", scenario="fxs_inbound_answer", port=0)])
    case_b = _flow_case(32, [_action("analog_case", scenario="fxs_inbound_answer", port=0)])
    plan_a = case_resource_plan(case_a, shard_port=0, sharding_enabled=True)
    plan_b = case_resource_plan(case_b, shard_port=1, sharding_enabled=True)
    assert set(plan_a.locks).isdisjoint(plan_b.locks)


def test_ip_to_fxs_blocks_on_shared_ip_caller_extension():
    case = _flow_case(
        33,
        [_action("analog_case", scenario="ip_to_fxs", port=0)],
    )
    plan = case_resource_plan(case, shard_port=2, sharding_enabled=True)
    assert f"{ANALOG_PORT_PREFIX}2" in plan.locks
    assert f"{EXTENSION_PREFIX}489999" in plan.locks


def test_call_forward_locks_lane_ports_and_lane_numbers():
    # case id 31 -> lane 1（5 条车道，case_id % 5；每车道一对物理口）
    case = _flow_case(31, [_action(
        "analog_case", scenario="call_forward",
        subject_kind="ip", mode="unconditional", target_kind="fxs", port=0,
    )])
    plan = case_resource_plan(case, shard_port=4, sharding_enabled=True)
    assert "device:forward-lane:1" in plan.locks
    assert f"{ANALOG_PORT_PREFIX}2" in plan.locks
    assert f"{ANALOG_PORT_PREFIX}3" in plan.locks
    assert f"{EXTENSION_PREFIX}489906" in plan.locks   # lane1 caller
    assert f"{EXTENSION_PREFIX}489907" in plan.locks   # lane1 occupy
    assert f"{EXTENSION_PREFIX}489904" in plan.locks   # lane1 subject ip
    assert f"{EXTENSION_PREFIX}486019" in plan.locks   # lane1 target fxs port3
    assert plan.shard_eligible is False
    assert plan.shard_port is None
    assert plan.metadata["lane"] == 1


def test_call_forward_lanes_different_case_ids_use_disjoint_resources():
    plans = {
        pk: case_resource_plan(_flow_case(pk, [_action(
            "analog_case", scenario="call_forward",
            subject_kind="ip", mode="unconditional", target_kind="pri", port=0,
        )]))
        for pk in (30, 31, 32, 33, 34)
    }
    assert len({plan.metadata["lane"] for plan in plans.values()}) == 5
    all_locks = [set(plan.locks) for plan in plans.values()]
    for i in range(5):
        for j in range(i + 1, 5):
            assert all_locks[i].isdisjoint(all_locks[j])


def test_call_forward_trunk_target_uses_lane_peergw_number_not_global_trunk_lock():
    # case id 37 -> lane 2；target pri 绑定 lane2 的 PEERGW 被叫 6801603
    case = _flow_case(37, [_action(
        "analog_case", scenario="call_forward",
        subject_kind="fxs", mode="busy", target_kind="pri", port=0,
    )])
    plan = case_resource_plan(case, sharding_enabled=True)
    assert "device:analog-trunk" not in plan.locks
    assert f"{EXTENSION_PREFIX}6801603" in plan.locks
    assert f"{ANALOG_PORT_PREFIX}4" in plan.locks
    assert f"{ANALOG_PORT_PREFIX}5" in plan.locks


@pytest.mark.parametrize("scenario", ["concurrent_talk", "precheck"])
def test_global_port_scenarios_lock_all_ports(scenario):
    case = _flow_case(40, [_action("analog_case", scenario=scenario, port=0, ports=[0, 1])])
    plan = case_resource_plan(case, shard_port=5, sharding_enabled=True, shard_count=8)
    for port in range(10):
        assert f"{ANALOG_PORT_PREFIX}{port}" in plan.locks
    assert plan.shard_eligible is False


def test_trunk_and_pri_in_use_port_shards_with_lane_numbers():
    pri_case = _flow_case(40, [_action("analog_case", scenario="pri_in", port=0)])
    pri_plan = case_resource_plan(pri_case, shard_port=6, sharding_enabled=True)
    assert pri_plan.shard_eligible is True
    assert f"{ANALOG_PORT_PREFIX}6" in pri_plan.locks
    assert f"{EXTENSION_PREFIX}6801202" in pri_plan.locks  # case 40 % 2 == 0
    assert ANALOG_INBOUND_LOCK in pri_plan.locks
    # 不同 lane 的 pri_in 也必须串行：并发入局会触发先一路来话应答后立即 BYE。
    other_pri = _flow_case(41, [_action("analog_case", scenario="pri_in", port=0)])
    other_plan = case_resource_plan(other_pri, shard_port=7, sharding_enabled=True)
    assert ANALOG_INBOUND_LOCK in other_plan.locks

    trunk_case = _flow_case(41, [_action(
        "analog_case", scenario="trunk_outbound", port=0, trunk="tup_out",
    )])
    trunk_plan = case_resource_plan(trunk_case, shard_port=7, sharding_enabled=True)
    # occupy_below 类出局场景固定 port0 串行，不再分片到高位口
    assert trunk_plan.shard_eligible is False
    assert trunk_plan.analog_port == 0
    assert f"{ANALOG_PORT_PREFIX}0" in trunk_plan.locks
    assert f"{ANALOG_PORT_PREFIX}7" not in trunk_plan.locks
    assert f"{EXTENSION_PREFIX}6801607" in trunk_plan.locks  # case 41 % 2 == 1


def test_portless_evidence_scenarios_do_not_hold_physical_ports_or_global_locks():
    for idx, scenario in enumerate(("tandem", "ip_pri_out", "sip_in_ip"), start=50):
        case = _flow_case(idx, [_action("analog_case", scenario=scenario, port=0)])
        plan = case_resource_plan(case, shard_port=6, sharding_enabled=True)
        assert not any(lock.startswith(ANALOG_PORT_PREFIX) for lock in plan.locks)
        assert plan.shard_eligible is False
        assert "device:analog-trunk" not in plan.locks
        assert "device:forward" not in plan.locks


def test_unknown_scenario_and_explicit_ports_are_conservative():
    unknown = _flow_case(41, [_action("analog_case", scenario="mystery", port=1)])
    plan = case_resource_plan(unknown)
    for port in range(10):
        assert f"{ANALOG_PORT_PREFIX}{port}" in plan.locks

    multi = _flow_case(42, [_action("analog_case", scenario="fxs_inbound_answer", port=0, ports=[0, 2])])
    plan = case_resource_plan(multi, shard_port=1, sharding_enabled=True)
    for port in range(10):
        assert f"{ANALOG_PORT_PREFIX}{port}" in plan.locks
    assert plan.shard_eligible is False


def test_resource_action_sets_derive_from_action_registry():
    from app.engine import case_resources as cr
    from app.engine.actions import ACTION_SPECS

    assert {"capacity", "capacity_load", "sipp"} <= cr.CAPACITY_ACTIONS
    assert all(ACTION_SPECS[name].plugin == "SIPp" for name in cr.CAPACITY_ACTIONS)
    assert {"web", "web_sub"} <= cr.WEB_ACTIONS
    assert all(
        ACTION_SPECS[name].plugin in {"WebPage", "PBXWeb"} for name in cr.WEB_ACTIONS
    )
    assert cr.ANALOG_CASE_ACTION in ACTION_SPECS


def test_flow_resource_plan_extracts_extensions_from_step_params():
    case = _flow_case(
        43,
        [_action("register", ua_id="633100"), _action("call", from_ua="633100", callee="633200")],
    )
    plan = case_resource_plan(case, sharding_enabled=False)
    assert plan.locks == (
        "device:sip-call:3",
        f"{EXTENSION_PREFIX}633100",
        f"{EXTENSION_PREFIX}633200",
    )


def test_sip_call_cases_share_eight_shard_locks():
    plans = [
        case_resource_plan(_flow_case(pk, [_action("call", from_ua="633100")]))
        for pk in range(100, 108)
    ]
    shard_locks = [
        next(lock for lock in plan.locks if lock.startswith("device:sip-call:"))
        for plan in plans
    ]
    assert len(set(shard_locks)) == 8
    # 相同 id 模 8 的用例共享分片锁，限制并发呼叫做法（PJSIP ioqueue 64 句柄）
    same = case_resource_plan(_flow_case(108, [_action("call", from_ua="633100")]))
    assert [lock for lock in same.locks if lock.startswith("device:sip-call:")] == [
        "device:sip-call:4"
    ]


# ---------------------------------------------------------------------------
# done-set 过滤
# ---------------------------------------------------------------------------

def test_filter_done_cases_skips_finalized_cases_and_keeps_half_done():
    canonical = [101, 102, 103, 104]
    # 仅 case_final 终态算完成；没有终态行（半截/重试中）必须重跑
    assert _filter_done_cases(canonical, {102: "passed"}) == [101, 103, 104]
    assert _filter_done_cases(canonical, {102}) == [101, 103, 104]
    assert _filter_done_cases(canonical, {"case_final": {102, 104}}) == [101, 103]
    assert _filter_done_cases(canonical, {}) == canonical
    # 结果保持 canonical 顺序
    assert _filter_done_cases([3, 1, 2], {1: "passed"}) == [3, 2]


def test_filter_done_cases_accepts_plan_mapping_shape():
    # Plan §4.2 示例形态：{label: {case_id, ...}} 同样按 id 过滤
    assert _filter_done_cases([101, 102, 103], {"case_final": {102}}) == [101, 103]


async def test_list_case_finals_repository_filters_only_case_final_marker():
    from app.repositories.test_result_repo import TestResultRepository

    session = MagicMock()
    result = MagicMock()
    result.all = MagicMock(return_value=[(101, ResultStatus.PASSED), (102, ResultStatus.FAILED)])
    session.execute = AsyncMock(return_value=result)
    repo = TestResultRepository(session)

    finals = await repo.list_case_finals(374)

    assert finals == [(101, ResultStatus.PASSED), (102, ResultStatus.FAILED)]
    stmt = session.execute.await_args.args[0]
    compiled = stmt.compile()
    sql = str(compiled)
    assert "test_results.execution_id" in sql
    assert "test_results.step_name" in sql
    assert "test_results.step_index" in sql
    assert "case_final" in compiled.params.values()
    assert -1 in compiled.params.values()


# ---------------------------------------------------------------------------
# 流式调度端到端（全 mock）
# ---------------------------------------------------------------------------

class _FakeContext:
    instances: list["_FakeContext"] = []

    def __init__(self, execution, repos, device_config=None):
        self.execution = execution
        self.repos = repos
        self.device_config = device_config if device_config is not None else {}
        self.add_result = AsyncMock()
        _FakeContext.instances.append(self)


def _streaming_settings(**overrides):
    base = dict(
        execute_only_active_cases=True,
        max_concurrent_tests=4,
        resource_scheduling_enabled=True,
        analog_shared_rig=True,
        analog_port_sharding=False,
        analog_shard_port_count=8,
        case_number_self_healing=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _install_streaming(
    monkeypatch,
    cases: dict,
    *,
    settings=None,
    finals=None,
    execute=None,
    device_configs=None,
    sip_plugin=SimpleNamespace(begin_case=MagicMock(), teardown_case=AsyncMock()),
    last_step_index=0,
):
    """安装流式调度路径所需的全部 mock；返回环境对象。"""
    _FakeContext.instances = []
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    execution = SimpleNamespace(
        id=1,
        batch_id="B-1",
        last_step_index=last_step_index,
        status=ExecutionStatus.RUNNING,
        test_case_ids=None,
        device_config=None,
        passed_count=last_step_index, failed_count=0, error_count=0, skipped_count=0,
        inconclusive_count=0,
        total_cases=len(cases),
        notes=None,
    )
    repos = MagicMock()
    repos.session = session
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.mark_running = AsyncMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_execution.mark_completed = AsyncMock()
    repos.test_case.get = AsyncMock(side_effect=lambda pk: cases.get(pk))
    repos.test_result.list_case_finals = AsyncMock(return_value=list(finals or []))
    repos.test_result.create = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
    device = SimpleNamespace(
        id=7, name="PBX-1", device_type="ippbx", ip_address="192.0.2.10",
        port=5060, sip_user="1001", sip_extension="1001",
        web_url="http://pbx", web_user="admin",
    )
    repos.device.get = AsyncMock(return_value=device)
    repos.device.list = AsyncMock(return_value=([device], 1))
    repos.device.decrypt_credentials = MagicMock(return_value={"sip_password": None, "web_password": None})

    acquired = []

    def _acquire(resource_type, resource_id, exec_id, ttl):
        token = f"lease-{len(acquired) + 1}"
        acquired.append((resource_type, resource_id, exec_id, ttl, token))
        return SimpleNamespace(token=token)

    repos.resource_lease.acquire = AsyncMock(side_effect=_acquire)
    repos.resource_lease.release = AsyncMock(return_value=True)
    repos.resource_lease.renew = AsyncMock(side_effect=lambda token, ttl: SimpleNamespace(token=token))

    registry = MagicMock(setup_all=AsyncMock(), teardown_all=AsyncMock())
    registry.get = MagicMock(return_value=sip_plugin)

    default_status = {}

    async def _default_execute(tc, ctx, device_config=None):
        return SimpleNamespace(status=default_status.get(tc.id, ResultStatus.PASSED), error_message=None)

    executor = MagicMock()
    executor.execute_test_case = AsyncMock(side_effect=execute or _default_execute)

    bus = MagicMock(publish=AsyncMock(), _redis=None)
    settings = settings or _streaming_settings()
    case_sessions: list = []
    case_repos: list = []

    async def _get_case_session():
        case_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
        case_sessions.append(case_session)
        return case_session

    def _repositories(db_session):
        if db_session is session:
            return repos
        child = MagicMock()
        child.session = db_session
        child.test_execution.get = AsyncMock(return_value=execution)
        case_repos.append(child)
        return child

    async def _fake_resolve(repos_arg, test_cases, default_cfg, ctx, exec_id):
        if device_configs is not None:
            return list(test_cases), dict(device_configs), 0
        out = {}
        for tc in test_cases:
            out[tc.id] = {"nested": {"x": 1}}
        return list(test_cases), out, 0

    cleanup_shared = AsyncMock()
    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_case_session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(side_effect=_repositories))
    monkeypatch.setattr(test_tasks, "_resolve_case_device_configs", _fake_resolve)
    monkeypatch.setattr("app.engine.plugin_registry.get_plugin_registry", lambda: registry)
    monkeypatch.setattr("app.engine.executor.TestExecutor", MagicMock(return_value=executor))
    monkeypatch.setattr("app.engine.executor.TestContext", _FakeContext)
    monkeypatch.setattr("app.engine.preflight.run_batch_preflight", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "app.engine.preflight.summarize_batch_preflight", MagicMock(return_value={})
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.events.event_bus.get_event_bus", lambda: bus)
    monkeypatch.setattr(
        "app.engine.builtin_actions.cleanup_shared_rigs", cleanup_shared, raising=False
    )
    return SimpleNamespace(
        repos=repos, session=session, execution=execution, executor=executor,
        registry=registry, bus=bus, settings=settings, acquired=acquired,
        case_sessions=case_sessions, case_repos=case_repos,
        cleanup_shared=cleanup_shared, sip_plugin=sip_plugin,
        main_context=lambda: _FakeContext.instances[0],
        case_contexts=lambda: _FakeContext.instances[1:],
    )


def _stream_case(pk, *, caller=None, callee=None, status=CaseStatus.ACTIVE, concurrent=False,
                 steps=None, case_id=None):
    return SimpleNamespace(
        id=pk,
        case_id=case_id or f"TC-{pk}",
        status=status,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=caller,
        callee_number=callee,
        steps=steps,
        retry_count=1,
        timeout_sec=60,
    )


def _final_rows(context):
    return [
        c.kwargs for c in context.add_result.await_args_list
        if c.kwargs.get("step_name") == CASE_FINAL_STEP_NAME
    ]


def _completed_kwargs(repos):
    call = repos.test_execution.mark_completed.await_args
    return call.args[1], call.kwargs


async def test_streaming_runs_conflicting_free_cases_concurrently_with_isolated_context(monkeypatch):
    cases = {
        1: _stream_case(1, case_id="TC-SIP-1", caller="633001", callee="633002",
                        steps={"format": "structured-v1", "steps": [
                            {"action": "call", "params": {"from_ua": "633001", "callee": "633002"}}]}),
        2: _stream_case(2, case_id="TC-SIP-2", caller="633003", callee="633004",
                        steps={"format": "structured-v1", "steps": [
                            {"action": "call", "params": {"from_ua": "633003", "callee": "633004"}}]}),
    }
    env = _install_streaming(monkeypatch, cases, settings=_streaming_settings(max_concurrent_tests=2))
    started = set()
    both_started = asyncio.Event()
    seen_configs = []
    from app.services.evidence_pool import get_batch_pool

    async def execute(tc, ctx, device_config=None):
        started.add(tc.id)
        # 流式调度任务继承批次证据采集池（CDR/告警/DeviceDb 复用）
        assert get_batch_pool() is not None
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        # executor 写入 expected_*/rtp_stats：确认 device_config 深拷贝互不共享
        device_config["nested"]["x"] = tc.id
        device_config["case_marker"] = tc.id
        seen_configs.append(device_config)
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    assert get_batch_pool() is None  # 套件结束统一关闭批次池
    assert len(started) == 2  # 两个用例真正重叠执行，不再有顺序/并发两阶段屏障
    assert result["status"] == "passed" and result["passed"] == 2
    # 每个用例独立 session/context 且已提交关闭；device_config 为深拷贝
    assert len(env.case_sessions) == 2
    assert all(s.commit.await_count == 1 for s in env.case_sessions)
    assert all(s.close.await_count == 1 for s in env.case_sessions)
    ctx_by_case = {ctx.device_config["case_marker"]: ctx for ctx in env.case_contexts()}
    assert set(ctx_by_case) == {1, 2}
    assert ctx_by_case[1].device_config is not ctx_by_case[2].device_config
    assert ctx_by_case[1].device_config["nested"]["x"] == 1
    assert ctx_by_case[2].device_config["nested"]["x"] == 2
    assert len({id(cfg) for cfg in seen_configs}) == 2
    assert env.repos.test_execution.update_checkpoint.await_count == 2
    main = env.main_context()
    finals = _final_rows(main)
    assert [(r["test_case_id"], r["status"]) for r in finals] == [
        (1, ResultStatus.PASSED), (2, ResultStatus.PASSED),
    ]
    assert all(r["step_index"] == CASE_FINAL_STEP_INDEX for r in finals)
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.PASSED
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 0, "skipped": 0}
    env.cleanup_shared.assert_awaited_once()
    assert env.sip_plugin.teardown_case.await_count == 2


async def test_streaming_serializes_capacity_cases_but_overlaps_sip_case(monkeypatch):
    cap_steps = {"format": "structured-v1", "steps": [
        {"action": "capacity_load", "params": {"codec": "g711a", "ncalls": 100}},
    ]}
    sip_steps = {"format": "structured-v1", "steps": [
        {"action": "register", "params": {"ua_id": "633010"}},
    ]}
    cases = {
        1: _stream_case(1, steps=cap_steps),
        2: _stream_case(2, steps=cap_steps),
        3: _stream_case(3, steps=sip_steps),
    }
    env = _install_streaming(
        monkeypatch, cases,
        settings=_streaming_settings(max_concurrent_tests=4),
    )
    active: dict[str, int] = {"n": 0}
    max_active = 0
    cap_active = 0
    cap_overlap = False
    sip_started_while_cap = False
    gate = asyncio.Event()

    async def execute(tc, ctx, device_config=None):
        nonlocal max_active, cap_active, cap_overlap, sip_started_while_cap
        active["n"] += 1
        max_active = max(max_active, active["n"])
        if tc.id in (1, 2):
            cap_active += 1
            if cap_active > 1:
                cap_overlap = True
            if tc.id == 1:
                await gate.wait()
            else:
                gate.set()
        else:
            if cap_active >= 1:
                sip_started_while_cap = True
            gate.set()
        await asyncio.sleep(0.02)
        active["n"] -= 1
        if tc.id in (1, 2):
            cap_active -= 1
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert result["passed"] == 3
    assert cap_overlap is False, "两条容量用例必须被 device:capacity 锁串行"
    assert sip_started_while_cap is True, "SIP 用例不得被容量锁阻塞"
    assert max_active >= 2
    starts = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert set(starts) == {1, 2, 3}
    env.cleanup_shared.assert_awaited_once()


async def test_streaming_same_port_analog_cases_serialize_and_sharded_cases_overlap(monkeypatch):
    steps = {"format": "structured-v1", "steps": [
        {"action": "analog_case", "params": {"scenario": "fxs_inbound_answer", "port": 0}},
    ]}
    cases = {i: _stream_case(i, steps=steps) for i in (1, 2, 3)}

    # 分片关闭（声明端口都=0）：同端口串行
    env = _install_streaming(
        monkeypatch, cases,
        settings=_streaming_settings(max_concurrent_tests=4, analog_port_sharding=False,
                                     analog_shared_rig=False),
    )
    active = 0
    max_active = 0

    async def execute(tc, ctx, device_config=None):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])
    assert result["passed"] == 3
    assert max_active == 1, "同端口模拟线路不得并发（每端口互斥锁）"

    # 共享 rig + 分片开启：3 条轮转到 0/1/2 端口可并行
    _FakeContext.instances = []
    env2 = _install_streaming(
        monkeypatch, cases,
        settings=_streaming_settings(max_concurrent_tests=4, analog_port_sharding=True,
                                     analog_shared_rig=True, analog_shard_port_count=8),
    )
    active2 = 0
    max_active2 = 0
    seen_ports = []
    from app.engine import builtin_actions

    if not hasattr(builtin_actions, "CURRENT_ANALOG_PORT"):
        pytest.skip("CURRENT_ANALOG_PORT 由 Phase 2 shared rig 实现提供")

    async def execute2(tc, ctx, device_config=None):
        nonlocal active2, max_active2
        active2 += 1
        max_active2 = max(max_active2, active2)
        seen_ports.append((tc.id, builtin_actions.CURRENT_ANALOG_PORT.get()))
        await asyncio.sleep(0.05)
        active2 -= 1
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env2.executor.execute_test_case.side_effect = execute2
    result2 = await test_tasks._execute_test_suite_async(1, [1, 2, 3])
    assert result2["passed"] == 3
    assert max_active2 >= 2, "不同分片端口的单口模拟线路应能并行"
    # FWD 车道保留 0..5；非 FWD 分片端口池为 6..9
    assert sorted(port for _, port in seen_ports) == [0, 1, 2]
    # ContextVar 必须在任务结束时 reset，避免泄漏到下一个任务
    assert builtin_actions.CURRENT_ANALOG_PORT.get() is None


async def test_streaming_persists_case_final_and_error_isolation(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2), 3: _stream_case(3)}

    async def execute(tc, ctx, device_config=None):
        if tc.id == 2:
            raise RuntimeError("boom")
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env = _install_streaming(monkeypatch, cases, execute=execute)
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert result["passed"] == 2 and result["errors"] == 1
    main = env.main_context()
    finals = {r["test_case_id"]: r for r in _final_rows(main)}
    assert finals[1]["status"] == ResultStatus.PASSED
    assert finals[2]["status"] == ResultStatus.ERROR
    assert finals[3]["status"] == ResultStatus.PASSED
    error_rows = [
        c.kwargs for c in main.add_result.await_args_list
        if c.kwargs.get("step_name") == "case_error"
    ]
    assert len(error_rows) == 1 and error_rows[0]["test_case_id"] == 2
    assert "RuntimeError: boom" in error_rows[0]["error_message"]
    # 用例级回滚只发生在用例自己的 session
    rollbacks = sum(s.rollback.await_count for s in env.case_sessions)
    assert rollbacks == 1
    assert env.session.rollback.await_count == 0
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 1, "skipped": 0}


async def test_streaming_case_final_mirrors_test_error_timeout_status(monkeypatch):
    """test_error/timeout 终态同样落到 case_final，恢复时按 ERROR 计数且不重跑。"""
    cases = {1: _stream_case(1), 2: _stream_case(2)}

    async def execute(tc, ctx, device_config=None):
        if tc.id == 1:
            return SimpleNamespace(status=ResultStatus.TIMEOUT, error_message="timeout 60s")
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env = _install_streaming(monkeypatch, cases, execute=execute)
    result = await test_tasks._execute_test_suite_async(1, [1, 2])
    main = env.main_context()
    finals = {r["test_case_id"]: r for r in _final_rows(main)}
    assert finals[1]["status"] == ResultStatus.TIMEOUT
    assert finals[2]["status"] == ResultStatus.PASSED
    # timeout 与 error 同口径计入 errors
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 1, "failed": 0, "error_count": 1, "skipped": 0}
    assert result["errors"] == 1

    # 恢复：case_final(timeout) 已存在 → 不重跑，counts 重建为 errors=1 + passed=1
    _FakeContext.instances = []
    env2 = _install_streaming(
        monkeypatch, cases,
        finals=[(1, ResultStatus.TIMEOUT), (2, ResultStatus.PASSED)],
    )
    result2 = await test_tasks._execute_test_suite_async(1, [1, 2])
    env2.executor.execute_test_case.assert_not_awaited()
    status2, kwargs2 = _completed_kwargs(env2.repos)
    assert status2 == ExecutionStatus.FAILED
    assert kwargs2 == {"passed": 1, "failed": 0, "error_count": 1, "skipped": 0}
    assert result2["errors"] == 1


async def test_streaming_records_case_final_for_missing_and_inactive(monkeypatch):
    cases = {
        1: _stream_case(1, status=CaseStatus.ACTIVE),
        2: _stream_case(2, status=CaseStatus.DRAFT),
        # 3 缺失
        4: _stream_case(4, status=CaseStatus.ACTIVE),
    }
    env = _install_streaming(monkeypatch, cases)
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3, 4])

    executed = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert executed == [1, 4]
    main = env.main_context()
    finals = _final_rows(main)
    by_case = {r["test_case_id"]: r for r in finals}
    assert set(by_case) == {1, 2, 3, 4}
    assert by_case[3]["status"] == ResultStatus.ERROR
    assert by_case[2]["status"] == ResultStatus.SKIPPED
    # 缺失/未激活用例的旧语义结果行仍保留
    step_names = [c.kwargs.get("step_name") for c in main.add_result.await_args_list]
    assert "case_not_active" in step_names
    # 断点覆盖全部 4 条（按 canonical 顺序推进）
    checkpoint_calls = [
        c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list
    ]
    assert checkpoint_calls == [1, 2, 3, 4]
    status, kwargs = _completed_kwargs(env.repos)
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 1, "skipped": 1}
    assert status == ExecutionStatus.FAILED
    assert result["total"] == 4


async def test_streaming_resume_uses_case_final_done_set_and_rebuilds_counts(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2), 3: _stream_case(3)}
    finals = [(1, ResultStatus.PASSED)]
    env = _install_streaming(
        monkeypatch, cases, finals=finals,
        settings=_streaming_settings(max_concurrent_tests=2),
    )
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    executed = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert executed == [2, 3]
    # checkpoint 从已完成数量 1 开始继续：2 → 3
    calls = [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list]
    assert calls == [2, 3]
    main = env.main_context()
    assert {r["test_case_id"] for r in _final_rows(main)} == {2, 3}
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.PASSED
    assert kwargs == {"passed": 3, "failed": 0, "error_count": 0, "skipped": 0}
    assert result["passed"] == 3 and result["total"] == 3


async def test_streaming_resume_all_done_finalizes_without_executing(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2)}
    finals = [(1, ResultStatus.PASSED), (2, ResultStatus.FAILED)]
    env = _install_streaming(monkeypatch, cases, finals=finals)

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    env.executor.execute_test_case.assert_not_awaited()
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 1, "failed": 1, "error_count": 0, "skipped": 0}
    assert result["status"] == "failed"


async def test_retry_interrupted_case_without_case_final_reruns(monkeypatch):
    """retry_count=2：首 attempt 写 test_complete(FAILED) 后中断（无 case_final）→ 必须重跑。"""
    case = _stream_case(1)
    case.retry_count = 2
    cases = {1: case}
    # 恢复时仅有 test_complete 行、没有 case_final：list_case_finals 为空 → 重新执行
    env = _install_streaming(monkeypatch, cases, finals=[])
    attempts = []

    async def execute(tc, ctx, device_config=None):
        attempts.append(tc.id)
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute
    result = await test_tasks._execute_test_suite_async(1, [1])
    assert attempts == [1]
    assert result["status"] == "passed"
    assert _final_rows(env.main_context())[0]["status"] == ResultStatus.PASSED


async def test_legacy_batch_without_case_final_uses_old_resume_slice(monkeypatch):
    """旧批次（无 case_final 且有 last_step_index>0）继续走旧指数切片。"""
    cases = {1: _stream_case(1), 2: _stream_case(2), 3: _stream_case(3)}
    env = _install_streaming(
        monkeypatch, cases, finals=[],
        settings=_streaming_settings(execute_only_active_cases=True, max_concurrent_tests=2),
        last_step_index=1,
    )
    # 旧批次恢复：scheduled_mode 应为 False（走 _resume_point）→ 只跑 2,3
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])
    executed = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert executed == [2, 3]
    assert result["passed"] == 3


async def test_streaming_cancel_marks_pending_cancelled_with_case_final(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2), 3: _stream_case(3)}
    env = _install_streaming(
        monkeypatch, cases, settings=_streaming_settings(max_concurrent_tests=1),
    )
    # 同资源键强制串行：三条都占 same port（分片关闭）
    analog_steps = {"format": "structured-v1", "steps": [
        {"action": "analog_case", "params": {"scenario": "fxs_inbound_answer", "port": 0}},
    ]}
    for case in cases.values():
        case.steps = analog_steps
    running = env.repos.test_execution.get.return_value

    async def execute(tc, ctx, device_config=None):
        if tc.id == 1:
            running.status = ExecutionStatus.CANCELLED
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [1]
    main = env.main_context()
    finals = {r["test_case_id"]: r["status"] for r in _final_rows(main)}
    assert finals == {1: ResultStatus.PASSED, 2: ResultStatus.SKIPPED, 3: ResultStatus.SKIPPED}
    cancelled_rows = [
        c.kwargs for c in main.add_result.await_args_list
        if c.kwargs.get("step_name") == "execution_cancelled"
    ]
    assert [r["test_case_id"] for r in cancelled_rows] == [2, 3]
    assert result["status"] == "cancelled"
    status, kwargs = _completed_kwargs(env.repos)
    assert status == ExecutionStatus.CANCELLED
    assert kwargs["skipped"] == 2 and kwargs["passed"] == 1


async def test_streaming_pause_stops_launching_and_leaves_pending_unfinalized(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2), 3: _stream_case(3)}
    env = _install_streaming(
        monkeypatch, cases, settings=_streaming_settings(max_concurrent_tests=1),
    )
    analog_steps = {"format": "structured-v1", "steps": [
        {"action": "analog_case", "params": {"scenario": "fxs_inbound_answer", "port": 0}},
    ]}
    for case in cases.values():
        case.steps = analog_steps
    running = env.repos.test_execution.get.return_value

    async def execute(tc, ctx, device_config=None):
        if tc.id == 1:
            running.status = ExecutionStatus.PAUSED
        return SimpleNamespace(status=ResultStatus.PASSED, error_message=None)

    env.executor.execute_test_case.side_effect = execute
    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [1]
    assert result["status"] == "paused"
    assert result["passed"] == 1
    main = env.main_context()
    # 只有已完成的用例有 case_final；pending 不写跳过、不推进断点（恢复时会重跑）
    assert {r["test_case_id"] for r in _final_rows(main)} == {1}
    env.repos.test_execution.mark_completed.assert_not_awaited()
    calls = [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list]
    assert calls == [1]


# ---------------------------------------------------------------------------
# 资源租约：冲突排队等待 + 续租
# ---------------------------------------------------------------------------

async def test_acquire_leases_waiting_retries_until_free():
    repos = MagicMock()
    repos.session = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    repos.resource_lease.acquire = AsyncMock(side_effect=[
        ResourceBusyError("busy-1"),
        ResourceBusyError("busy-2"),
        SimpleNamespace(token="lease-ok"),
    ])
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    clock = iter([0.0, 0.0, 1.0, 2.0])
    tokens, error = await test_tasks._acquire_leases_waiting(
        repos, 9, [("device", "pbx-1")],
        timeout=10.0, poll_interval=5.0,
        sleep=fake_sleep, monotonic=lambda: next(clock),
    )
    assert tokens == ["lease-ok"] and error is None
    assert repos.resource_lease.acquire.await_count == 3
    assert len(sleeps) == 2 and all(s > 0 for s in sleeps)
    assert repos.session.rollback.await_count == 2
    assert repos.session.commit.await_count == 1


async def test_acquire_leases_waiting_times_out_and_returns_conflict():
    repos = MagicMock()
    repos.session = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    repos.resource_lease.acquire = AsyncMock(side_effect=ResourceBusyError("busy"))
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    clock = iter([0.0, 0.0, 11.0])
    tokens, error = await test_tasks._acquire_leases_waiting(
        repos, 9, [("device", "pbx-1")],
        timeout=10.0, poll_interval=5.0,
        sleep=fake_sleep, monotonic=lambda: next(clock),
    )
    assert tokens == []
    assert isinstance(error, ResourceBusyError)
    assert repos.resource_lease.acquire.await_count == 2
    assert sleeps == [5.0]


async def test_streaming_waits_for_busy_lease_instead_of_skipping_batch(monkeypatch):
    cases = {1: _stream_case(1)}
    env = _install_streaming(monkeypatch, cases)
    busy = ResourceBusyError("资源 device:pbx-1 正被执行 5 占用")
    env.repos.resource_lease.acquire = AsyncMock(side_effect=[
        busy, SimpleNamespace(token="lease-1"),
    ])
    monkeypatch.setattr(test_tasks, "LEASE_WAIT_POLL_SECONDS", 0.0)
    monkeypatch.setattr(test_tasks, "LEASE_WAIT_TIMEOUT_SECONDS", 30.0)

    result = await test_tasks._execute_test_suite_async(1, [1])

    assert result["status"] == "passed"
    assert env.repos.resource_lease.acquire.await_count == 2
    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [1]
    assert "resource_busy" not in [
        c.kwargs.get("step_name") for c in env.main_context().add_result.await_args_list
    ]


async def test_streaming_lease_wait_timeout_falls_back_to_skipped(monkeypatch):
    cases = {1: _stream_case(1), 2: _stream_case(2)}
    env = _install_streaming(monkeypatch, cases)
    env.repos.resource_lease.acquire = AsyncMock(
        side_effect=ResourceBusyError("资源 device:pbx-1 正被执行 5 占用")
    )
    monkeypatch.setattr(test_tasks, "LEASE_WAIT_TIMEOUT_SECONDS", 0.0)

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    env.executor.execute_test_case.assert_not_awaited()
    main = env.main_context()
    step_names = [c.kwargs.get("step_name") for c in main.add_result.await_args_list]
    assert step_names.count("resource_busy") == 2
    assert step_names.count(CASE_FINAL_STEP_NAME) == 2
    assert result["skipped"] == 2 and result["status"] == "failed"


async def test_terminal_execution_redelivery_is_idempotent_noop(monkeypatch):
    """Celery 延迟重投/重复派发已终态执行时不得重跑用例或覆盖终态。"""
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    execution = SimpleNamespace(
        id=99,
        batch_id="EXEC-TERMINAL",
        status=ExecutionStatus.PASSED,
        last_step_index=2,
        passed_count=2,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        inconclusive_count=0,
        total_cases=2,
    )
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.mark_running = AsyncMock()
    repos.test_execution.mark_completed = AsyncMock()
    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(return_value=repos))

    result = await test_tasks._execute_test_suite_async_impl(99, [1, 2])

    assert result["status"] == "passed"
    assert result["passed"] == 2 and result["total"] == 2
    repos.test_execution.mark_running.assert_not_awaited()
    repos.test_execution.mark_completed.assert_not_awaited()
    session.close.assert_awaited_once()


async def test_renew_leases_once_and_loop_use_own_session(monkeypatch):
    renew_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    renew_repos = MagicMock()
    renew_repos.resource_lease.renew = AsyncMock(
        side_effect=lambda token, ttl: SimpleNamespace(token=token)
    )
    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(return_value=renew_session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(return_value=renew_repos))

    renewed = await test_tasks._renew_leases_once(7, ["t1", "t2"], ttl=7200)
    assert renewed == 2
    assert renew_repos.resource_lease.renew.await_count == 2
    renew_session.commit.assert_awaited_once()
    renew_session.close.assert_awaited_once()

    # 后台续租循环：短间隔至少续租一次，stop_event 置位后干净退出
    renew_repos.resource_lease.renew.reset_mock()
    stop_event = asyncio.Event()
    task = asyncio.create_task(
        test_tasks._lease_renew_loop(7, ["t1"], stop_event, interval=0.01, ttl=7200)
    )
    await asyncio.sleep(0.05)
    stop_event.set()
    await asyncio.wait_for(task, timeout=1.0)
    assert renew_repos.resource_lease.renew.await_count >= 1


# ---------------------------------------------------------------------------
# 配置开关与默认值
# ---------------------------------------------------------------------------

def test_settings_defaults_enable_10x_switches():
    from app.config import Settings

    fields = Settings.model_fields
    assert fields["resource_scheduling_enabled"].default is True
    assert fields["analog_shared_rig"].default is True
    assert fields["analog_port_sharding"].default is True
    assert fields["analog_shard_port_count"].default == 8
    assert fields["sip_ua_resident_pool"].default is True


def test_scheduler_flag_reading_with_stubs(monkeypatch):
    # 仅用 SimpleNamespace 且未声明开关的旧单测/回滚场景默认走旧两阶段路径
    monkeypatch.setattr(
        "app.config.get_settings", lambda: SimpleNamespace(max_concurrent_tests=4)
    )
    assert test_tasks._scheduler_enabled() is False
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(resource_scheduling_enabled=True),
    )
    assert test_tasks._scheduler_enabled() is True
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(resource_scheduling_enabled=False),
    )
    assert test_tasks._scheduler_enabled() is False
