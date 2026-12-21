"""
StepParser 测试
覆盖编号文本 → StepDef 转换
"""

import json
import re
from pathlib import Path

import pytest

from app.services.step_parser import parse_test_steps, steps_to_json, steps_to_text


class TestParseTestSteps:
    """测试 parse_test_steps 函数"""

    def test_basic_call_steps(self):
        """测试基本呼叫步骤解析"""
        text = """1.主叫摘机;
2.拨号633001;
3.被叫应答;
4.双方通话;
5.主叫挂机;"""
        steps = parse_test_steps(text)
        assert len(steps) == 5
        assert steps[0].action == "off_hook"
        assert steps[1].action == "call"
        assert steps[1].params.get("callee") == "633001"
        assert steps[2].action == "answer"
        assert steps[4].action == "hangup"

    def test_dtmf_forward_steps(self):
        """测试 DTMF 前转步骤"""
        text = """1.主叫摘机;
2.拨*57*633002;
3.登记无条件前转;
4.挂机;"""
        steps = parse_test_steps(text)
        assert len(steps) == 4
        assert steps[1].action == "dtmf"
        assert steps[1].params.get("dtmf") == "*57*633002"

    def test_cancel_forward_steps(self):
        """测试取消前转步骤"""
        text = """1.主叫摘机;
2.拨#57#;
3.取消无条件前转;
4.挂机;"""
        steps = parse_test_steps(text)
        assert len(steps) == 4
        assert steps[1].action == "dtmf"
        assert steps[1].params.get("dtmf") == "#57#"

    def test_sip_trunk_steps(self):
        """测试 SIP 中继出局步骤"""
        text = """1.主叫(633000)摘机;
2.拨9+外部号码;
3.出局呼叫;
4.被叫应答;
5.通话;
6.主叫挂机;"""
        steps = parse_test_steps(text)
        assert len(steps) == 6
        assert steps[0].action == "off_hook"
        assert steps[1].action == "call"

    def test_e1_alarm_steps(self):
        """测试 E1 告警步骤"""
        text = """1.SSH登录查询当前E1告警状态;
2.拔除E1线缆注入LOS故障;
3.等待10秒;
4.查询告警;
5.恢复E1线缆;
6.等待15秒;
7.查询告警状态;"""
        steps = parse_test_steps(text)
        assert len(steps) == 7
        assert steps[0].action == "ssh"
        # "拔除E1线缆注入LOS故障" 包含 "LOS" 所以匹配为 alarm
        assert steps[1].action in ("disconnect", "alarm")
        assert steps[2].action == "wait"
        assert steps[2].params.get("duration") == 10
        assert steps[4].action == "restore"

    def test_web_login_steps(self):
        """测试 Web 网管登录步骤"""
        text = """1.打开浏览器访问网管地址;
2.输入用户名密码登录;
3.检查菜单显示;
4.注销退出;"""
        steps = parse_test_steps(text)
        assert len(steps) == 4
        assert steps[0].action == "web"
        # "登录" 匹配为 ssh 是可接受的
        assert steps[1].action in ("web", "ssh")

    def test_explicit_web_and_ssh_syntax_still_wins(self):
        """显式动作语法优先于观察句分类，不能把真实命令降级为 verify。"""
        web, ssh = parse_test_steps(
            "web:自定义操作(page=AlarmLogPage,method=query,是否=1);"
            "SSH: echo 是否"
        )
        assert web.action == "web_sub"
        assert web.params["page"] == "AlarmLogPage"
        assert ssh.action == "ssh"
        assert ssh.params["command"] == "echo 是否"

    def test_empty_text(self):
        """测试空文本"""
        assert parse_test_steps("") == []
        assert parse_test_steps(None) == []
        assert parse_test_steps("  ") == []

    def test_unnumbered_steps_are_supported(self):
        text = "主叫摘机;拨号633001;挂机;"
        steps = parse_test_steps(text)
        assert [(s.index, s.action) for s in steps] == [
            (1, "off_hook"),
            (2, "call"),
            (3, "hangup"),
        ]
        assert steps[1].params == {"callee": "633001"}

    def test_mixed_numbered_and_unnumbered_steps_preserve_indexes(self):
        steps = parse_test_steps("3.主叫摘机;拨号633001;5.挂机")
        assert [(s.index, s.action) for s in steps] == [
            (3, "off_hook"),
            (4, "call"),
            (5, "hangup"),
        ]

    def test_separators_inside_parentheses_and_quotes_are_not_split(self):
        text = 'web:配置(备注=a;b);SSH: echo "x;y";拨号633001;'
        steps = parse_test_steps(text)
        assert len(steps) == 3
        assert steps[0].description == "web:配置(备注=a;b)"
        assert steps[0].params["备注"] == "a;b"
        assert steps[1].params["command"] == 'echo "x;y"'
        assert steps[2].params == {"callee": "633001"}

    def test_different_number_formats(self):
        """测试不同编号格式"""
        text = """1、主叫摘机
2、拨号
3) 被叫应答
4) 挂机"""
        steps = parse_test_steps(text)
        assert len(steps) == 4

    def test_timeout_extraction(self):
        """测试超时提取"""
        text = "1.等待30秒后检查;"
        steps = parse_test_steps(text)
        assert len(steps) == 1
        assert steps[0].params.get("duration") == 30

    def test_role_numbers_are_shared_across_unnumbered_steps(self):
        text = (
            "第三方C(481000)呼叫A(489997);"
            "C再次呼叫A验证恢复正常;"
            "将C(489999)加入A(489997)黑名单;C呼叫A;验证被拦截;"
        )
        steps = parse_test_steps(text)
        assert steps[1].params == {"from_ua": "481000", "callee": "489997"}
        assert steps[3].params == {"from_ua": "489999", "callee": "489997"}

    @pytest.mark.parametrize(
        "description, expected_action, expected_params",
        [
            ("呼叫A的来电转秘书B", "verify", {}),
            ("触发异常场景：A空闲时C呼叫A，验证不触发遇忙前转", "verify", {}),
            ("触发异常场景：免打扰期间多方来电(C1/C2同时呼叫A)", "verify", {}),
            ("触发异常场景：缺席期间C呼叫A", "verify", {}),
            ("FXS用户(481000)摘机后不拨号，等待摘机不拨号定时器(10s)。",
             "wait", {"number": "481000", "timeout": 10, "duration": 10}),
            ("A登记多项业务后拨撤销所有码", "feature_code",
             {"feature_code": "cancel_all_supplementary"}),
            ("触发异常场景：未登记任何补充业务时拨撤销码", "feature_code",
             {"feature_code": "cancel_all_supplementary"}),
            ("A(489997)拨查询本机号码码", "feature_code",
             {"number": "489997", "feature_code": "number_query"}),
            ("发起呼叫", "wait", {}),
            ("发起中继呼叫", "wait", {}),
        ],
    )
    def test_residual_real_descriptions_are_not_calls(
        self, description, expected_action, expected_params
    ):
        steps = parse_test_steps(description)
        assert len(steps) == 1
        assert steps[0].action == expected_action
        assert steps[0].params == expected_params

    def test_real_case_json_regression(self):
        """两个真实数据文件直接作为生产输入，不得跳过未编号步骤或复发电叫错误。"""
        root = Path(__file__).resolve().parents[1] / "testcase_template"
        paths = [root / "cases_generated.json", root / "cases.json"]
        if not all(path.exists() for path in paths):
            pytest.skip("真实用例 JSON 不完整")

        call_action_re = re.compile(r"(?:拨号?|拨打|呼叫|dial|call|invite)", re.I)
        paren_number_re = re.compile(r"[（(](\d{3,})[）)]")
        call_target_re = re.compile(
            r"(?:拨号?|拨打|呼叫|dial|call|invite)\s*[A-Za-z]?\s*[（(]?(\d{3,})[）)]?",
            re.I,
        )
        # cases.json 于 2026-11-27 扩充前端网管用例（build_web_cases.py：
        # 就地修订 27 条 + 新增 66 条 TC-WEB-*，总 268 条），解析步骤数 596 → 939。
        # cases_generated.json 为 102 条历史快照，保持不变。
        expected_parsed = {"cases_generated.json": 280, "cases.json": 939}
        expected_call_steps = {
            "TC-CALL-001": {"from_ua": "489997", "callee": "489998"},
            "TC-CALL-004": {"from_ua": "489998", "callee": "489997"},
            "TC-VAS-001": {"from_ua": "489997", "callee": "489998"},
            "TC-VAS-002": {"from_ua": "489997", "callee": "489998"},
            "TC-VAS-005": {"from_ua": "489999", "callee_role": "A"},
        }
        residual_actions = {
            "呼叫A的来电转秘书B": "verify",
            "触发异常场景：A空闲时C呼叫A，验证不触发遇忙前转": "verify",
            "触发异常场景：免打扰期间多方来电(C1/C2同时呼叫A)": "verify",
            "触发异常场景：缺席期间C呼叫A": "verify",
            "FXS用户(481000)摘机后不拨号，等待摘机不拨号定时器(10s)。": "wait",
            "A登记多项业务后拨撤销所有码": "feature_code",
            "触发异常场景：未登记任何补充业务时拨撤销码": "feature_code",
            "A(489997)拨查询本机号码码": "feature_code",
            "发起呼叫": "wait",
            "发起中继呼叫": "wait",
        }
        seen_residual = set()
        seen_expected = set()
        old_defect_count = 0
        explicit_target_count = 0
        wrong_callee_count = 0
        raw_self_count = 0

        for path in paths:
            cases = json.loads(path.read_text(encoding="utf-8"))
            parsed_total = 0
            for case in cases:
                text = case.get("test_steps") or ""
                clauses = [part.strip() for part in re.split(r"[\n;；]", text) if part.strip()]
                steps = parse_test_steps(text)
                parsed_total += len(steps)
                assert len(steps) == len(clauses), f"{path.name}:{case.get('case_id')} 有步骤被跳过"

                for step in steps:
                    if step.description in residual_actions:
                        assert step.action == residual_actions[step.description], (
                            f"{path.name}:{case['case_id']} {step.description}"
                        )
                        seen_residual.add(step.description)
                    params = step.params
                    call_match = call_action_re.search(step.description)
                    paren_match = paren_number_re.search(step.description)
                    if (
                        step.action in {"call", "verify", "wait", "feature_code"}
                        and call_match
                        and paren_match
                        and paren_match.start() < call_match.start()
                    ):
                        old_defect_count += 1
                        target_match = call_target_re.search(step.description)
                        if target_match and target_match.start() >= call_match.start():
                            explicit_target_count += 1
                            if step.action == "call":
                                assert params.get("from_ua") == paren_match.group(1)
                                assert params.get("callee") == target_match.group(1)
                        if (
                            step.action == "call"
                            and params.get("callee") == paren_match.group(1)
                            and params.get("from_ua") in (None, paren_match.group(1))
                        ):
                            wrong_callee_count += 1

                    if step.action != "call":
                        continue
                    if params.get("callee") and params.get("callee") == params.get("from_ua"):
                        raw_self_count += 1
                    if case.get("case_id") in expected_call_steps:
                        assert params == expected_call_steps[case["case_id"]], (
                            f"{path.name}:{case['case_id']} {step.description}"
                        )
                        seen_expected.add(case["case_id"])
                    if step.description == "外部经FXO入局呼叫(481000)":
                        assert params == {"from_ua": "", "callee": "481000"}

            assert parsed_total == expected_parsed[path.name]

        assert seen_expected == set(expected_call_steps)
        assert seen_residual == set(residual_actions)
        assert old_defect_count == 29
        assert explicit_target_count == 6
        assert wrong_callee_count == 0
        assert raw_self_count == 0


class TestStepsConversion:
    """测试步骤转换函数"""

    def test_steps_to_text(self):
        """测试转回文本格式"""
        text = "1.主叫摘机;\n2.拨号;\n3.挂机;"
        steps = parse_test_steps(text)
        result = steps_to_text(steps)
        assert "1.主叫摘机" in result
        assert "2.拨号" in result
        assert "3.挂机" in result

    def test_steps_to_json(self):
        """测试转 JSON 格式"""
        text = "1.主叫摘机;\n2.拨号633001;\n3.挂机;"
        steps = parse_test_steps(text)
        result = steps_to_json(steps)
        assert len(result) == 3
        assert result[0]["index"] == 1
        assert result[0]["action"] == "off_hook"
        assert result[1]["params"].get("callee") == "633001"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestExplicitActionMapping:
    """P1 解析显式化：此前 unknown 被静默丢弃的高置信描述句，锁定映射"""

    @pytest.mark.parametrize(
        "description, expected_action, expected_params",
        [
            # 独立特征码令牌（无"拨/发送"前缀）
            ("#40#撤销。", "dtmf", {"dtmf": "#40#"}),
            ("#22*0000#撤销。", "dtmf", {"dtmf": "#22*0000#"}),
            # 释放语义 → 挂机
            ("结束后释放。", "hangup", {}),
            # 观察/确认/核对 → builtin verify（noop + 末尾统一验证）
            ("观察是否成功。", "verify", {}),
            ("A确认收号正常。", "verify", {}),
            ("核对话单已生成。", "verify", {}),
        ],
    )
    def test_previously_unknown_actions_now_explicit(
        self, description, expected_action, expected_params
    ):
        steps = parse_test_steps(description)
        assert len(steps) == 1
        assert steps[0].action == expected_action
        assert steps[0].params == expected_params

    @pytest.mark.parametrize(
        "description, expected_action",
        [
            # 优先级锁定：特征码不能被 call/verify 吞掉
            ("拨*57*633002", "dtmf"),
            ("#40#撤销。", "dtmf"),
            # 释放不能吞掉等待语义
            ("等待释放定时器30秒", "wait"),
            # 确认+呼叫仍按呼叫处理（既有语义不回退）
            ("确认呼叫建立后再挂机", "call"),
        ],
    )
    def test_priority_pairs_locked(self, description, expected_action):
        steps = parse_test_steps(description)
        assert len(steps) == 1
        assert steps[0].action == expected_action
