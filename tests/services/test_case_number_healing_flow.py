"""flow-v1 用例号码自愈测试（设计 §6.2 第 6 项）。

验证号码替换同时作用于 nodes[].params / nodes[].description / snapshot.text，
并按 IR 重渲染 test_steps（C3）、重编译 compiled（C2）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.test_case import InterfaceType, Module, TrunkDirection
from app.services.case_number_healing import CaseNumberHealer
from app.services.flow_graph import (
    compile_flow,
    flow_from_text,
    ir_digest,
    render_text,
)

pytestmark = pytest.mark.unit


class FakePool:
    """只返回同长度候选号码的最小号码池。"""

    def __init__(self, registrations: dict[str, dict], candidates: list[str]):
        self.registrations = registrations
        self.candidates = candidates

    async def get_number_registration(self, number: str) -> dict | None:
        return self.registrations.get(number)

    async def list_valid_numbers(self, *, fxs: bool, length: int, exclude=None, limit=1000):
        excluded = exclude or set()
        return [
            number
            for number in sorted(self.candidates, key=int, reverse=True)
            if len(number) == length and number not in excluded
        ]

    async def close(self) -> None:
        return None


def _flow_case() -> SimpleNamespace:
    flow = flow_from_text(
        "1.主叫489999摘机；2.拨号489998；3.等待1秒。"
    )
    flow["compiled"] = compile_flow(flow)
    return SimpleNamespace(
        id=1,
        case_id="TC-FLOW-HEAL-1",
        case_name="489999 呼叫 489998",
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        module=Module.BASIC_CALL,
        trunk_direction=TrunkDirection.LOCAL,
        caller_number="489999",
        callee_number="489998",
        caller_device_id=None,
        precondition="主叫 489999 正常；被叫 489998 可达",
        test_steps=render_text(flow),
        expected_result="489999 与 489998 接通",
        verify_points="",
        verify_method=None,
        remark=None,
        parameters={},
        steps=flow,
        exception_scenarios=None,
    )


async def test_flow_numbers_are_healed_in_nodes_and_text_rerendered():
    case = _flow_case()
    # 被叫已注册（有效），只有主叫需要替换。
    pool = FakePool(
        registrations={"489998": {"fxs_port": None}},
        candidates=["489994"],
    )

    replacements = await CaseNumberHealer(pool).heal_case(case)

    assert [(item.role, item.old_number, item.new_number) for item in replacements] == [
        ("caller", "489999", "489994")
    ]

    nodes = {node["id"]: node for node in case.steps["nodes"]}
    off_hook = nodes["off_hook_1"]
    assert off_hook["description"] == "主叫489994摘机"
    assert off_hook["params"]["from_ua"] == "489994"
    call = nodes["call_1"]
    assert call["params"]["callee"] == "489998"
    assert "489999" not in call["description"]
    assert "489999" not in str(case.steps.get("snapshot") or {})

    # C3：test_steps 恒等于渲染文本（不是简单字符串替换）。
    assert case.test_steps == render_text(case.steps, case=case)
    assert "489994" in case.test_steps
    assert "489999" not in case.test_steps

    # C2：快照已按新图重编译，ir_digest 一致。
    compiled = case.steps["compiled"]
    assert compiled["ir_digest"] == ir_digest(case.steps)
    assert {step["name"] for step in compiled["steps"]} == {
        "off_hook_1", "call_1", "wait_1"
    }


async def test_flow_case_without_replacement_keeps_snapshot():
    case = _flow_case()
    before = case.test_steps
    pool = FakePool(
        registrations={"489999": {"fxs_port": None}, "489998": {"fxs_port": None}},
        candidates=[],
    )

    replacements = await CaseNumberHealer(pool).heal_case(case)

    assert replacements == []
    assert case.test_steps == before
    assert case.steps["compiled"]["ir_digest"] == ir_digest(case.steps)


def test_heal_flow_replaces_numbers_inside_assertion_nodes():
    """flow 断言节点里的固定号码（如 cdr caller/callee）也必须随自愈更新。"""
    from app.services.case_number_healing import _compile_mapping

    flow = {
        "format": "flow-v1",
        "nodes": [
            {
                "id": "assert_cdr_1",
                "type": "assertion",
                "assertion": {
                    "id": "cdr_exists",
                    "type": "cdr",
                    "require": {"caller": "489999", "callee": "489998"},
                },
            }
        ],
    }
    case = SimpleNamespace(
        case_id="TC-FLOW-HEAL-ASSERT",
        caller_number="489994",
        callee_number="489998",
        parameters={},
        steps=flow,
        test_steps="",
    )

    CaseNumberHealer._heal_flow(case, flow, _compile_mapping({"489999": "489994"}))

    assertion = case.steps["nodes"][0]["assertion"]
    assert assertion["require"] == {"caller": "489994", "callee": "489998"}
