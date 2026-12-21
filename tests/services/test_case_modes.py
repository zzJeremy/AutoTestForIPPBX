"""ACTIVE 可运行用例的多种用例模式投影（图/列表/NL）回归。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.test_case import CaseStatus, Module
from app.services import flow_service
from app.services.flow_graph import flow_from_structured, render_text
from app.services.case_spec_service import compile_spec

pytestmark = pytest.mark.unit


def _case(**overrides):
    data = dict(
        id=1,
        case_id="TC-MODE-001",
        case_name="case mode",
        module=Module.BASIC_CALL,
        status=CaseStatus.ACTIVE,
        spec_review_status="approved",
        caller_number="489999",
        callee_number="489995",
        parameters={},
        test_steps="",
        steps=None,
        verify_method="SIP信令",
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def test_structured_analog_case_projects_to_flow_graph_and_nl():
    case = _case(
        steps={
            "format": "structured-v1",
            "steps": [{
                "name": "前转矩阵",
                "description": "无条件前转：IP主体 489999 → 本局 FXS 486017",
                "action": "analog_case",
                "params": {
                    "scenario": "call_forward",
                    "subject_kind": "ip",
                    "mode": "unconditional",
                    "target_kind": "fxs",
                    "port": 0,
                    "talk_seconds": 2,
                    "audio": False,
                },
            }],
        },
        verify_method="模拟线路",
    )
    flow = flow_from_structured(case.steps, case=case)
    nodes = [node for node in flow["nodes"] if node.get("type") == "action"]
    assert len(nodes) == 1 and nodes[0]["action"] == "analog_case"
    # NL 投影使用规范句式，解析后可还原全部模拟线路参数
    text = render_text(flow, case=case)
    assert "模拟线路场景 call_forward 端口0" in text
    from app.services.flow_graph.sentences import parse_sentence

    parsed = parse_sentence(text.splitlines()[0].split(".", 1)[1])
    assert parsed["action"] == "analog_case"
    assert parsed["params"] == nodes[0]["params"]


def test_case_spec_projects_read_only_graph_and_nl_text():
    template_spec = compile_spec(
        "sip.options",
        {
            "local": {"ip": "192.0.2.20", "port": 5091, "account": "489501", "number": "489501"},
            "peer": {"ip": "192.0.2.10", "port": 5060},
        },
    )
    case = _case(
        case_id="TC-MODE-002",
        steps=template_spec,
        verify_method="SIP信令",
        spec_review_status="approved",
    )
    flow, created = flow_service.ensure_flow(case)
    payload = flow_service.flow_payload(case, flow)
    assert created is True
    assert payload["read_only"] is True
    assert payload["stats"]["actions"] >= 1
    assert payload["stats"]["assertions"] >= 1
    assert "sip_options" in payload["text"] or "OPTIONS" in payload["text"]


def test_flow_case_exposes_shared_ir_for_three_views():
    case = _case(
        case_id="TC-MODE-003",
        test_steps="1.注册号码489999\n2.主叫489999呼叫489995\n3.被叫489995应答\n4.双方通话2秒\n5.主叫489999挂机\n6.断言[cdr][required] 话单存在",
    )
    from app.services.flow_graph import parse_text

    flow = flow_service.save_flow(case, parse_text(case.test_steps, case=case))
    payload = flow_service.flow_payload(case, flow)
    assert payload["read_only"] is False
    assert payload["stats"]["actions"] == 5
    assert payload["stats"]["assertions"] == 1
    actions = [n for n in payload["flow"]["nodes"] if n.get("type") == "action"]
    assert len(actions) == 5
    # 图/列表/ NL 共用同一 IR：NL 文本等于渲染文本
    assert payload["text"] == render_text(payload["flow"], case=case)
