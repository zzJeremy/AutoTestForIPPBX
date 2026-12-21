"""
step_flow（结构化步骤编排 structured-v1）单元测试。

纯逻辑测试，不依赖 DB / 插件 / 真机。
"""

import pytest

from app.engine.step_flow import (
    ACTIONS,
    device_variables,
    evaluate_when,
    expand_steps,
    substitute_variables,
    validate_steps_structured,
)


def _errors_of(data):
    return validate_steps_structured(data)


class TestValidateHappyPath:
    """合法输入 → 空错误列表"""

    def test_plain_list_ok(self):
        steps = [
            {"action": "register", "params": {"extension": "633000"}},
            {"action": "call", "params": {"callee": "633001"}},
            {"action": "answer"},
            {"action": "hangup"},
        ]
        assert _errors_of(steps) == []

    def test_wrapper_format_ok(self):
        data = {
            "format": "structured-v1",
            "steps": [{"action": "wait", "params": {"duration": 5}}],
        }
        assert _errors_of(data) == []

    def test_all_vocabulary_actions_ok(self):
        for action in ACTIONS:
            assert _errors_of([{"action": action}]) == [], action

    def test_empty_steps_ok(self):
        assert _errors_of([]) == []
        assert _errors_of({"format": "structured-v1", "steps": []}) == []

    def test_full_fields_ok(self):
        step = {
            "name": "dial_b",
            "description": "拨号633001",
            "action": "call",
            "params": {"callee": "633001"},
            "when": "callee_ready == 'yes'",
            "times": 2,
            "interval": 3,
            "capture": {"last_callee": "params.callee", "answer_code": "result.status"},
        }
        assert _errors_of([step]) == []


class TestValidateStructureErrors:
    """容器级非法输入"""

    def test_not_list_or_dict(self):
        errors = _errors_of("not a list")
        assert errors and "必须为步骤数组" in errors[0]

    def test_wrapper_wrong_format(self):
        errors = _errors_of({"format": "v2", "steps": []})
        assert any("structured-v1" in e for e in errors)

    def test_wrapper_missing_steps(self):
        errors = _errors_of({"format": "structured-v1"})
        assert any("steps 必须为数组" in e for e in errors)

    def test_step_not_dict(self):
        errors = _errors_of(["call"])
        assert errors and "steps[0]: 必须为对象" in errors[0]


class TestValidateStepFieldErrors:
    """步骤级非法输入"""

    def test_missing_action(self):
        errors = _errors_of([{"params": {}}])
        assert any("缺少必填字段 'action'" in e for e in errors)

    def test_unknown_action(self):
        errors = _errors_of([{"action": "fly_to_moon"}])
        assert any("未知 action 'fly_to_moon'" in e for e in errors)

    def test_unknown_field(self):
        errors = _errors_of([{"action": "wait", "param": {"duration": 5}}])
        assert any("未知字段 ['param']" in e for e in errors)

    def test_params_not_dict(self):
        errors = _errors_of([{"action": "wait", "params": [1, 2]}])
        assert any("'params' 必须为对象" in e for e in errors)

    def test_duplicate_name(self):
        errors = _errors_of([
            {"name": "dial", "action": "call"},
            {"name": "dial", "action": "hangup"},
        ])
        assert any("重复的步骤 name 'dial'" in e for e in errors)

    def test_empty_name_string(self):
        errors = _errors_of([{"name": "  ", "action": "call"}])
        assert any("'name' 必须为非空字符串" in e for e in errors)


class TestValidateWhenGrammar:
    """when 表达式语法静态检查"""

    @pytest.mark.parametrize("expr", [
        "status == 'yes'",
        'status != no',
        "exists result",
        "not exists result",
        "code in 200,404,486",
        "count > 3",
        "count >= 3",
        "count <= 2.5",
        "count < 0",
        "not code == 404",
        "cfg.enabled == true",
    ])
    def test_valid_grammar(self, expr):
        assert _errors_of([{"action": "wait", "when": expr}]) == []

    @pytest.mark.parametrize("expr", [
        "status = yes",          # 单等号
        "status === yes",        # 三等号
        "x >=",                  # 缺右值
        "count > abc",           # 数值比较右值必须为数字字面量
        "a && b",                # 组合表达式不支持
        "f(x) == 1",             # 函数调用不支持
    ])
    def test_invalid_grammar(self, expr):
        errors = _errors_of([{"action": "wait", "when": expr}])
        assert any("when 表达式无效" in e for e in errors)

    def test_empty_when_is_non_empty_string_error(self):
        errors = _errors_of([{"action": "wait", "when": ""}])
        assert any("'when' 必须为非空字符串" in e for e in errors)

    def test_when_not_string(self):
        errors = _errors_of([{"action": "wait", "when": 123}])
        assert any("'when' 必须为非空字符串" in e for e in errors)


class TestValidateTimesIntervalCapture:
    """times / interval / capture 字段校验"""

    def test_times_zero(self):
        errors = _errors_of([{"action": "wait", "times": 0}])
        assert any("'times' 必须为 ≥1 的整数" in e for e in errors)

    def test_times_string(self):
        errors = _errors_of([{"action": "wait", "times": "3"}])
        assert any("'times' 必须为 ≥1 的整数" in e for e in errors)

    def test_times_bool(self):
        # Python 中 True 是 int 子类，必须显式拒绝
        errors = _errors_of([{"action": "wait", "times": True}])
        assert any("'times'" in e for e in errors)

    def test_interval_negative(self):
        errors = _errors_of([{"action": "wait", "times": 2, "interval": -1}])
        assert any("'interval' 必须为 ≥0 的数字" in e for e in errors)

    def test_interval_float_ok(self):
        assert _errors_of([{"action": "wait", "times": 2, "interval": 1.5}]) == []

    def test_capture_not_dict(self):
        errors = _errors_of([{"action": "call", "capture": ["params.callee"]}])
        assert any("'capture' 必须为" in e for e in errors)

    def test_capture_bad_var_name(self):
        errors = _errors_of([{"action": "call", "capture": {"9bad": "params.callee"}}])
        assert any("capture 变量名" in e for e in errors)

    def test_capture_bad_path(self):
        errors = _errors_of([{"action": "call", "capture": {"x": "callee"}}])
        assert any("capture 路径" in e for e in errors)

    def test_capture_valid_paths(self):
        assert _errors_of([
            {"action": "call", "capture": {"a": "params.callee", "b": "result.status_code"}},
        ]) == []


class TestExpandBasics:
    """基本展开与 plugin/action 映射"""

    def test_mapping_matches_vocabulary(self):
        out = expand_steps([
            {"action": "register", "params": {"extension": "633000"}},
            {"action": "call", "params": {"callee": "633001"}},
            {"action": "answer", "params": {"ua_id": "633001"}},
            {"action": "hangup", "params": {"ua_id": "633000"}},
        ], {})
        assert [s["plugin"] for s in out] == ["SipTerminal"] * 4
        assert [s["action"] for s in out] == ["register", "call", "answer", "hangup"]
        assert out[0]["params"] == {"extension": "633000"}

    def test_builtin_actions(self):
        out = expand_steps([
            {"action": "wait", "params": {"duration": 5}},
            {"action": "verify"},
            {"action": "expect_busy", "params": {"expected_status": "486"}},
            {"action": "ssh", "params": {"command": "ls /"}},
        ], {})
        assert out[0]["plugin"] == "builtin" and out[0]["action"] == "wait"
        assert out[1]["plugin"] == "builtin" and out[1]["action"] == "verify"
        assert out[2]["action"] == "expect_busy"
        assert out[3] == {
            "name": "ssh_4",
            "description": "ssh",
            "plugin": "SshPlugin",
            "action": "execute",
            "params": {"command": "ls /"},
        }

    def test_forward_maps_to_register_forward(self):
        out = expand_steps([{"action": "forward", "params": {"target": "633002"}}], {})
        assert out[0]["plugin"] == "SipTerminal"
        assert out[0]["action"] == "register_forward"

    def test_auto_names_are_position_based(self):
        out = expand_steps([
            {"action": "call"},
            {"action": "answer"},
            {"action": "call"},
        ], {})
        assert [s["name"] for s in out] == ["call_1", "answer_2", "call_3"]

    def test_explicit_name_kept(self):
        out = expand_steps([{"name": "dial_b", "action": "call"}], {})
        assert out[0]["name"] == "dial_b"


class TestExpandWebSub:
    """web_sub 子动作映射"""

    def test_known_sub_action(self):
        out = expand_steps(
            [{"action": "web_sub", "params": {"sub_action": "登录"}}], {}
        )
        assert out[0]["plugin"] == "PBXWeb"
        assert out[0]["action"] == "pbx_login"

    def test_unknown_sub_action_falls_back(self):
        out = expand_steps(
            [{"action": "web_sub", "params": {"sub_action": "不存在的动作"}}], {}
        )
        assert out[0]["action"] == "pbx_call_page_method"

    def test_missing_sub_action_falls_back(self):
        out = expand_steps([{"action": "web_sub"}], {})
        assert out[0]["action"] == "pbx_call_page_method"


class TestExpandVariables:
    """变量替换"""

    def test_substitute_in_params_and_description(self):
        out = expand_steps(
            [{
                "name": "dial_${target}",
                "description": "拨号${target}",
                "action": "call",
                "params": {"callee": "${target}", "timeout": "${tmo}"},
            }],
            {"target": "633001", "tmo": 30},
        )
        assert out[0]["name"] == "dial_633001"
        assert out[0]["description"] == "拨号633001"
        assert out[0]["params"] == {"callee": "633001", "timeout": "30"}

    def test_substitute_nested_params(self):
        out = expand_steps(
            [{"action": "web_sub", "params": {
                "sub_action": "查询号码",
                "page_data": {"号码": "${target}", "list": ["${target}"]},
            }}],
            {"target": "633000"},
        )
        assert out[0]["params"]["page_data"] == {"号码": "633000", "list": ["633000"]}

    def test_missing_variable_left_as_is(self):
        out = expand_steps(
            [{"action": "call", "params": {"callee": "${not_defined}"}}],
            {},
        )
        assert out[0]["params"] == {"callee": "${not_defined}"}

    def test_non_string_values_untouched(self):
        out = expand_steps(
            [{"action": "wait", "params": {"duration": 5, "flag": True, "x": None}}],
            {},
        )
        assert out[0]["params"] == {"duration": 5, "flag": True, "x": None}

    def test_substitute_variables_function(self):
        assert substitute_variables("sip:${a}@${b.c}", {"a": "633001", "b": {"c": "x"}}) == "sip:633001@x"
        assert substitute_variables("keep ${nope}", {}) == "keep ${nope}"
        assert substitute_variables("v=${flag}", {"flag": True}) == "v=true"
        assert substitute_variables("v=${n}", {"n": None}) == "v="


class TestExpandWhen:
    """条件跳过"""

    def test_when_true_kept_false_skipped(self):
        out = expand_steps([
            {"action": "call", "when": "enabled == 'yes'"},
            {"action": "hangup", "when": "enabled != 'yes'"},
        ], {"enabled": "yes"})
        assert len(out) == 1
        assert out[0]["action"] == "call"

    def test_when_in_operator(self):
        out = expand_steps([
            {"action": "call", "when": "code in 200,404"},
            {"action": "hangup", "when": "code in 486,403"},
        ], {"code": "404"})
        assert [s["action"] for s in out] == ["call"]

    def test_when_numeric_compare(self):
        out = expand_steps([
            {"action": "call", "when": "count > 2"},
            {"action": "hangup", "when": "count >= 3"},
            {"action": "answer", "when": "count < 3"},
        ], {"count": 3})
        assert [s["action"] for s in out] == ["call", "hangup"]

    def test_when_numeric_string_equivalence(self):
        # "200"（str）与 200（int）应视为相等
        out = expand_steps(
            [{"action": "call", "when": "code == 200"}], {"code": "200"}
        )
        assert len(out) == 1

    def test_when_exists(self):
        out = expand_steps([
            {"action": "call", "when": "exists target"},
            {"action": "hangup", "when": "not exists target"},
        ], {"target": "633001"})
        assert [s["action"] for s in out] == ["call"]

    def test_when_not_prefix(self):
        out = expand_steps(
            [{"action": "call", "when": "not enabled == 'yes'"}], {"enabled": "yes"}
        )
        assert out == []

    def test_when_undefined_variable_skips_step(self):
        # 未定义变量 → 条件 False（保守跳过）
        out = expand_steps([{"action": "call", "when": "x == 'yes'"}], {})
        assert out == []

    def test_when_undefined_with_not_runs(self):
        out = expand_steps([{"action": "call", "when": "not x == 'yes'"}], {})
        assert len(out) == 1

    def test_when_rhs_supports_variables(self):
        out = expand_steps(
            [{"action": "call", "when": "callee == ${expected}"}],
            {"callee": "633001", "expected": "633001"},
        )
        assert len(out) == 1


class TestExpandCapture:
    """变量捕获（展开期 params.*）"""

    def test_capture_from_params_feeds_later_steps(self):
        out = expand_steps([
            {"name": "dial", "action": "call",
             "params": {"callee": "633001"}, "capture": {"num": "params.callee"}},
            {"name": "verify_num", "action": "verify",
             "params": {"number": "${num}"}},
        ], {})
        assert out[1]["params"] == {"number": "633001"}

    def test_capture_after_substitution(self):
        # 捕获发生在变量替换之后：先替换再捕获，后续步骤拿到的是最终值
        out = expand_steps([
            {"action": "call", "params": {"callee": "${base}1"},
             "capture": {"resolved": "params.callee"}},
            {"action": "call", "params": {"callee": "${resolved}"}},
        ], {"base": "63300"})
        assert out[1]["params"] == {"callee": "633001"}

    def test_capture_result_path_not_resolved_at_plan_time(self):
        # result.* 是执行期数据：展开期不求值，但步骤携带 capture 供执行器集成
        out = expand_steps(
            [{"action": "call", "capture": {"code": "result.status_code"}}], {}
        )
        assert out[0]["capture"] == {"code": "result.status_code"}

    def test_capture_missing_params_path_is_silent(self):
        out = expand_steps(
            [{"action": "call", "capture": {"x": "params.not_there"}}], {}
        )
        assert len(out) == 1  # 不报错，变量未写入


class TestExpandRepeat:
    """times / interval 重复展开"""

    def test_times_expansion(self):
        out = expand_steps(
            [{"name": "redial", "action": "call", "params": {"callee": "633001"}, "times": 3}],
            {},
        )
        assert len(out) == 3
        assert [s["name"] for s in out] == ["redial_1", "redial_2", "redial_3"]
        assert "第1次/共3次" in out[0]["description"]
        assert all(s["params"] == {"callee": "633001"} for s in out)

    def test_interval_inserts_wait_steps(self):
        out = expand_steps(
            [{"name": "poll", "action": "verify", "times": 3, "interval": 10}],
            {},
        )
        # 步骤、wait、步骤、wait、步骤
        assert len(out) == 5
        assert out[1]["plugin"] == "builtin"
        assert out[1]["action"] == "wait"
        assert out[1]["params"] == {"duration": 10}
        assert out[3]["params"] == {"duration": 10}
        assert [s["action"] for s in out] == ["verify", "wait", "verify", "wait", "verify"]

    def test_interval_zero_no_wait(self):
        out = expand_steps(
            [{"action": "verify", "times": 2, "interval": 0}], {}
        )
        assert len(out) == 2

    def test_repeat_params_are_independent_copies(self):
        # 执行器会就地修改 params；重复步骤之间不能共享引用
        out = expand_steps(
            [{"action": "call", "params": {"callee": "633001", "nested": {"k": "v"}}, "times": 2}],
            {},
        )
        out[0]["params"]["nested"]["k"] = "mutated"
        assert out[1]["params"]["nested"]["k"] == "v"

    def test_times_one_no_suffix(self):
        out = expand_steps(
            [{"name": "dial", "action": "call", "times": 1, "interval": 5}], {}
        )
        assert len(out) == 1
        assert out[0]["name"] == "dial"


class TestExpandErrors:
    """expand 的报错路径"""

    def test_unknown_action_raises(self):
        with pytest.raises(ValueError, match="未知 action"):
            expand_steps([{"action": "no_such_action"}], {})

    def test_invalid_wrapper_raises(self):
        with pytest.raises(ValueError, match="steps_structured 无效"):
            expand_steps({"format": "wrong", "steps": []}, {})

    def test_non_list_raises(self):
        with pytest.raises(ValueError, match="steps_structured 无效"):
            expand_steps("bad", {})

    def test_invalid_when_raises(self):
        with pytest.raises(ValueError, match="when 表达式无效"):
            expand_steps([{"action": "wait", "when": "a && b"}], {})

    def test_empty_steps_returns_empty(self):
        assert expand_steps([], {}) == []
        assert expand_steps({"format": "structured-v1", "steps": []}, {}) == []

    def test_expand_validates_before_expanding(self):
        # 结构错误（如 times=0）也走 ValueError，而不是静默展开
        with pytest.raises(ValueError, match="times"):
            expand_steps([{"action": "wait", "times": 0}], {})


class TestEvaluateWhenUnit:
    """evaluate_when 纯函数级语义"""

    def test_bool_text(self):
        assert evaluate_when("flag == true", {"flag": True})
        assert not evaluate_when("flag == 'True'", {"flag": True})

    def test_none_is_undefined(self):
        assert not evaluate_when("exists x", {"x": None})
        assert evaluate_when("not exists x", {"x": None})

    def test_empty_string_exists(self):
        # 空串视为存在（非 None）
        assert evaluate_when("exists x", {"x": ""})

    def test_in_numeric_fallback(self):
        assert evaluate_when("code in 200,301", {"code": 200})

    def test_le_operator(self):
        assert evaluate_when("n <= 2", {"n": 2})
        assert not evaluate_when("n <= 2", {"n": 2.1})


class TestConjunctionAndRunWhen:
    """嵌套守卫（and 合取）与 P1.3 run_when 校验/透传。"""

    def test_and_conjunction_all_atoms_must_hold(self):
        variables = {"attempt": 2, "done": False, "device": {"device_type": "FXS"}}
        expr = "attempt < 3 and done == false and device.device_type == 'FXS'"
        assert evaluate_when(expr, variables) is True
        assert evaluate_when(expr, {**variables, "done": True}) is False
        assert evaluate_when(expr, {**variables, "attempt": 3}) is False

    def test_and_inside_quotes_is_not_split(self):
        variables = {"note": "a and b"}
        assert evaluate_when("note == 'a and b'", variables) is True

    def test_run_when_valid_grammar_accepted(self):
        step = {"action": "wait", "params": {"duration": 1}, "run_when": "attempt < 2"}
        assert validate_steps_structured([step]) == []

    def test_run_when_invalid_grammar_rejected(self):
        step = {"action": "wait", "params": {"duration": 1}, "run_when": "attempt << 2"}
        errors = validate_steps_structured([step])
        assert any("run_when 表达式无效" in error for error in errors)

    def test_run_when_empty_rejected(self):
        errors = validate_steps_structured([{"action": "wait", "run_when": " "}])
        assert any("run_when" in error for error in errors)

    def test_legacy_plugin_field_accepted(self):
        # structured-v1 旧数据带 plugin（如 cases_analog_rig.json），执行前校验不得拒绝
        step = {"name": "s", "action": "analog_case", "plugin": "builtin",
                "params": {"scenario": "precheck"}}
        assert validate_steps_structured([step]) == []

    def test_run_when_survives_expansion(self):
        steps = expand_steps(
            [{"name": "body", "action": "wait", "params": {"duration": 1},
              "run_when": "attempt < 2"}],
            {},
        )
        assert steps[0]["run_when"] == "attempt < 2"


class TestDeviceVariables:
    """设备配置白名单注入（设计 §6.4）。"""

    def test_only_allowlisted_keys_are_injected(self):
        variables = device_variables({
            "device_type": "FXS",
            "fxs_port": 2,
            "password": "secret",
            "registrar": "192.0.2.1",
            "ua_id": "489999",
        })
        assert variables == {"device_type": "FXS", "fxs_port": 2}

    def test_non_dict_device_config_is_empty(self):
        assert device_variables(None) == {}
        assert device_variables("192.0.2.1") == {}

    def test_allowlist_does_not_contain_credentials(self):
        from app.engine.step_flow import DEVICE_VAR_ALLOWLIST

        assert DEVICE_VAR_ALLOWLIST.isdisjoint({"password", "registrar", "ua_id"})
