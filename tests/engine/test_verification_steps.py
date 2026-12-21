"""VerificationRunner 拆分后的各步骤单元测试（M6）

拆分前后的整体行为已用 3000 组随机场景对比确认一致（见测试说明 M6 节）；
这里逐个测试拆出来的步骤，并覆盖两处修正：
- 分号等分隔符的验证方式也能被正确裁剪
- device_config 为 None 时不再抛 AttributeError（原先会变成"验证异常"）
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.engine.verification import (
    VerificationRunner,
    _declared_step_actions,
    _expected_alarm_type,
    _has_passed_action,
)
from app.services.verifiers.phone_status import PhoneStatusVerifier
from app.services.verifiers.web import WebVerifier

pytestmark = pytest.mark.unit


def _case(verify_method="SIP信令", verify_points="", case_id="TC-1"):
    return SimpleNamespace(
        case_id=case_id,
        verify_method=verify_method,
        verify_points=verify_points,
        caller_number="633001",
        callee_number="633002",
    )


def _step(action, status="passed", data=None, params=None):
    return {"action": action, "status": status, "data": data if data is not None else {}, "params": params or {}}


class _Registry:
    def __init__(self, plugin=None):
        self.plugin = plugin

    def get(self, name):
        return self.plugin


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def test_has_passed_action():
    steps = [_step("call", "failed"), _step("answer")]
    assert _has_passed_action(steps, ("call", "answer")) is True
    assert _has_passed_action(steps, ("call",)) is False
    assert _has_passed_action([], ("call",)) is False


@pytest.mark.parametrize(
    "points, expected",
    [("出现 LOS 告警", "LOS"), ("ais", "AIS"), ("RAI 和 LOF", "RAI"), ("", ""), (None, "")],
)
def test_expected_alarm_type(points, expected):
    assert _expected_alarm_type(points) == expected


# ---------------------------------------------------------------------------
# 验证方式裁剪
# ---------------------------------------------------------------------------

def test_skip_sip_without_call_steps_only_sip_strict_keeps_requirement():
    vm, early = VerificationRunner._skip_sip_without_call_steps(
        _case(), "SIP信令", [], policy="strict"
    )
    assert (vm, early) == ("SIP信令", None)


def test_skip_sip_without_call_steps_only_sip_lenient_skips_not_passes():
    vm, early = VerificationRunner._skip_sip_without_call_steps(
        _case(), "SIP信令", [], policy="lenient"
    )
    assert vm == "SIP信令"
    assert early["passed"] is False
    assert early["status"] == "skipped"


def test_skip_sip_without_call_steps_keeps_others_with_semicolon():
    vm, early = VerificationRunner._skip_sip_without_call_steps(
        _case(), "SIP信令;CDR话单", [], policy="lenient"
    )
    assert (vm, early) == ("CDR话单", None)


def test_skip_sip_kept_when_call_step_passed():
    vm, early = VerificationRunner._skip_sip_without_call_steps(
        _case(), "SIP信令", [_step("hangup")], policy="lenient"
    )
    assert (vm, early) == ("SIP信令", None)


def test_skip_cdr_without_call_strict_keeps_requirement():
    vm, early = VerificationRunner._skip_cdr_without_call(
        _case(), "CDR话单", {}, [], policy="strict"
    )
    assert (vm, early) == ("CDR话单", None)


def test_skip_cdr_without_call_lenient_skips_not_passes():
    vm, early = VerificationRunner._skip_cdr_without_call(
        _case(), "CDR话单", {}, [], policy="lenient"
    )
    assert early["passed"] is False
    assert early["status"] == "skipped"

    vm, early = VerificationRunner._skip_cdr_without_call(
        _case(), "CDR话单;话机状态", {}, [], policy="lenient"
    )
    assert (vm, early) == ("话机状态", None)


@pytest.mark.parametrize(
    "ctx, steps",
    [({"cdr_list": [{"id": 1}]}, []), ({}, [_step("call")])],
)
def test_cdr_kept_when_records_or_call(ctx, steps):
    vm, early = VerificationRunner._skip_cdr_without_call(
        _case(), "CDR话单", ctx, steps, policy="strict"
    )
    assert (vm, early) == ("CDR话单", None)


def test_skip_sip_without_traces_strict_keeps_requirement():
    vm, early = VerificationRunner._skip_sip_without_traces(
        _case(), "SIP信令", {}, [_step("call")], policy="strict"
    )
    assert (vm, early) == ("SIP信令", None)


def test_skip_sip_without_traces_lenient_skips_not_passes():
    vm, early = VerificationRunner._skip_sip_without_traces(
        _case(), "SIP信令", {}, [_step("call")], policy="lenient"
    )
    assert early["passed"] is False
    assert early["status"] == "skipped"

    vm, early = VerificationRunner._skip_sip_without_traces(
        _case(), "自动,话机状态", {}, [], policy="lenient"
    )
    assert (vm, early) == ("话机状态", None)


def test_sip_kept_when_traces_present():
    vm, early = VerificationRunner._skip_sip_without_traces(
        _case(), "SIP信令", {"raw_traces": "x"}, [], policy="lenient"
    )
    assert (vm, early) == ("SIP信令", None)


def test_declared_actions_use_results_and_explicit_structured_steps_only():
    case = _case()
    case.test_steps = "Web网管打开脚本配置；固定转接；成员登录"
    case.steps = {"format": "structured-v1", "steps": [{"action": "web_sub"}]}
    actions = _declared_step_actions(case, [_step("call"), _step("execute")])
    assert actions == {"call", "execute", "web_sub"}


def test_drop_inapplicable_methods_all_neutral():
    case = _case("Web网管,SSH命令,RTP媒体,话机状态,设备配置")
    case.caller_number = ""
    case.callee_number = ""
    ctx = VerificationRunner._base_context(case, [])

    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, []
    )

    assert remaining == ""
    assert early["passed"] is True
    assert early["status"] == "skipped"
    assert early["neutral"] is True
    assert {item["reason"] for item in skipped} == {"not_applicable"}


def test_drop_inapplicable_methods_keeps_phone_action():
    case = _case("Web网管,SSH命令,话机状态")
    ctx = VerificationRunner._base_context(case, [_step("call")])

    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, [_step("call")]
    )

    assert remaining == "话机状态"
    assert early is None
    assert [item["verifier"] for item in skipped] == ["Web网管", "SSH命令"]


def test_alarm_method_requires_real_alarm_action_not_expectation_text():
    case = _case("告警日志", "出现 LOS 告警")
    ctx = VerificationRunner._base_context(case, [_step("call")])
    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, [_step("call")]
    )
    assert remaining == ""
    assert early["neutral"] is True
    assert skipped[0]["reason"] == "not_applicable"

    steps = [_step("check_alarm")]
    ctx = VerificationRunner._base_context(case, steps)
    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, steps
    )
    assert remaining == "告警日志"
    assert early is None
    assert skipped == []


def test_rtp_requires_sampling_action_not_just_transfer():
    case = _case("RTP媒体")
    ctx = VerificationRunner._base_context(case, [_step("transfer")])
    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, [_step("transfer")]
    )
    assert remaining == ""
    assert early["passed"] is True

    steps = [_step("call"), _step("wait")]
    ctx = VerificationRunner._base_context(case, steps)
    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, steps
    )
    assert remaining == "RTP媒体"
    assert early is None
    assert skipped == []

    # 没有显式 wait 也保留：执行器会在挂机前自动采样。
    steps = [_step("call"), _step("hangup")]
    ctx = VerificationRunner._base_context(case, steps)
    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, steps
    )
    assert remaining == "RTP媒体"
    assert early is None


# ---------------------------------------------------------------------------
# 上下文采集
# ---------------------------------------------------------------------------

def test_base_context():
    case = _case(verify_points=None)
    ctx = VerificationRunner._base_context(case, ["s"])
    assert ctx == {
        "test_case": case,
        "verify_points": "",
        "caller_number": "633001",
        "callee_number": "633002",
        "step_results": ["s"],
    }


def test_collection_window_uses_execution_start_in_device_timezone():
    aware_start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    context = SimpleNamespace(
        execution=SimpleNamespace(start_time=aware_start),
        _start_time=0,
    )
    with patch("app.engine.verification.device_now", return_value=device_now):
        since, until = VerificationRunner._collection_window(context)
    assert since == datetime(2026, 11, 25, 0, 0)
    assert until == datetime(2026, 11, 25, 0, 1)
    assert until.tzinfo is None


def test_collection_window_converts_epoch_start_to_device_timezone():
    epoch_start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc).timestamp()
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    context = SimpleNamespace(
        execution=SimpleNamespace(start_time=None),
        _start_time=epoch_start,
    )
    with patch("app.engine.verification.device_now", return_value=device_now):
        since, until = VerificationRunner._collection_window(context)
    assert since == datetime(2026, 11, 25, 0, 0)
    assert until == datetime(2026, 11, 25, 0, 1)


def test_collection_window_treats_naive_execution_start_as_device_local():
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    context = SimpleNamespace(
        execution=SimpleNamespace(start_time=datetime(2026, 11, 25, 0, 0)),
        _start_time=None,
    )
    with patch("app.engine.verification.device_now", return_value=device_now):
        since, until = VerificationRunner._collection_window(context)
    assert since == datetime(2026, 11, 25, 0, 0)
    assert until == datetime(2026, 11, 25, 0, 1)


def test_collection_window_without_timestamp_uses_now_not_unbounded_history():
    context = SimpleNamespace(execution=SimpleNamespace(start_time=None), _start_time=None)
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    with patch("app.engine.verification.device_now", return_value=device_now):
        since, until = VerificationRunner._collection_window(context)
    assert since == until == datetime(2026, 11, 25, 0, 1)
    assert since.tzinfo is None


async def test_collect_cdr_passes_execution_window_and_caller_callee():
    since = datetime(2026, 11, 24, 10, 0)
    until = datetime(2026, 11, 24, 10, 1)
    ctx = {"collection_window": {"since": since, "until": until}}
    collector = MagicMock()
    collector.query_with_retry = AsyncMock(return_value=[])
    with patch(
        "app.services.cdr_collector.CdrDataCollector.from_settings",
        return_value=collector,
    ), patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(ippbx_cdr_window_slack_sec=5),
    ):
        await VerificationRunner._collect_cdr(_case("CDR话单"), ctx)

    # CDR 落库存在毫秒级延迟：统一走带等待重试的查询（query_with_retry）；
    # verify_points 中的“CDR N条”解析为 min_records，本用例无条数期望 → 1。
    # 下界应用独立容差，上界保持固定。
    collector.query_with_retry.assert_awaited_once_with(
        caller="633001",
        callee="633002",
        expected_end_reason="",
        since=since - timedelta(seconds=5),
        until=until,
        max_retries=6,
        retry_interval=2.0,
        raise_on_error=True,
        min_records=1,
    )
    assert ctx["cdr_list"] == []


async def test_collect_cdr_uses_spec_min_records_and_window_slack():
    since = datetime(2026, 11, 24, 10, 0)
    until = datetime(2026, 11, 24, 10, 1)
    ctx = {"collection_window": {"since": since, "until": until}}
    case = _case("CDR话单", "CDR 2条")
    case.steps = {
        "format": "case-spec-v2",
        "assertions": [{
            "id": "cdr_exists",
            "type": "cdr",
            "require": {"min_records": 3},
        }],
    }
    collector = MagicMock()
    collector.query_with_retry = AsyncMock(return_value=[])
    with patch(
        "app.services.cdr_collector.CdrDataCollector.from_settings",
        return_value=collector,
    ), patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(ippbx_cdr_window_slack_sec=5),
    ):
        await VerificationRunner._collect_cdr(case, ctx)

    kwargs = collector.query_with_retry.await_args.kwargs
    assert kwargs["min_records"] == 3
    assert kwargs["since"] == since - timedelta(seconds=5)
    assert kwargs["until"] == until


async def test_collect_alarms_passes_execution_window():
    since = datetime(2026, 11, 24, 10, 0)
    until = datetime(2026, 11, 24, 10, 1)
    ctx = {
        "collection_window": {"since": since, "until": until},
        "step_results": [_step("check_alarm")],
    }
    collector = MagicMock()
    collector.query_with_retry = AsyncMock(return_value=[])
    collector.close = AsyncMock()
    with patch(
        "app.services.alarm_collector.AlarmCollector.from_settings",
        return_value=collector,
    ):
        await VerificationRunner._collect_alarms(_case("告警日志", "出现 LOS 告警"), ctx)

    collector.query_with_retry.assert_awaited_once_with(
        since=since,
        until=until,
        expected_type="LOS",
        max_retries=5,
        retry_interval=2.0,
        raise_on_error=True,
    )
    assert ctx["alarms"] == []


async def test_collector_errors_are_preserved_for_verifier():
    ctx = {"collection_window": {"since": datetime(2026, 11, 24, 10, 0), "until": datetime(2026, 11, 24, 10, 1)}}
    with patch(
        "app.services.cdr_collector.CdrDataCollector.from_settings",
        side_effect=RuntimeError("cdr mysql down"),
    ):
        await VerificationRunner._collect_cdr(_case("CDR话单"), ctx)
    assert ctx["cdr_collection_error"] == "cdr mysql down"

    with patch(
        "app.services.alarm_collector.AlarmCollector.from_settings",
        side_effect=RuntimeError("alarm mysql down"),
    ):
        ctx["step_results"] = [_step("check_alarm")]
        await VerificationRunner._collect_alarms(_case("告警日志"), ctx)
    assert ctx["alarm_collection_error"] == "alarm mysql down"


def test_collect_ssh_output():
    ctx = {}
    steps = [
        _step("ssh", data={"stdout": "a", "command": "ls"}),
        _step("execute", data={"stdout": "b"}),
        _step("call", data={"stdout": "ignored"}),
        _step("ssh", data="not-a-dict"),
        "not-a-step",
    ]
    VerificationRunner._collect_ssh_output(_case("SSH命令"), ctx, steps)
    assert ctx == {"ssh_output": "a\n---\nb", "ssh_command": "ls"}


def test_collect_ssh_output_only_when_requested():
    ctx = {}
    VerificationRunner._collect_ssh_output(_case("话机状态"), ctx, [_step("ssh", data={"stdout": "a"})])
    assert ctx == {}


def test_collect_web_context_from_page_steps():
    ctx = {}
    steps = [
        _step("navigate", data={"title": "脚本配置"}),
        _step("get_text", data={"text": "左侧列表树"}),
        _step("pbx_screenshot", data={"path": "/tmp/script.png"}),
        _step("call", data={"text": "ignored"}),
    ]
    VerificationRunner._collect_web_context(_case("Web网管"), ctx, steps)
    assert ctx == {
        "page_title": "脚本配置",
        "page_text": "左侧列表树",
        "screenshot_path": "/tmp/script.png",
    }


def test_collect_web_context_marks_login_session_valid():
    ctx = {}
    steps = [
        _step("web_sub", data={"status": "logged_in", "url": "http://192.0.2.10/pbx/"}),
    ]
    VerificationRunner._collect_web_context(_case("Web网管"), ctx, steps)
    assert ctx["session_valid"] is True
    assert ctx["page_url"] == "http://192.0.2.10/pbx/"

    # PBXWeb 实际 step_result 同时带 web_context 与登录 data；不能因 continue 丢掉会话证据。
    ctx_with_context = {}
    VerificationRunner._collect_web_context(
        _case("Web网管"),
        ctx_with_context,
        [{
            "action": "pbx_login",
            "status": "passed",
            "data": {"status": "logged_in", "url": "http://192.0.2.10/pbx/"},
            "web_context": {"action": "pbx_login", "page_title": "首页"},
        }],
    )
    assert ctx_with_context["session_valid"] is True

    # device_config 历史快照优先时，登录步骤的会话证据仍要保留。
    ctx_with_history = {}
    VerificationRunner._collect_web_context(
        _case("Web网管"),
        ctx_with_history,
        [{
            "action": "pbx_login",
            "status": "passed",
            "data": {"status": "logged_in"},
            "web_context": {"action": "pbx_login"},
        }],
        device_config={"web_context_history": [{"action": "pbx_login", "page_title": "首页"}]},
    )
    assert ctx_with_history["session_valid"] is True


async def test_collect_ugweb_context_prefers_case_end_snapshot_and_verifier_consumes_it():
    first = {
        "page_title": "号码配置",
        "url": "http://192.0.2.10/pbx/views/number",
        "page_text": "号码 633001",
        "dom_elements": [{"selector": "input#number", "found": True}],
        "dom_summary": {"element_count": 1},
        "session_id": "pbx-session:device-1",
        "page_id": "pbx-page:1",
        "screenshot_path": "/tmp/pbx-step.png",
    }
    final = {
        **first,
        "page_title": "号码配置最终状态",
        "page_text": "号码 633001 已启用",
        "page_id": "pbx-page:2",
        "screenshot_path": "/tmp/pbx-case-end.png",
    }
    steps = [
        _step("pbx_query_number", data={"rows": [633001], "web_context": first}),
        _step("pbx_capture_context", data={"web_context": final}),
    ]
    config = {
        "web_context": final,
        "web_context_history": [first, final],
        "web_screenshot_path": final["screenshot_path"],
    }
    ctx = {}

    VerificationRunner._collect_web_context(
        _case("Web网管"), ctx, steps, device_config=config,
    )

    assert ctx["web_context"] == final
    assert ctx["web_contexts"] == [first, final]
    assert ctx["page_title"] == "号码配置最终状态"
    assert ctx["page_url"] == final["url"]
    assert ctx["url"] == final["url"]
    assert ctx["page_text"] == "号码 633001 已启用"
    assert ctx["dom_elements"] == final["dom_elements"]
    assert ctx["dom_summary"] == {"element_count": 1}
    assert ctx["session_id"] == "pbx-session:device-1"
    assert ctx["page_id"] == "pbx-page:2"
    assert ctx["screenshot_path"] == "/tmp/pbx-case-end.png"

    result = await WebVerifier().verify(ctx, policy="strict")
    assert result.passed is True
    assert "未采集到 Web 上下文" not in result.message


def test_collect_ugweb_context_consumes_device_config_without_step_snapshot():
    snapshot = {
        "page_title": "告警日志",
        "url": "http://192.0.2.10/pbx/views/alarm",
        "page_text": "当前无告警",
        "dom_elements": [{"selector": "table#alarms", "found": True}],
        "session_id": "pbx-session:device-1",
        "page_id": "pbx-page:3",
        "screenshot_path": "/tmp/pbx-alarm.png",
    }
    ctx = {}

    VerificationRunner._collect_web_context(
        _case("Web网管"), ctx,
        [_step("pbx_query_alarm", data={"rows": []})],
        device_config={"web_context": snapshot},
    )

    assert ctx["web_context"] == snapshot
    assert ctx["page_text"] == "当前无告警"
    assert ctx["screenshot_path"] == "/tmp/pbx-alarm.png"


def test_collect_ugweb_context_keeps_last_valid_snapshot_after_case_end_error():
    valid = {
        "page_title": "号码配置",
        "url": "http://192.0.2.10/pbx/views/number",
        "page_text": "号码 633001",
        "dom_elements": [{"selector": "input#number", "found": True}],
        "screenshot_path": "/tmp/pbx-valid.png",
    }
    failed = {"action": "case_end", "collection_error": "page closed"}
    ctx = {}

    VerificationRunner._collect_web_context(
        _case("Web网管"), ctx, [],
        device_config={
            "web_context": failed,
            "web_context_history": [valid, failed],
            "web_collection_error": "page closed",
        },
    )

    assert ctx["web_context"] == valid
    assert ctx["page_text"] == "号码 633001"
    assert ctx["screenshot_path"] == "/tmp/pbx-valid.png"
    assert ctx["web_collection_error"] == "page closed"


def test_collect_capture_traces():
    ctx = {}
    context = SimpleNamespace(device_config={"capture_data": {"TC-1": {"sip_traces": [1], "raw_data": "R"}}})
    VerificationRunner._collect_capture_traces(_case(), context, ctx)
    assert ctx == {"signaling_traces": [1], "raw_traces": "R"}


def test_collect_capture_traces_handles_none_device_config():
    ctx = {}
    VerificationRunner._collect_capture_traces(_case(), SimpleNamespace(device_config=None), ctx)
    assert ctx == {}


async def test_collect_step_signaling_converts_events():
    runner = VerificationRunner(_Registry())
    ctx = {}
    steps = [_step("call", data={"signal_events": [{"state": "calling"}]})]

    await runner._collect_step_signaling(_case(), SimpleNamespace(device_config={}), ctx, steps)

    assert ctx["signaling_traces"][0]["method"] == "INVITE"


async def test_collect_step_signaling_reads_back_from_ua_when_no_events():
    runner = VerificationRunner(_Registry())
    runner.collect_signal_events_from_uas = AsyncMock(return_value=[{"state": "disconnected", "sip_code": 486}])
    ctx = {}

    await runner._collect_step_signaling(_case(), SimpleNamespace(device_config={}), ctx, [_step("call")])

    assert [t["method"] for t in ctx["signaling_traces"]] == ["486", "BYE"]


async def test_collect_step_signaling_skipped_when_capture_present():
    runner = VerificationRunner(_Registry())
    runner.collect_signal_events_from_uas = AsyncMock()
    ctx = {"signaling_traces": ["x"]}

    await runner._collect_step_signaling(_case(), SimpleNamespace(device_config={}), ctx, [])

    runner.collect_signal_events_from_uas.assert_not_awaited()


def test_apply_expected_values_handles_none():
    ctx = {}
    VerificationRunner._apply_expected_values(SimpleNamespace(device_config=None), ctx)
    assert ctx == {}
    VerificationRunner._apply_expected_values(
        SimpleNamespace(device_config={"expected_status": "486", "expected_end_reason": "2"}), ctx
    )
    assert ctx == {"expected_status": "486", "expected_end_reason": "2"}


def test_summarize():
    ok = SimpleNamespace(passed=True, status="passed", verifier="A", message="ok", details={"a": 1})
    bad = SimpleNamespace(passed=False, status="failed", verifier="B", message="bad", details={})
    # details 现在补齐 verifier/status/message，供 result_evidence 追溯
    assert VerificationRunner._summarize([ok]) == {
        "passed": True, "status": "passed", "message": "验证通过",
        "details": [{"a": 1, "verifier": "A", "status": "passed", "message": "ok"}],
    }
    assert VerificationRunner._summarize([ok, bad]) == {
        "passed": False, "status": "failed", "message": "A: ok; B: bad",
        "details": [
            {"a": 1, "verifier": "A", "status": "passed", "message": "ok"},
            {"verifier": "B", "status": "failed", "message": "bad"},
        ],
    }


def test_summarize_skipped_is_not_passed():
    skipped = SimpleNamespace(
        passed=False, status="skipped", verifier="RTP", message="缺少数据", details={}
    )
    result = VerificationRunner._summarize([skipped])
    assert result["passed"] is False
    assert result["status"] == "skipped"


def test_summarize_not_applicable_is_neutral():
    neutral = SimpleNamespace(
        passed=False, status="skipped", verifier="Web", message="无 Web 动作",
        details={"reason": "not_applicable"},
    )
    result = VerificationRunner._summarize([neutral])
    assert result["passed"] is True
    assert result["status"] == "skipped"
    assert "未执行验证" in result["message"]
    assert "跳过" not in result["message"]

    ok = SimpleNamespace(passed=True, status="passed", verifier="Phone", message="ok", details={})
    mixed = VerificationRunner._summarize([ok, neutral])
    assert mixed["passed"] is True
    assert mixed["status"] == "passed"


# ---------------------------------------------------------------------------
# 端到端
# ---------------------------------------------------------------------------

def _patched_service(results):
    service = MagicMock()
    service.verify = AsyncMock(return_value=results)
    return patch("app.services.verify_service.VerifyService", return_value=service), service


async def test_verify_with_none_device_config_no_longer_errors():
    runner = VerificationRunner(_Registry())
    ok = SimpleNamespace(passed=True, verifier="V", message="ok", details={})
    patcher, service = _patched_service([ok])
    with patcher:
        result = await runner.verify(
            _case("话机状态"), SimpleNamespace(device_config=None), [_step("call")]
        )

    assert result["passed"] is True
    service.verify.assert_awaited_once()


async def test_verify_without_applicable_method_does_not_call_service():
    runner = VerificationRunner(_Registry())
    patcher, service = _patched_service([])
    with patcher:
        result = await runner.verify(
            _case("Web网管,SSH命令,RTP媒体"), SimpleNamespace(device_config={}), []
        )

    assert result["passed"] is True
    assert result["status"] == "skipped"
    service.verify.assert_not_awaited()


def test_expected_dtmf_digits_extracts_from_case_spec_and_structured_steps():
    case_spec = _case("话机状态")
    case_spec.steps = {"format": "case-spec-v2", "slots": {"digits": "1234"}}
    assert VerificationRunner._expected_dtmf_digits(case_spec) == "1234"

    structured = _case("话机状态")
    structured.steps = {
        "format": "structured-v1",
        "steps": [{"action": "dtmf", "params": {"digits": "987#"}}],
    }
    assert VerificationRunner._expected_dtmf_digits(structured) == "987#"


async def test_verify_injects_expected_dtmf_digits_for_explicit_steps():
    runner = VerificationRunner(_Registry())
    case = _case("话机状态")
    case.steps = {"format": "case-spec-v2", "slots": {"digits": "1234"}}
    ok = SimpleNamespace(passed=True, verifier="V", message="ok", details={})
    patcher, service = _patched_service([ok])

    with patcher:
        await runner.verify(case, SimpleNamespace(device_config={}), [_step("call")])

    verify_context = service.verify.await_args.args[1]
    assert verify_context["expected_digits"] == "1234"


async def test_phone_status_partial_dtmf_fails_when_expected_digits_present():
    result = await PhoneStatusVerifier().verify(
        {
            "verify_points": "RTP telephone-event",
            "dtmf_digits": ["1", "2"],
            "expected_digits": "1234",
            "phone_status_list": [
                {"ua_id": "633002", "registered": True, "call_state": "confirmed"}
            ],
        }
    )

    assert result.status == "failed"
    assert "1234" in result.message


async def test_verify_injects_execution_collection_window():
    runner = VerificationRunner(_Registry())
    start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    context = SimpleNamespace(
        device_config={}, execution=SimpleNamespace(start_time=start), _start_time=0
    )
    ok = SimpleNamespace(passed=True, verifier="V", message="ok", details={})
    patcher, service = _patched_service([ok])
    with patcher, patch("app.engine.verification.device_now", return_value=device_now):
        await runner.verify(_case("话机状态"), context, [_step("call")])

    window = service.verify.await_args.args[1]["collection_window"]
    assert window["since"] == datetime(2026, 11, 25, 0, 0)
    assert window["until"] == datetime(2026, 11, 25, 0, 1)


async def test_verify_semicolon_methods_reach_service_trimmed():
    runner = VerificationRunner(_Registry())
    runner.collect_signal_events_from_uas = AsyncMock(return_value=[])
    patcher, service = _patched_service([SimpleNamespace(passed=True, verifier="V", message="", details={})])
    steps = [_step("call", data={"raw_traces": "INVITE\n200\nACK\nBYE"})]
    with patcher:
        await runner.verify(_case("SIP信令;话机状态"), SimpleNamespace(device_config={}), steps)

    assert service.verify.await_args.args[0] == "SIP信令;话机状态"


async def test_verify_exception_returns_failed():
    runner = VerificationRunner(_Registry())
    with patch("app.services.verify_service.VerifyService", side_effect=RuntimeError("boom")):
        result = await runner.verify(_case("话机状态"), SimpleNamespace(device_config={}), [_step("call")])
    assert result == {"passed": False, "message": "验证异常: boom"}


def test_collection_window_prefers_case_attempt_start_over_batch_start():
    batch_start = datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc)
    case_start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))
    context = SimpleNamespace(
        execution=SimpleNamespace(start_time=batch_start),
        _start_time=batch_start.timestamp(),
    )
    with patch("app.engine.verification.device_now", return_value=device_now):
        since, until = VerificationRunner._collection_window(
            context, {"case_started_at": case_start}
        )
    assert since == datetime(2026, 11, 25, 0, 0)
    assert until == datetime(2026, 11, 25, 0, 1)


def test_collection_window_uses_explicit_device_timezone_for_both_bounds():
    case_start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    context = SimpleNamespace(execution=None, _start_time=None)
    with patch("app.engine.verification.device_now", return_value=datetime(
        2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8))
    )) as now:
        since, until = VerificationRunner._collection_window(
            context, {"case_started_at": case_start}, device_timezone="Asia/Shanghai"
        )
    now.assert_called_once_with("Asia/Shanghai")
    assert since == datetime(2026, 11, 25, 0, 0)
    assert until == datetime(2026, 11, 25, 0, 1)


def test_hangup_only_does_not_make_cdr_rtp_or_sip_applicable():
    case = _case("CDR话单,RTP媒体,SIP信令")
    steps = [_step("hangup")]
    ctx = VerificationRunner._base_context(case, steps)

    remaining, early, skipped = VerificationRunner._drop_inapplicable_methods(
        case, case.verify_method, ctx, steps
    )

    assert remaining == ""
    assert early["passed"] is True
    assert early["status"] == "skipped"
    assert {item["reason"] for item in skipped} == {"not_applicable"}


def _case_spec_case(assertions, required, optional=(), verify_method="SIP信令"):
    case = _case(verify_method)
    case.steps = {
        "format": "case-spec-v2",
        "slots": {},
        "assertions": assertions,
        "evidence": {"required": list(required), "optional": list(optional)},
    }
    return case


async def test_case_spec_required_assertion_failure_overrides_verifier_pass():
    runner = VerificationRunner(_Registry())
    case = _case_spec_case(
        [{"id": "sequence", "type": "sip_signal", "require_sequence": ["INVITE", "180", "200", "ACK", "BYE"]}],
        ["sequence"],
    )
    passed = SimpleNamespace(passed=True, status="passed", verifier="SIP信令", message="ok", details={})
    patcher, _ = _patched_service([passed])
    steps = [_step("call", data={"raw_traces": "INVITE sip:633002@192.0.2.10 SIP/2.0\nSIP/2.0 200"})]

    with patcher:
        result = await runner.verify(case, SimpleNamespace(device_config={}), steps)

    assert result["passed"] is False
    assert result["status"] == "failed"
    assert any(item.get("assertion_id") == "sequence" and item["status"] == "failed" for item in result["details"])


async def test_case_spec_required_missing_evidence_stays_inconclusive():
    runner = VerificationRunner(_Registry())
    case = _case_spec_case(
        [{"id": "registered", "type": "phone_status", "require": {"registered": True}}],
        ["registered"],
        verify_method=None,
    )
    passed = SimpleNamespace(passed=True, status="passed", verifier="V", message="ok", details={})
    patcher, _ = _patched_service([passed])

    with patcher:
        result = await runner.verify(case, SimpleNamespace(device_config={}), [])

    assert result["passed"] is False
    assert result["status"] == "inconclusive"
    assert any(item.get("assertion_id") == "registered" for item in result["details"])


async def test_case_spec_optional_missing_and_optional_verifier_failure_do_not_gate():
    runner = VerificationRunner(_Registry())
    case = _case_spec_case(
        [
            {"id": "sequence", "type": "sip_signal", "require_sequence": ["INVITE", "200"]},
            {"id": "cdr_optional", "type": "cdr", "require": {"min_records": 1}},
        ],
        ["sequence"],
        optional=["cdr_optional"],
        verify_method="SIP信令,CDR话单",
    )
    sip_ok = SimpleNamespace(passed=True, status="passed", verifier="SIP信令", message="ok", details={})
    cdr_bad = SimpleNamespace(passed=False, status="failed", verifier="CDR话单", message="no cdr", details={})
    patcher, _ = _patched_service([sip_ok, cdr_bad])
    runner._collect_cdr = AsyncMock()
    steps = [_step("call", data={"raw_traces": "INVITE sip:633002@192.0.2.10 SIP/2.0\nSIP/2.0 200"})]

    with patcher:
        result = await runner.verify(case, SimpleNamespace(device_config={}), steps)

    assert result["passed"] is True
    assert result["status"] == "passed"
    assert any(
        item.get("assertion_id") == "cdr_optional" and item["status"] == "skipped"
        for item in result["details"]
    )


async def test_case_spec_extra_verifier_failure_still_gates():
    runner = VerificationRunner(_Registry())
    case = _case_spec_case(
        [{"id": "sequence", "type": "sip_signal", "require_sequence": ["INVITE", "200"]}],
        ["sequence"],
        verify_method="SIP信令,SSH命令",
    )
    sip_ok = SimpleNamespace(passed=True, status="passed", verifier="SIP信令", message="ok", details={})
    ssh_bad = SimpleNamespace(passed=False, status="failed", verifier="SSH命令", message="bad", details={})
    patcher, _ = _patched_service([sip_ok, ssh_bad])
    steps = [
        _step("call", data={"raw_traces": "INVITE sip:633002@192.0.2.10 SIP/2.0\nSIP/2.0 200"}),
        _step("ssh", data={"stdout": "not expected"}),
    ]

    with patcher:
        result = await runner.verify(case, SimpleNamespace(device_config={}), steps)

    assert result["passed"] is False
    assert result["status"] == "failed"


async def test_case_spec_without_verify_method_derives_methods_and_dtmf_expectation():
    runner = VerificationRunner(_Registry())
    case = _case_spec_case(
        [{"id": "dtmf", "type": "phone_status", "require": {"dtmf_sent": "1234"}}],
        ["dtmf"],
        verify_method=None,
    )
    passed = SimpleNamespace(passed=True, status="passed", verifier="话机状态", message="ok", details={})
    patcher, service = _patched_service([passed])

    with patcher:
        result = await runner.verify(
            case,
            SimpleNamespace(device_config={}),
            [_step("dtmf", params={"digits": "1234"})],
        )

    assert result["passed"] is True
    assert service.verify.await_args.args[0] == "话机状态"
    assert service.verify.await_args.args[1]["expected_digits"] == "1234"


async def test_phone_status_fallback_merges_missing_ua_into_existing_snapshot():
    plugin = MagicMock()
    plugin.execute = AsyncMock(side_effect=[
        {"ua_id": "633001", "registered": True, "call_id": "call-1"},
        {"signal_events": [{"state": "calling"}, {"state": "confirmed"}]},
        {"ua_id": "633002", "registered": True, "call_id": "call-1"},
        {"signal_events": [{"state": "incoming"}, {"state": "confirmed"}]},
    ])
    runner = VerificationRunner(_Registry(plugin))
    case = _case("话机状态")
    ctx = SimpleNamespace(device_config={})
    verify_context = {
        "step_results": [_step("call")],
        "phone_status_list": [{"ua_id": "633001", "registered": True}],
    }

    await runner._collect_phone_status(case, ctx, verify_context, verify_context["step_results"])

    statuses = {item["ua_id"]: item for item in verify_context["phone_status_list"]}
    assert set(statuses) == {"633001", "633002"}
    assert statuses["633001"]["call_state"] == "confirmed"
    assert statuses["633002"]["call_state"] == "confirmed"
