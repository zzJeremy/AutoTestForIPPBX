"""动作词表唯一事实源契约测试（F-02/F-03）。

锁定：
- step_resolver / step_flow / actions 三处 ACTION_PLUGIN_MAP 完全相同；
- flow-v1 图白名单来自 actions.FLOW_ACTION_NAMES，且 capacity/sipp 不可入图；
- 所有 flow 可见动作都能通过 flow_graph 编译；
- WEB_SUB_ACTION_MAP 在 step_parser / step_flow / actions 是同一对象。
"""

import pytest

from app.engine import actions, step_flow, step_resolver
from app.services import step_parser
from app.services.flow_graph import compile_flow
from app.services.flow_graph.model import FLOW_ACTIONS
from app.services.flow_graph.validate import _REQUIRED_PARAMS

pytestmark = pytest.mark.unit

# 期望收录的动作（两份历史副本的并集）
EXPECTED_ACTIONS = {
    "register",
    "unregister",
    "call",
    "answer",
    "hangup",
    "disconnect",
    "dtmf",
    "transfer",
    "forward",
    "register_forward",
    "cancel_forward",
    "feature_code",
    "send_feature_code",
    "hold",
    "unhold",
    "wait",
    "ssh",
    "web",
    "web_sub",
    "verify",
    "alarm",
    "restore",
    "expect_timeout",
    "expect_4xx",
    "expect_busy",
    "expect_status",
    "cancel",
    "capacity",
    "capacity_load",
    "sipp",
    "analog_case",
    "off_hook",
}


def _compile_single_action_flow(action: str) -> dict:
    """构造 start → action → end 的最小 flow，参数按后端必填表补齐。"""
    params = {
        key: (1 if key == "duration" else "x") for key in _REQUIRED_PARAMS.get(action, ())
    }
    if action == "register":
        params["extension"] = "489999"
    flow = {
        "format": "flow-v1",
        "version": 2,
        "nodes": [
            {"id": "start", "type": "start", "description": "开始"},
            {
                "id": "a",
                "type": "action",
                "action": action,
                "description": f"执行{action}",
                "params": params,
            },
            {"id": "end", "type": "end", "description": "结束"},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "a"},
            {"id": "e2", "source": "a", "target": "end"},
        ],
        "assertions": [],
    }
    return compile_flow(flow)


def test_registry_covers_union_of_legacy_maps():
    assert set(actions.ACTION_SPECS) == EXPECTED_ACTIONS
    assert set(actions.ACTION_PLUGIN_MAP) == EXPECTED_ACTIONS


def test_action_plugin_maps_are_identical():
    assert step_resolver.ACTION_PLUGIN_MAP == actions.ACTION_PLUGIN_MAP
    assert step_flow.ACTION_PLUGIN_MAP == actions.ACTION_PLUGIN_MAP
    assert step_flow.ACTION_PLUGIN_MAP == step_resolver.ACTION_PLUGIN_MAP
    # 同一对象（不是内容相等的副本）
    assert step_flow.ACTION_PLUGIN_MAP is actions.ACTION_PLUGIN_MAP


def test_legacy_map_values_preserved():
    for legacy in (
        {"disconnect": ("SipTerminal", "hangup")},
        {"forward": ("SipTerminal", "register_forward")},
        {"feature_code": ("SipTerminal", "send_feature_code")},
        {"web_sub": ("PBXWeb", "pbx_call_page_method")},
        {"capacity": ("SIPp", "run_scenario")},
        {"capacity_load": ("SIPp", "run_capacity_load")},
        {"sipp": ("SIPp", "run_scenario")},
        {"analog_case": ("builtin", "analog_case")},
    ):
        for name, value in legacy.items():
            assert actions.ACTION_PLUGIN_MAP[name] == value


def test_structured_vocabulary_superset_of_flow_vocabulary():
    assert step_flow.ACTIONS == frozenset(actions.ACTION_PLUGIN_MAP)
    assert actions.FLOW_ACTION_NAMES < step_flow.ACTIONS
    # 压测动作仍在 structured 词汇表里（capacity 模板用），但不进图
    assert {"capacity", "capacity_load", "sipp"} <= step_flow.ACTIONS


def test_capacity_and_sipp_are_not_flow_visible():
    for name in ("capacity", "capacity_load", "sipp"):
        spec = actions.ACTION_SPECS[name]
        assert spec.flow_visible is False
        assert name not in actions.FLOW_ACTION_NAMES
        assert name not in FLOW_ACTIONS


def test_flow_actions_derive_from_registry():
    assert FLOW_ACTIONS == actions.FLOW_ACTION_NAMES
    assert FLOW_ACTIONS == frozenset(
        name for name, spec in actions.ACTION_SPECS.items() if spec.flow_visible
    )


@pytest.mark.parametrize("action", sorted(actions.FLOW_ACTION_NAMES))
def test_every_flow_action_compiles(action):
    compiled = _compile_single_action_flow(action)
    assert compiled["steps"][0]["action"] == action


def test_web_sub_action_map_is_single_object():
    assert step_flow.WEB_SUB_ACTION_MAP is actions.WEB_SUB_ACTION_MAP
    assert step_parser.WEB_SUB_ACTION_MAP is actions.WEB_SUB_ACTION_MAP
    assert step_flow.WEB_SUB_DEFAULT_ACTION == actions.WEB_SUB_DEFAULT_ACTION
    assert step_parser.map_web_sub_action("登录") == "pbx_login"
    assert (
        step_parser.map_web_sub_action("不存在的子动作")
        == actions.WEB_SUB_DEFAULT_ACTION
    )


def test_resolve_action_handles_names_aliases_and_unknown():
    assert actions.resolve_action("register").plugin == "SipTerminal"
    assert actions.resolve_action("register_forward").plugin_action == "register_forward"
    assert actions.resolve_action("nope") is None
