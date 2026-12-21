"""flow-v1 执行引擎接线测试（设计 §6.2 第 1/2/4/7/8/9 项）。

纯单元测试：不连真机、不写库，仅验证图 → 编译快照 → 执行器可消费步骤/判据的接线。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.engine.executor import TestExecutor, _StepRunState
from app.engine.step_resolver import StepResolver
from app.engine.verification import VerificationRunner, _declared_step_actions
from app.models.test_case import Module, TestCase, YesNo
from app.models.test_result import ResultStatus
from app.services.flow_graph import compile_flow, flow_from_text, render_text

pytestmark = pytest.mark.unit


def _case(steps=None, *, test_steps=None, parameters=None):
    return TestCase(
        id=1,
        case_id="TC-FLOW-ENG-1",
        case_name="flow 引擎接线",
        module=Module.BASIC_CALL,
        caller_number="489999",
        callee_number="489995",
        test_steps=test_steps,
        steps=steps,
        parameters=parameters,
        verify_method=None,
        timeout_sec=30,
        retry_count=1,
        is_concurrent=YesNo.NO,
        need_capture=YesNo.NO,
    )


def _linear_flow(*nodes):
    """start → nodes... → end 的线性 flow（便于精确构造 when/run_when）。"""
    chain = [
        {"id": "start", "type": "start"},
        *nodes,
        {"id": "end", "type": "end"},
    ]
    ids = [node["id"] for node in chain]
    edges = [
        {"id": f"e{index}", "source": source, "target": target}
        for index, (source, target) in enumerate(zip(ids, ids[1:]))
    ]
    flow = {
        "format": "flow-v1",
        "version": 2,
        "snapshot": {"text": ""},
        "ignored_sentences": [],
        "nodes": chain,
        "edges": edges,
    }
    flow["compiled"] = compile_flow(flow)
    return flow


def _flow_assertions(*assertions):
    required = [item["id"] for item in assertions if item.get("required", True)]
    return {
        "steps": [{"name": "dial", "action": "call", "params": {"callee": "489995"}}],
        "step_map": {"dial": "dial"},
        "assertions": list(assertions),
        "evidence": {"required": required},
        "ir_digest": "stale-or-absent",
    }


class TestResolveFlow:
    def test_flow_from_text_resolves_steps_named_by_node_id(self):
        flow = flow_from_text(
            "1.主叫489999摘机；2.拨号489995；3.被叫489995应答；4.等待1秒。"
        )
        flow["compiled"] = compile_flow(flow)
        case = _case(steps=flow)

        steps, report = StepResolver().resolve_steps_reported(case, {})

        assert report["source"] == "flow-v1"
        node_ids = [node["id"] for node in flow["nodes"] if node["type"] == "action"]
        assert [step["name"] for step in steps] == node_ids
        assert report["step_map"] == {node_id: node_id for node_id in node_ids}
        assert report["assertions"] == []
        assert report["evidence"] == {"required": [], "optional": []}
        assert steps[1]["params"]["to_uri"].startswith("sip:489995@")

    def test_missing_compiled_snapshot_is_compiled_on_the_fly(self):
        flow = _linear_flow(
            {"id": "wait_1", "type": "action", "action": "wait", "params": {"duration": 1},
             "description": "等待1秒"},
        )
        flow.pop("compiled")
        case = _case(steps=flow)

        steps, report = StepResolver().resolve_steps_reported(case, {})

        assert [step["name"] for step in steps] == ["wait_1"]
        assert report["step_map"] == {"wait_1": "wait_1"}
        # 不在 DB 侧写快照：解析过程只读用例对象。
        assert "compiled" not in case.steps

    def test_stale_snapshot_is_recompiled_without_db_write(self):
        flow = _linear_flow(
            {"id": "wait_1", "type": "action", "action": "wait", "params": {"duration": 1},
             "description": "等待1秒"},
        )
        flow["compiled"]["steps"] = []  # 制造过期快照
        case = _case(steps=flow)

        steps, _report = StepResolver().resolve_steps_reported(case, {})

        assert [step["name"] for step in steps] == ["wait_1"]
        assert case.steps["compiled"]["steps"] == []  # 不就地改写 DB/用例快照

    def test_compile_error_raises_step_resolution_error_with_case_id(self):
        flow = {
            "format": "flow-v1",
            "version": 2,
            "nodes": [
                {"id": "start", "type": "start"},
                {"id": "bad", "type": "action", "action": "teleport", "params": {}},
                {"id": "end", "type": "end"},
            ],
            "edges": [
                {"id": "e0", "source": "start", "target": "bad"},
                {"id": "e1", "source": "bad", "target": "end"},
            ],
        }
        case = _case(steps=flow)

        with pytest.raises(Exception, match="TC-FLOW-ENG-1"):
            StepResolver().resolve_steps_reported(case, {})

    def test_dropped_item_carries_name_and_node_id(self):
        flow = _linear_flow(
            {"id": "send_tone", "type": "action", "action": "dtmf", "params": {},
             "description": "发送DTMF"},
        )
        case = _case(steps=flow)

        steps, report = StepResolver().resolve_steps_reported(case, {})

        assert steps == []
        assert report["dropped"][0]["name"] == "send_tone"
        assert report["dropped"][0]["node_id"] == "send_tone"


class TestDeviceVariableInjection:
    def _case_with_device_conditions(self):
        flow = _linear_flow(
            {
                "id": "dial",
                "type": "action",
                "action": "call",
                "params": {"callee": "${callee}"},
                "description": "拨号${callee}",
                "when": "device.device_type == 'FXS'",
            },
            {
                "id": "wait_fxs",
                "type": "action",
                "action": "wait",
                "params": {"duration": 1},
                "description": "等待${device.fxs_port}秒",
                "when": "device.device_type == 'FXS'",
            },
            {
                "id": "secret_guard",
                "type": "action",
                "action": "wait",
                "params": {"duration": 1},
                "description": "密码不可见",
                "when": "device.password == 'top-secret'",
            },
        )
        return _case(steps=flow)

    def test_allowlisted_device_vars_drive_when_and_substitution(self):
        case = self._case_with_device_conditions()

        steps, report = StepResolver().resolve_steps_reported(
            case,
            {"device_type": "FXS", "fxs_port": 2, "password": "top-secret"},
        )

        assert [step["name"] for step in steps] == ["dial", "wait_fxs"]
        assert steps[0]["params"]["to_uri"].startswith("sip:489995@")
        assert steps[1]["description"] == "等待2秒"
        # 凭据键不在白名单：device.password 未定义，条件求值为 False。
        assert "secret_guard" not in [step["name"] for step in steps]
        assert "top-secret" not in json.dumps(steps, ensure_ascii=False)
        assert "top-secret" not in json.dumps(report, ensure_ascii=False)

    def test_non_matching_device_type_skips_guarded_steps(self):
        case = self._case_with_device_conditions()

        steps, _report = StepResolver().resolve_steps_reported(
            case, {"device_type": "IP"}
        )

        assert steps == []


class TestDeclaredActionsAndAssertions:
    def test_declared_actions_reads_compiled_steps(self):
        flow = _linear_flow(
            {"id": "web_login", "type": "action", "action": "web_sub",
             "params": {"sub_action": "登录"}, "description": "网管登录"},
        )
        case = _case(steps=flow)

        actions = _declared_step_actions(case, [])

        assert "web_sub" in actions

    def test_declared_actions_empty_when_compiled_missing(self):
        flow = _linear_flow(
            {"id": "wait_1", "type": "action", "action": "wait",
             "params": {"duration": 1}, "description": "等待1秒"},
        )
        flow.pop("compiled")
        case = _case(steps=flow, test_steps=render_text(flow))

        assert _declared_step_actions(case, []) == set()

    def test_flow_assertion_spec_feeds_assertion_engine(self):
        assertions = [
            {"id": "cdr_ok", "type": "cdr", "required": True,
             "require": {"min_records": 1}},
        ]
        case = _case(steps={
            "format": "flow-v1",
            "nodes": [],
            "edges": [],
            "compiled": _flow_assertions(*assertions),
        })

        spec = VerificationRunner._flow_assertion_spec(case)

        assert spec["assertions"] == assertions
        assert spec["evidence"] == {"required": ["cdr_ok"]}

        from app.services.assertion_engine import AssertionEngine

        results = AssertionEngine().evaluate(
            spec,
            {
                "cdr_list": [{"caller": "489999", "callee": "489995"}],
                "device_config": {},
                "step_results": [],
            },
        )
        summary = VerificationRunner._summarize_case_spec(results, [])
        assert summary["passed"] is True

    def test_non_sipp_verify_methods_include_flow_assertions(self):
        case = _case(steps={
            "format": "flow-v1",
            "nodes": [],
            "edges": [],
            "compiled": _flow_assertions(
                {"id": "cdr_ok", "type": "cdr", "required": True,
                 "require": {"min_records": 1}},
            ),
        })

        assert TestExecutor._non_sipp_verify_methods(case) == "CDR话单"

    def test_sipp_only_path_evaluates_flow_assertions(self):
        case = _case(steps={
            "format": "flow-v1",
            "nodes": [],
            "edges": [],
            "compiled": _flow_assertions(
                {"id": "cdr_ok", "type": "cdr", "required": True,
                 "require": {"min_records": 1}},
            ),
        })
        sipp_result = {"passed": True, "status": "passed", "message": "SIPp ok",
                       "details": []}

        passed = TestExecutor._verify_sipp_assertions_only(
            case,
            [],
            {"cdr_list": [{"caller": "489999", "callee": "489995"}]},
            sipp_result,
        )
        missing = TestExecutor._verify_sipp_assertions_only(
            case, [], {}, sipp_result
        )

        assert passed["passed"] is True
        # 缺 CDR 证据时不能凭 SIPp 退出码通过（fail-closed）。
        assert missing["passed"] is not True


class TestRunWhenGuard:
    @staticmethod
    def _state(**variables):
        return _StepRunState(ua_session=MagicMock(), variables=variables)

    def test_compiled_runtime_guard_reaches_resolver_output(self):
        """编译产物的 run_when 必须穿过结构化展开到达执行步骤（P1.3）。"""
        flow = {
            "format": "flow-v1",
            "version": 2,
            "nodes": [
                {"id": "start", "type": "start"},
                {"id": "check", "type": "condition", "scope": "runtime",
                 "expr": "done == true"},
                {"id": "wait_done", "type": "action", "action": "wait",
                 "params": {"duration": 1}, "description": "等待完成"},
                {"id": "wait_other", "type": "action", "action": "wait",
                 "params": {"duration": 1}, "description": "等待其他"},
                {"id": "end", "type": "end"},
            ],
            "edges": [
                {"id": "e0", "source": "start", "target": "check"},
                {"id": "e1", "source": "check", "target": "wait_done",
                 "sourceHandle": "true"},
                {"id": "e2", "source": "check", "target": "wait_other",
                 "sourceHandle": "false"},
                {"id": "e3", "source": "wait_done", "target": "end"},
                {"id": "e4", "source": "wait_other", "target": "end"},
            ],
        }
        flow["compiled"] = compile_flow(flow, run_when_enabled=True)

        steps, _report = StepResolver().resolve_steps_reported(_case(steps=flow), {})

        by_name = {step["name"]: step for step in steps}
        assert by_name["wait_done"]["run_when"] == "done == true"
        assert by_name["wait_other"]["run_when"] == "not done == true"

    @staticmethod
    def _context():
        context = SimpleNamespace(execution=SimpleNamespace(id=1, batch_id="b1"))
        context.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
        return context

    def _executor(self):
        executor = TestExecutor(MagicMock())
        executor._push_operation_log = AsyncMock()
        executor._run_builtin_step = AsyncMock()
        return executor

    @pytest.mark.asyncio
    async def test_run_when_false_skips_step(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings", lambda: SimpleNamespace(flow_run_when=True)
        )
        executor = self._executor()
        context = self._context()
        state = self._state(done=False)
        step = {
            "name": "loop_body_iter2",
            "action": "wait",
            "plugin": "builtin",
            "params": {"duration": 1},
            "run_when": "done == true",
        }

        await executor._run_step(0, step, _case(), context, state)

        executor._run_builtin_step.assert_not_awaited()
        assert state.step_results[0]["status"] == "skipped"
        assert "运行期条件不满足" in state.step_results[0]["warning"]
        kwargs = context.add_result.await_args.kwargs
        assert kwargs["status"] is ResultStatus.SKIPPED
        # 结果名用节点 id/步骤名（loop 副本名），报告可对回图节点。
        assert kwargs["step_name"] == "loop_body_iter2"

    @pytest.mark.asyncio
    async def test_run_when_true_executes_step(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings", lambda: SimpleNamespace(flow_run_when=True)
        )
        executor = self._executor()
        context = self._context()
        state = self._state(done=True)
        step = {
            "name": "loop_body_iter2",
            "action": "wait",
            "plugin": "builtin",
            "params": {"duration": 1},
            "run_when": "done == true",
        }

        await executor._run_step(0, step, _case(), context, state)

        executor._run_builtin_step.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_when_disabled_is_skipped_fail_safe(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings", lambda: SimpleNamespace(flow_run_when=False)
        )
        executor = self._executor()
        context = self._context()
        state = self._state(done=True)
        step = {
            "name": "loop_body_iter1",
            "action": "wait",
            "plugin": "builtin",
            "params": {"duration": 1},
            "run_when": "done == true",
        }

        await executor._run_step(0, step, _case(), context, state)

        executor._run_builtin_step.assert_not_awaited()
        assert "run_when 未启用" in state.step_results[0]["warning"]


class TestFlowActivationGate:
    """case_crud 的 flow-v1 激活门禁（审批 + required 证据）。"""

    @staticmethod
    def _case(*, approved: bool, required: list[str]):
        return SimpleNamespace(
            case_id="TC-FLOW-GATE",
            steps={
                "format": "flow-v1",
                "nodes": [],
                "edges": [],
                "compiled": {"evidence": {"required": required}},
            },
            spec_review_status="approved" if approved else "ai_draft",
        )

    def test_blocked_without_approval(self):
        from app.api.routers.case_crud import _flow_activation_blocked

        case = self._case(approved=False, required=["cdr_ok"])
        assert _flow_activation_blocked(case, "已激活") is True

    def test_blocked_without_required_evidence(self):
        from app.api.routers.case_crud import _flow_activation_blocked

        case = self._case(approved=True, required=[])
        assert _flow_activation_blocked(case, "已激活") is True

    def test_approved_with_evidence_passes(self):
        from app.api.routers.case_crud import _flow_activation_blocked

        case = self._case(approved=True, required=["cdr_ok"])
        assert _flow_activation_blocked(case, "已激活") is False
        assert _flow_activation_blocked(case, "评审中") is False

    def test_non_flow_case_is_not_blocked(self):
        from app.api.routers.case_crud import _flow_activation_blocked

        case = SimpleNamespace(case_id="TC-TEXT", steps=None, spec_review_status=None)
        assert _flow_activation_blocked(case, "已激活") is False


class TestVerificationPath:
    """非 SIPp 普通验证路径：flow-v1 compiled.assertions 与 case-spec 同构执行。"""

    @pytest.mark.asyncio
    async def test_verify_evaluates_flow_compiled_assertions(self):
        case = _case(steps={
            "format": "flow-v1",
            "nodes": [],
            "edges": [],
            "compiled": _flow_assertions(
                {"id": "cdr_ok", "type": "cdr", "required": True,
                 "require": {"min_records": 1}},
            ),
        })
        case.verify_method = "CDR话单"
        case.verify_points = ""

        runner = VerificationRunner(MagicMock())
        # 只保留断言接线：采集器与验证服务用桩替换，避免连设备/DB。
        runner._collect_ssh_output = MagicMock()
        runner._collect_web_context = MagicMock()
        runner._collect_capture_traces = MagicMock()
        runner._apply_expected_values = MagicMock()
        runner._collect_pbx_log = MagicMock()
        runner._drop_inapplicable_methods = MagicMock(
            return_value=("CDR话单", None, [])
        )

        async def _noop(*_args, **_kwargs):
            return None

        for name in (
            "_collect_phone_status",
            "_collect_alarms",
            "_collect_step_signaling",
            "_collect_device_db",
        ):
            setattr(runner, name, _noop)

        async def _fake_cdr(_case, verify_context, **_kwargs):
            verify_context["cdr_list"] = [{"caller": "489999", "callee": "489995"}]

        runner._collect_cdr = _fake_cdr

        class _FakeVerifyService:
            async def verify(self, _method, _context, policy="strict"):
                return []

        context = SimpleNamespace(device_config={}, repos=None,
                                  execution=SimpleNamespace(id=1, batch_id="b1"))
        step_results = [{"action": "call", "status": "passed", "data": {}}]

        with patch("app.services.verify_service.VerifyService", _FakeVerifyService):
            result = await runner.verify(case, context, step_results, device_config={})

        assert result["passed"] is True
        # 断言明细随 details 返回 → executor._persist_evidence 可落 result_evidence。
        assert [item["verifier"] for item in result["details"]] == ["assertion:cdr_ok"]


class TestSeedVariables:
    @pytest.mark.asyncio
    async def test_execute_single_seeds_device_and_case_variables(self, monkeypatch):
        """_execute_single 创建状态时注入 device/case 变量（run_when 可见）。"""
        executor = TestExecutor(MagicMock())
        captured = {}

        async def _fake_run_step(index, step, test_case, context, state):
            captured["variables"] = dict(state.variables)

        executor._run_step = _fake_run_step
        executor._collect_all_signal_events = AsyncMock()
        executor._capture_case_web_context = AsyncMock()
        executor._finalize_pbx_log = AsyncMock()
        executor._broadcast_progress = AsyncMock()
        executor._reset_evidence_state = MagicMock()
        executor._requires_signaling_capture = MagicMock(return_value=False)
        executor._start_pbx_log = AsyncMock()
        executor._finish_with_verification = AsyncMock(return_value=SimpleNamespace())
        executor.step_resolver.resolve_steps_reported = MagicMock(
            return_value=([{"name": "w", "action": "wait", "plugin": "builtin",
                             "params": {"duration": 1}}], {})
        )
        executor.registry.get = MagicMock(return_value=None)

        context = SimpleNamespace(device_config={})
        context.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
        case = _case(parameters={"attempt": 1})
        case.device_config = None

        with patch("app.engine.executor.SipUaSession", MagicMock()):
            await executor._execute_single(
                case, context, 1,
                device_config={"device_type": "FXS", "fxs_port": 2,
                               "password": "top-secret"},
            )

        variables = captured["variables"]
        assert variables["device"] == {"device_type": "FXS", "fxs_port": 2}
        assert variables["caller"] == "489999"
        assert variables["callee"] == "489995"
        assert variables["attempt"] == 1
        assert "password" not in variables["device"]
