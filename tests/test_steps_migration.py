"""
steps JSON → test_steps 编号文本 迁移转换器测试。

覆盖 scripts/migrate_steps_json_to_text.py 的纯转换函数：
- description 齐全/缺失时的转换；
- plugin/action/params 映射表（含参数不足计 lossy）；
- structured-v1 标记跳过 / 空值跳过 / 非列表跳过；
- TODO 行（lossy）不触发 StepParser 动作误识别（防执行副作用）；
- 生成文本可被 StepParser 重新解析为原动作（round-trip）；
- 行级判定与幂等语义。

不连 DB（DB 模式在脚本 main 内按需 import）。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from app.services.step_parser import parse_test_steps

_SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent / "scripts" / "migrate_steps_json_to_text.py"
)


def _load_script():
    """以独立模块加载迁移脚本（scripts/ 无 __init__.py，且脚本须 import 安全）。"""
    spec = importlib.util.spec_from_file_location("migrate_steps_json_to_text", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses 解析注解时需要 sys.modules 可查
    spec.loader.exec_module(module)
    return module


mig = _load_script()


class TestConvertStepsJsonBasics:
    """基础转换行为"""

    def test_description_full(self):
        """description 齐全 → "i.<description>" 换行拼接"""
        steps = [
            {"name": "step_1", "description": "主叫摘机", "plugin": "builtin", "action": "off_hook", "params": {}},
            {"name": "step_2", "description": "拨号633001", "plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}},
        ]
        outcome = mig.convert_steps_json(steps)
        assert outcome.text == "1.主叫摘机\n2.拨号633001"
        assert outcome.lossy_count == 0
        assert outcome.total_steps == 2
        assert outcome.skip_reason is None

    def test_description_missing_uses_params_mapping(self):
        """description 缺失 → 按 plugin/action/params 反查"""
        steps = [{"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}}]
        outcome = mig.convert_steps_json(steps)
        assert outcome.text == "1.呼叫633001"
        assert outcome.lossy_count == 0

    def test_mixed_description_and_mapping(self):
        """有 description 用 description，缺失的步骤走映射，两者混排编号连续"""
        steps = [
            {"description": "主叫摘机", "plugin": "builtin", "action": "off_hook", "params": {}},
            {"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}},
            {"description": "双方通话", "plugin": "builtin", "action": "wait", "params": {"duration": 30}},
            {"plugin": "SipTerminal", "action": "hangup", "params": {}},
        ]
        outcome = mig.convert_steps_json(steps)
        assert outcome.text == "1.主叫摘机\n2.呼叫633001\n3.双方通话\n4.挂机"
        assert outcome.lossy_count == 0
        assert outcome.total_steps == 4

    def test_empty_steps_variants_skip(self):
        """None / [] / {} / 空串 → 跳过"""
        for empty in (None, [], {}, "", "   "):
            outcome = mig.convert_steps_json(empty)
            assert outcome.text is None
            assert outcome.skip_reason == "empty"

    def test_structured_v1_marker_skipped(self):
        """{"format":"structured-v1"} 为结构化编排数据，跳过不迁移"""
        steps = {
            "format": "structured-v1",
            "steps": [{"plugin": "SipTerminal", "action": "call", "params": {}}],
        }
        outcome = mig.convert_steps_json(steps)
        assert outcome.text is None
        assert outcome.skip_reason == "structured-v1"

    def test_unrecognized_shape_skipped(self):
        """非列表、非 structured-v1 形态 → 跳过不猜"""
        outcome = mig.convert_steps_json({"some": "dict"})
        assert outcome.text is None
        assert outcome.skip_reason == "unrecognized"

    def test_non_dict_entry_is_lossy(self):
        """列表里混入非字典元素 → TODO lossy 行"""
        outcome = mig.convert_steps_json(["just a string"])
        assert outcome.lossy_count == 1
        assert "TODO" in outcome.text

    def test_per_step_structured_v1_is_lossy(self):
        """单步内出现 structured-v1 标记（数据混入）→ TODO lossy 行"""
        steps = [{"format": "structured-v1", "steps": []}]
        outcome = mig.convert_steps_json(steps)
        assert outcome.lossy_count == 1
        assert "TODO" in outcome.text


class TestParamTextMapping:
    """plugin/action/params → 近似文本映射表"""

    @pytest.mark.parametrize(
        "steps, expected_text",
        [
            # call：callee 优先
            (
                [{"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}}],
                "1.呼叫633001",
            ),
            # call：to_uri 用户部分兜底
            (
                [{"plugin": "SipTerminal", "action": "call", "params": {"to_uri": "sip:633002@198.51.100.6"}}],
                "1.呼叫633002",
            ),
            # call：显式 from_ua
            (
                [{"plugin": "SipTerminal", "action": "call", "params": {"from_ua": "633000", "callee": "633001"}}],
                "1.主叫(633000)呼叫633001",
            ),
            # answer / hangup：固定文案
            (
                [{"plugin": "SipTerminal", "action": "answer", "params": {}}],
                "1.被叫应答",
            ),
            (
                [{"plugin": "SipTerminal", "action": "hangup", "params": {}}],
                "1.挂机",
            ),
            # answer / hangup：显式 ua_id（括号数字按动作归 ua_id）
            (
                [{"plugin": "SipTerminal", "action": "answer", "params": {"ua_id": "633002"}}],
                "1.被叫应答(633002)",
            ),
            (
                [{"plugin": "SipTerminal", "action": "hangup", "params": {"ua_id": "633000"}}],
                "1.挂机(633000)",
            ),
            # wait：秒数
            (
                [{"plugin": "builtin", "action": "wait", "params": {"duration": 5}}],
                "1.等待5秒",
            ),
            # register：分机
            (
                [{"plugin": "SipTerminal", "action": "register", "params": {"extension": "633000"}}],
                "1.注册分机633000",
            ),
            # dtmf：功能码
            (
                [{"plugin": "SipTerminal", "action": "dtmf", "params": {"digits": "*57*633002"}}],
                "1.拨*57*633002",
            ),
            # ssh：命令
            (
                [{"plugin": "SshPlugin", "action": "execute", "params": {"command": "asterisk -rx 'sip show peers'"}}],
                "1.SSH: asterisk -rx 'sip show peers'",
            ),
            # web navigate：URL
            (
                [{"plugin": "WebPage", "action": "navigate", "params": {"url": "http://198.51.100.14/login"}}],
                "1.打开页面 http://198.51.100.14/login",
            ),
            # transfer：目标
            (
                [{"plugin": "SipTerminal", "action": "transfer", "params": {"target": "634998"}}],
                "1.转接至634998",
            ),
            # off_hook / disconnect / cancel
            (
                [{"plugin": "builtin", "action": "off_hook", "params": {}}],
                "1.主叫摘机",
            ),
            (
                [{"plugin": "SipTerminal", "action": "disconnect", "params": {}}],
                "1.挂机",
            ),
            (
                [{"plugin": "SipTerminal", "action": "cancel", "params": {}}],
                "1.取消",
            ),
        ],
    )
    def test_mapping(self, steps, expected_text):
        outcome = mig.convert_steps_json(steps)
        assert outcome.text == expected_text
        assert outcome.lossy_count == 0

    @pytest.mark.parametrize(
        "steps",
        [
            # call：无被叫信息
            [{"plugin": "SipTerminal", "action": "call", "params": {"from_ua": "633000"}}],
            # wait：无时长
            [{"plugin": "builtin", "action": "wait", "params": {}}],
            # register：无分机
            [{"plugin": "SipTerminal", "action": "register", "params": {}}],
            # ssh：无命令
            [{"plugin": "SshPlugin", "action": "execute", "params": {"host": "198.51.100.6"}}],
            # transfer：无目标
            [{"plugin": "SipTerminal", "action": "transfer", "params": {}}],
            # 未映射的 plugin/action（如 register_forward/unregister/PBXWeb）
            [{"plugin": "SipTerminal", "action": "register_forward", "params": {"target": "634998"}}],
            [{"plugin": "SipTerminal", "action": "unregister", "params": {}}],
            [{"plugin": "PBXWeb", "action": "pbx_login", "params": {}}],
            [{"plugin": "builtin", "action": "verify", "params": {}}],
        ],
    )
    def test_lossy_todo_line(self, steps):
        """参数不足或未映射 → TODO 行 + lossy 计数"""
        outcome = mig.convert_steps_json(steps)
        assert outcome.lossy_count == 1
        assert outcome.text.startswith("1.[TODO 无法自动转换 plugin=")
        assert "action=" in outcome.text
        assert len(outcome.lossy_details) == 1


class TestTodoLineParserSafety:
    """TODO 行必须是"惰性"的：被 StepParser 解析为 unknown，不会触发真实设备动作。"""

    def test_todo_line_parses_to_unknown(self):
        """TODO 行含英文 plugin/action 名也不得匹配到任何可执行动作"""
        outcome = mig.convert_steps_json(
            [
                {"plugin": "SshPlugin", "action": "execute", "params": {}},
                {"plugin": "PBXWeb", "action": "pbx_call_page_method", "params": {}},
                {"plugin": "UnknownPlugin", "action": "do_call", "params": {}},
            ]
        )
        assert outcome.lossy_count == 3
        parsed = parse_test_steps(outcome.text)
        for step in parsed:
            assert step.action == "unknown", (
                f"TODO 行被误解析为可执行动作 {step.action}: {step.description}"
            )

    def test_todo_line_is_fullwidth(self):
        """TODO 行中的 plugin/action 值转全角（防关键词误匹配）"""
        outcome = mig.convert_steps_json([{"plugin": "SshPlugin", "action": "execute", "params": {}}])
        assert "ＳｓｈＰｌｕｇｉｎ" in outcome.text


class TestRoundTrip:
    """生成文本可被 StepParser 重新解析为同一动作（引擎可消费）。"""

    def _parse(self, text):
        return {step.index: step for step in parse_test_steps(text)}

    @pytest.mark.parametrize(
        "steps, expected_action, expected_params",
        [
            ([{"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}}],
             "call", {"callee": "633001"}),
            ([{"plugin": "SipTerminal", "action": "call",
               "params": {"from_ua": "633000", "callee": "633001"}}],
             "call", {"callee": "633001", "from_ua": "633000"}),
            ([{"plugin": "SipTerminal", "action": "answer", "params": {}}], "answer", {}),
            ([{"plugin": "SipTerminal", "action": "answer", "params": {"ua_id": "633002"}}],
             "answer", {"ua_id": "633002"}),
            ([{"plugin": "SipTerminal", "action": "hangup", "params": {}}], "hangup", {}),
            ([{"plugin": "builtin", "action": "wait", "params": {"duration": 5}}],
             "wait", {"duration": 5}),
            ([{"plugin": "SipTerminal", "action": "register", "params": {"extension": "633000"}}],
             "register", {"number": "633000"}),
            ([{"plugin": "SipTerminal", "action": "dtmf", "params": {"digits": "*57*633002"}}],
             "dtmf", {"dtmf": "*57*633002"}),
            ([{"plugin": "SshPlugin", "action": "execute",
               "params": {"command": "asterisk -rx 'sip show peers'"}}],
             "ssh", {"command": "asterisk -rx 'sip show peers'"}),
            ([{"plugin": "SipTerminal", "action": "transfer", "params": {"target": "634998"}}],
             "transfer", {"target": "634998"}),
            ([{"plugin": "builtin", "action": "off_hook", "params": {}}], "off_hook", {}),
            ([{"plugin": "SipTerminal", "action": "cancel", "params": {}}], "cancel", {}),
        ],
        ids=[
            "call",
            "call_with_from_ua",
            "answer",
            "answer_with_ua_id",
            "hangup",
            "wait",
            "register",
            "dtmf",
            "ssh",
            "transfer",
            "off_hook",
            "cancel",
        ],
    )
    def test_round_trip(self, steps, expected_action, expected_params):
        parsed = self._parse(mig.convert_steps_json(steps).text)
        assert parsed[1].action == expected_action
        for key, value in expected_params.items():
            assert parsed[1].params.get(key) == value

    def test_mixed_case_round_trip_actions(self):
        """完整用例：所有非 TODO 步骤解析后的动作与原 JSON action 一致"""
        steps = [
            {"plugin": "SipTerminal", "action": "register", "params": {"extension": "633000"}},
            {"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}},
            {"plugin": "SipTerminal", "action": "answer", "params": {}},
            {"plugin": "builtin", "action": "wait", "params": {"duration": 10}},
            {"plugin": "SipTerminal", "action": "hangup", "params": {}},
        ]
        expected_actions = ["register", "call", "answer", "wait", "hangup"]
        outcome = mig.convert_steps_json(steps)
        parsed = parse_test_steps(outcome.text)
        assert [s.action for s in parsed] == expected_actions


class TestNeedsMigrationAndIdempotency:
    """行级判定与幂等语义"""

    def test_needs_migration_true(self):
        assert mig.needs_migration([{"plugin": "SipTerminal", "action": "call", "params": {}}], None)
        assert mig.needs_migration([{"plugin": "SipTerminal", "action": "call", "params": {}}], "")
        assert mig.needs_migration([{"plugin": "SipTerminal", "action": "call", "params": {}}], "   ")

    def test_needs_migration_false(self):
        assert not mig.needs_migration([], None)
        assert not mig.needs_migration(None, None)
        assert not mig.needs_migration({}, None)
        # test_steps 非空 → 不迁移（幂等关键）
        assert not mig.needs_migration([{"plugin": "SipTerminal", "action": "call", "params": {}}], "1.呼叫633001")
        # structured-v1 也跳过
        assert not mig.needs_migration({"format": "structured-v1", "steps": []}, "")

    def test_convert_twice_is_stable(self):
        """同一输入重复转换结果一致（纯函数确定性）"""
        steps = [
            {"description": "主叫摘机", "plugin": "builtin", "action": "off_hook", "params": {}},
            {"plugin": "SshPlugin", "action": "execute", "params": {}},  # lossy
        ]
        first = mig.convert_steps_json(steps)
        second = mig.convert_steps_json(steps)
        assert first.text == second.text
        assert first.lossy_count == second.lossy_count

    def test_after_apply_row_no_longer_matches(self):
        """模拟 apply：test_steps 写入后，该行不再命中 needs_migration（幂等）"""
        steps = [{"plugin": "SipTerminal", "action": "call", "params": {"callee": "633001"}}]
        assert mig.needs_migration(steps, None)
        outcome = mig.convert_steps_json(steps)
        # 模拟写库后的行
        assert not mig.needs_migration(steps, outcome.text)

    def test_structured_v1_survives_recheck(self):
        """structured-v1 在 apply 检查里也不被视为可迁移（给结构化编排 agent 留数据）"""
        steps = {"format": "structured-v1", "steps": [{"plugin": "SipTerminal", "action": "call"}]}
        outcome = mig.convert_steps_json(steps)
        assert outcome.text is None


class TestNormalizeCaseList:
    """JSON 文件内容规整"""

    def test_list_input(self):
        cases = mig.normalize_case_list([{"case_id": "TC-1", "steps": []}])
        assert len(cases) == 1

    def test_wrapper_dict_input(self):
        cases = mig.normalize_case_list({"cases": [{"case_id": "TC-1"}]})
        assert len(cases) == 1

    def test_single_dict_input(self):
        cases = mig.normalize_case_list({"case_id": "TC-1"})
        assert len(cases) == 1

    def test_invalid_input(self):
        assert mig.normalize_case_list("not a list") == []
        assert mig.normalize_case_list(None) == []
