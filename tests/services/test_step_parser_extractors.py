"""步骤参数提取表单元测试（M7）

拆分前后的 _extract_params 已对比确认一致：304 条真实用例、859 个真实步骤 × 26 种动作、
20000 条随机描述，零差异（见测试说明 M7 节）。这里覆盖提取表本身与各提取器。
"""

import pytest

from app.services import step_parser as sp
from app.services.step_parser import (
    PARAM_EXTRACTORS,
    _extract_params,
    extract_dtmf_digits,
    infer_read_only_ssh_command,
    is_safe_read_only_ssh_command,
    parse_test_steps,
)

pytestmark = pytest.mark.unit


def test_extractor_table_order_is_stable():
    """提取顺序有语义（后面的提取器会覆盖前面写入的字段），改动需同步测试"""
    names = [fn.__name__ for _, fn in PARAM_EXTRACTORS]
    assert names == [
        "_extract_paren_kv",
        "_extract_number",
        "_extract_dtmf",
        "_extract_feature_code",
        "_extract_transfer_target",
        "_extract_forward_target",
        "_extract_timeout",
        "_extract_wait_duration",
        "_extract_expected_status",
        "_defaults_expect_timeout",
        "_defaults_expect_4xx",
        "_defaults_expect_busy",
        "_extract_ssh_command",
        "_extract_web_url",
        "_extract_web_sub",
    ]


@pytest.mark.parametrize(
    "description, action, expected",
    [
        ("主叫摘机", "off_hook", {}),
        ("拨号633001", "call", {"callee": "633001"}),
        ("被叫(633001)应答", "answer", {"ua_id": "633001"}),
        ("主叫(633000)摘机", "off_hook", {"number": "633000"}),
        ("号码 633002 挂机", "hangup", {"number": "633002"}),
        # 号码在"拨打"之前，NUMBER_PATTERNS 匹配不到（现有行为）
        ("主叫 633000 拨打", "call", {}),
        ("登录(user=admin, pwd=1)", "register", {"user": "admin", "pwd": "1"}),
        ("拨*57*634998#", "dtmf", {"dtmf": "*57*634998#"}),
        ("A(489997)拨查询本机号码码", "feature_code",
         {"number": "489997", "feature_code": "number_query"}),
        ("A登记多项业务后拨撤销所有码", "feature_code",
         {"feature_code": "cancel_all_supplementary"}),
        ("A转接B至C(634998)", "transfer", {"ua_id": "634998", "target": "634998"}),
        ("A 转接至 634999", "transfer", {"target": "634999"}),
        ("登记前转*57*634998#", "register_forward", {"target": "634998"}),
        ("前转到 634999", "forward", {"target": "634999"}),
        ("双方通话30秒", "wait", {"timeout": 30, "duration": 30}),
        ("期望收到 503", "expect_status", {"expected_status": "503"}),
        ("振铃超时", "expect_timeout", {"timeout": 30, "expected_end_reason": "TIMEOUT"}),
        ("等待 60 秒不应答", "expect_timeout", {"timeout": 60, "expected_end_reason": "TIMEOUT"}),
        ("拨号空号", "expect_4xx", {"expected_status": "404", "expected_end_reason": "NOT_FOUND"}),
        ("被叫忙", "expect_busy", {"expected_status": "486", "expected_end_reason": "BUSY"}),
        ("SSH: ls -l /tmp", "ssh", {"command": "ls -l /tmp"}),
        ("ssh cat /etc/hosts", "ssh", {"command": "cat /etc/hosts"}),
        ("SSH 执行命令：show version", "ssh", {"command": "show version"}),
        ("执行命令：show version", "ssh", {"command": "show version"}),
        ("SSH(command=echo ok)", "ssh", {"command": "echo ok"}),
        ("SSH: asterisk -rx 'sip show peers'", "ssh",
         {"command": "asterisk -rx 'sip show peers'"}),
        ("SSH登录查询当前E1告警状态", "ssh", {"command": "show alarms"}),
        ("SSH查询告警(应上报LOS)", "ssh", {"command": "show alarms"}),
        ("SSH查看系统状态", "ssh", {"command": "show system status"}),
        ("SSH查询进程状态", "ssh", {"command": "ps -ef"}),
        ("SSH检查端口状态", "ssh", {"command": "ss -lntp"}),
        ("SSH: reboot", "ssh", {}),
        ("SSH执行命令清除历史告警日志", "ssh", {}),
        ("发送DTMF 1234", "dtmf", {"dtmf": "1234"}),
        ("DTMF：*123#", "dtmf", {"dtmf": "*123#"}),
        ("DTMF(1234)", "dtmf", {"dtmf": "1234"}),
        ("打开 http://198.51.100.45/pbx 网管", "web", {"url": "http://198.51.100.45/pbx"}),
        ("web:添加号码(号码=633000,密码=,端口=1-0)", "web_sub",
         {"sub_action": "添加号码", "号码": "633000", "密码": "", "端口": "1-0"}),
        ("web:应用", "web_sub", {"sub_action": "应用"}),
        ("Web网管打开号码配置页面", "web_sub", {"sub_action": "登录", "page_name": "号码配置"}),
        ("Web登录网管", "web_sub", {"sub_action": "登录"}),
        ("Web配置路由", "web_sub", {"sub_action": "登录"}),
    ],
)
def test_extract_params(description, action, expected):
    assert _extract_params(description, action) == expected


def test_extractor_only_runs_for_its_actions():
    # dtmf 提取器只对 dtmf 动作执行
    assert "dtmf" not in _extract_params("拨*57*634998#", "call")
    # 期望默认值只对对应的异常分支动作写入
    assert "expected_status" not in _extract_params("被叫忙", "call")


@pytest.mark.parametrize(
    "command",
    [
        "show version",
        "ls -l /tmp",
        "ping -c 4 192.0.2.1",
        "ip addr show",
        "systemctl status sshd",
        "asterisk -rx 'sip show peers'",
        'echo "x;y"',
    ],
)
def test_safe_read_only_ssh_commands_are_accepted(command):
    assert is_safe_read_only_ssh_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "reboot",
        "rm -rf /tmp/evidence",
        "cat /etc/hosts; rm -f /tmp/x",
        "show version | tee /tmp/x",
        "echo $(whoami)",
        "ip addr add 192.0.2.1/24 dev eth0",
        "systemctl restart sshd",
        "find /tmp -fprintf /tmp/evidence '%p'",
        "asterisk -rx 'sip show peers; core stop now'",
    ],
)
def test_write_or_shell_compound_ssh_commands_are_rejected(command):
    assert is_safe_read_only_ssh_command(command) is False


def test_semantic_ssh_mapping_never_guesses_write_operations():
    assert infer_read_only_ssh_command("SSH登录查询当前E1告警状态") == "show alarms"
    assert infer_read_only_ssh_command("SSH执行系统校时命令") is None
    assert infer_read_only_ssh_command("SSH执行命令清除历史告警日志") is None


def test_dtmf_protocol_description_has_no_payload():
    assert extract_dtmf_digits("SIU支持DTMF、FSK来电显示协议") is None
    assert extract_dtmf_digits("发送DTMF：*123#") == "*123#"


@pytest.mark.parametrize(
    "description, expected",
    [
        # K-1：呼叫/拨打后的号码是被叫，呼叫前的括号号码是主叫 UA
        ("第三方C(631000)呼叫A(634997)", {"from_ua": "631000", "callee": "634997"}),
        ("A(634997)呼叫B(634999)", {"from_ua": "634997", "callee": "634999"}),
        ("A（631000）拨打B（634997）", {"from_ua": "631000", "callee": "634997"}),
        ("A(631000) 呼叫 634997", {"from_ua": "631000", "callee": "634997"}),
        ("A(631000)呼叫B(634997)，C(634998)振铃", {"from_ua": "631000", "callee": "634997"}),
        ("A(631000)dial B(634997)", {"from_ua": "631000", "callee": "634997"}),
        # INVITE 与“向B(number)发起”格式：动作词前同时出现 A/B 号码
        ("A(489997)向B(489998)发起INVITE", {"from_ua": "489997", "callee": "489998"}),
        # 首个括号是被叫 B 时，按 A/B 角色纠正，不能一律当作 from_ua
        ("B(489997)忙线时，A(489998)向其发起呼叫。", {"from_ua": "489998", "callee": "489997"}),
        ("B(489998)振铃，同组A(489997)拨同组代接码接听B来电。", {"from_ua": "489997", "callee": "489998"}),
        ("B(489998)振铃，A(489997)拨指定代接码+ B号码代接。", {"from_ua": "489997", "callee": "489998"}),
        # 主叫/被叫标签优先于位置与 A/B 约定
        ("主叫A(489997)呼叫被叫B(489998)", {"from_ua": "489997", "callee": "489998"}),
        ("被叫B(489998)振铃，主叫A(489997)呼叫B", {"from_ua": "489997", "callee": "489998"}),
        ("主叫(489997)呼叫被叫(489998)", {"from_ua": "489997", "callee": "489998"}),
        ("B(489997)呼叫A(489998)", {"from_ua": "489997", "callee": "489998"}),
        # 入局呼叫没有已注册主叫；显式空 from_ua，禁止回退成用例主叫
        ("外部经FXO入局呼叫(481000)", {"from_ua": "", "callee": "481000"}),
        # 目标只有角色没有号码时交给 StepResolver 结合用例 A/B 号码解析
        ("非白名单C(489999)呼叫A被拒，B呼叫放行。", {"from_ua": "489999", "callee_role": "A"}),
        ("第三方C用481000呼叫A", {"from_ua": "481000", "callee_role": "A"}),
        ("A忙时C用481000呼叫A", {"from_ua": "481000", "callee_role": "A"}),
        # 被叫括号紧随动作时仍作为 callee，不能误判为 from_ua
        ("A呼叫B(634997)", {"callee": "634997"}),
        ("呼叫(634997)", {"callee": "634997"}),
        # 无括号普通描述保持原行为；只有主叫括号时不能回退把主叫当被叫
        ("A呼叫B", {}),
        ("A拨打634997", {"callee": "634997"}),
        ("A(631000)呼叫B", {"from_ua": "631000"}),
        # 单个括号且无呼叫动词时保持原有 callee 语义
        ("(633001)", {"callee": "633001"}),
    ],
)
def test_call_number_priority_and_caller_ua(description, expected):
    assert _extract_params(description, "call") == expected


@pytest.mark.parametrize(
    "description, action, expected",
    [
        ("A(631000)拨*57*634997#", "dtmf", {"ua_id": "631000", "dtmf": "*57*634997#"}),
        ("登记前转*57*634998#", "register_forward", {"target": "634998"}),
        ("A(631000)前转到B(634997)", "forward", {"number": "631000", "target": "634997"}),
    ],
)
def test_dtmf_and_forward_extraction_does_not_regress(description, action, expected):
    assert _extract_params(description, action) == expected


def test_parse_k1_step_end_to_end():
    steps = parse_test_steps("1.第三方C(631000)呼叫A(634997);")
    assert len(steps) == 1
    assert steps[0].action == "call"
    assert steps[0].params == {"from_ua": "631000", "callee": "634997"}


def test_paren_number_routing_by_action():
    assert sp._extract_params("(633001)", "dtmf") == {"ua_id": "633001"}
    assert sp._extract_params("(633001)", "call") == {"callee": "633001"}
    assert sp._extract_params("(633001)", "verify") == {"number": "633001"}


def test_parse_test_steps_end_to_end():
    steps = parse_test_steps("1.主叫(633000)摘机;\n2.拨号633001;\n3.被叫应答;\n4.双方通话5秒;\n5.主叫挂机;")
    assert [(s.index, s.action) for s in steps] == [
        (1, "off_hook"),
        (2, "call"),
        (3, "answer"),
        (4, "wait"),
        (5, "hangup"),
    ]
    assert steps[1].params == {"callee": "633001"}
    assert steps[3].params == {"timeout": 5, "duration": 5}
