"""容量/验收语义识别测试。"""

import pytest

from app.engine.capacity_guard import (
    capacity_skip_reason,
    detect_capacity,
    is_capacity_case,
    is_capacity_text,
    is_executable_loop,
)
from app.models.test_case import CaseType, Module, TestCase


@pytest.mark.unit
class TestDetectCapacity:
    def test_w_unit_is_capacity(self):
        hits = detect_capacity("局间通过一号信令呼叫2W次，呼损应小于万分之四")
        kinds = {hit.kind for hit in hits}
        assert "call_count" in kinds
        assert "loss" in kinds
        call_hit = next(hit for hit in hits if hit.kind == "call_count")
        assert call_hit.count == 20000

    def test_plain_large_count_is_capacity(self):
        hits = detect_capacity("模拟呼叫器1分别呼叫20000次")
        assert any(hit.kind == "call_count" and hit.count == 20000 for hit in hits)

    def test_wan_decimal_is_capacity(self):
        hits = detect_capacity("每小时呼叫1.2万次")
        assert any(hit.kind == "call_count" and hit.count == 12000 for hit in hits)

    def test_concurrency_is_capacity(self):
        hits = detect_capacity("开通30条话路，30路并发")
        assert any(hit.kind == "concurrency" and hit.count == 30 for hit in hits)

    def test_bhsa_is_capacity(self):
        assert is_capacity_text("BHSA≥36万次(100次/秒)")

    def test_pairs_is_capacity(self):
        hits = detect_capacity("100对100 SIP中继每小时≥1.2万次")
        assert any(hit.kind == "pairs" for hit in hits)

    def test_stress_is_capacity(self):
        assert is_capacity_text("系统满载稳定运行一周")

    def test_small_loop_is_not_capacity(self):
        assert detect_capacity("连续5次呼叫，每次通话3秒") == []

    def test_single_call_is_not_capacity(self):
        assert detect_capacity("主叫631000拨号631001，通话5秒后挂机") == []

    def test_executable_loop(self):
        assert is_executable_loop("连续5次呼叫") is True
        assert is_executable_loop("循环3次拨号") is True
        assert is_executable_loop("呼叫20000次") is False


@pytest.mark.unit
class TestCapacitySkipReason:
    def test_returns_reason_for_capacity(self):
        reason = capacity_skip_reason("呼叫2W次，呼损小于万分之四")
        assert reason is not None
        assert "容量/验收" in reason

    def test_returns_none_for_normal_call(self):
        assert capacity_skip_reason("主叫拨号631001") is None


@pytest.mark.unit
class TestIsCapacityCase:
    def _case(self, **kwargs):
        defaults = dict(
            id=1,
            case_id="TC-PBXTRK-022",
            case_name="局间一号信令呼损",
            module=Module.TRUNK,
        )
        defaults.update(kwargs)
        return TestCase(**defaults)

    def test_performance_case_is_capacity(self):
        case = self._case(
            case_type=CaseType.PERFORMANCE,
            test_steps="1. 局间通过一号信令呼叫2W次，呼损应小于万分之四；",
        )
        assert is_capacity_case(case) is True

    def test_reliability_case_is_capacity(self):
        case = self._case(
            case_type=CaseType.RELIABILITY,
            test_steps="1. 稳定运行一周，观察各接口是否正常；",
        )
        assert is_capacity_case(case) is True

    def test_function_case_with_capacity_text_is_capacity(self):
        case = self._case(
            case_type=CaseType.FUNCTION,
            test_steps="1. 呼叫20000次，呼损小于0.04%；",
        )
        assert is_capacity_case(case) is True

    def test_function_case_small_loop_is_not_capacity(self):
        case = self._case(
            case_type=CaseType.FUNCTION,
            test_steps="1. 连续5次呼叫，每次通话3秒；",
        )
        assert is_capacity_case(case) is False

    def test_case_spec_v2_is_not_blocked_by_guard(self):
        case = self._case(
            case_type=CaseType.PERFORMANCE,
            test_steps="1. 呼叫2W次；",
            steps={"format": "case-spec-v2", "scenario_id": "capacity.sipp_load"},
        )
        assert is_capacity_case(case) is False

    def test_flow_v1_function_case_ignores_rendered_capacity_text(self):
        # 图是权威：渲染文本里的"呼损"不是执行内容，不能据此阻断 flow 用例。
        case = self._case(
            case_type=CaseType.FUNCTION,
            test_steps="1. 呼叫20000次，呼损小于0.04%；",
            steps={"format": "flow-v1", "nodes": [], "edges": []},
        )
        assert is_capacity_case(case) is False

    def test_flow_v1_performance_case_is_capacity(self):
        # 性能/可靠性用例没有容量场景时必须阻断，不能按图退化为单次呼叫。
        case = self._case(
            case_type=CaseType.PERFORMANCE,
            test_steps="",
            steps={"format": "flow-v1", "nodes": [], "edges": []},
        )
        assert is_capacity_case(case) is True
