"""容量描述不得被解析为单次呼叫（TC-PBXTRK-022 回归）。"""

import pytest

from app.engine.step_resolver import StepResolver
from app.models.test_case import CaseType, InterfaceType, Module, TestCase


def _make_case(**kwargs) -> TestCase:
    defaults = dict(
        id=626,
        case_id="TC-PBXTRK-022",
        case_name="局间一号信令呼损",
        module=Module.TRUNK,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.SIP_TRUNK,
        protocol="SIP",
        access_mode="SIP终端注册",
        caller_number="484076",
        callee_number="646800004",
        test_steps=(
            "1. 局间通过一号信令呼叫2W次，呼损应小于万分之四；\n"
            "2. 局间通过一号信令开通30条话路，30路并发，呼叫2W次，呼损应小于万分之四；\n"
            "3. 接续场景：P1（主叫）→ P5（被叫），方向：出局。"
        ),
    )
    defaults.update(kwargs)
    return TestCase(**defaults)


@pytest.mark.unit
class TestResolveCapacityBlocked:
    def test_capacity_text_never_maps_to_call(self):
        case = _make_case()
        steps, report = StepResolver().resolve_steps_reported(case, {})

        assert steps == []
        assert report["source"] == "capacity_guard"
        assert report["dropped"], "容量步骤必须进入 dropped，不能静默消失"
        assert "容量" in report["dropped"][0]["reason"]
        # 关键回归：不得产生任何 call 步骤
        assert not any(step.get("action") == "call" for step in steps)

    def test_performance_case_type_blocked_even_without_keywords(self):
        case = _make_case(
            case_type=CaseType.PERFORMANCE,
            test_steps="1. 本局用户发起呼叫，观察接续时延；",
        )
        steps, report = StepResolver().resolve_steps_reported(case, {})
        assert steps == []
        assert report["source"] == "capacity_guard"

    def test_mixed_case_skips_only_capacity_step(self):
        case = _make_case(
            case_type=CaseType.FUNCTION,
            test_steps=(
                "1. 主叫484076摘机；\n"
                "2. 拨号646800004；\n"
                "3. 呼叫2W次，呼损应小于万分之四；\n"
                "4. 主叫挂机。"
            ),
        )
        steps, report = StepResolver().resolve_steps_reported(
            case, {"registrar": "127.0.0.1:5060"}
        )
        actions = [step.get("action") for step in steps]
        # 可执行步骤保留
        assert "call" in actions
        assert "hangup" in actions
        # 容量句被显式跳过
        assert any("容量" in str(item.get("reason", "")) for item in report["skipped"])
        # 容量句没有生成第二个 call
        assert actions.count("call") == 1

    def test_small_loop_not_blocked(self):
        case = _make_case(
            case_type=CaseType.FUNCTION,
            test_steps="1. 主叫484076连续5次呼叫646800004，每次通话3秒后挂机；",
        )
        steps, report = StepResolver().resolve_steps_reported(
            case, {"registrar": "127.0.0.1:5060"}
        )
        assert report.get("source") != "capacity_guard"
        assert steps, "小次数循环不属于容量验收，应保留可执行步骤"
