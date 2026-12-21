"""步骤预检（step_preview）单元测试

覆盖：空文本、可执行步骤零问题、各类 issue 命中/不命中、
观察类 unknown 的 info 判定、自呼叫保护归类、web 子动作映射提示。
"""

import pytest

from app.engine.step_preview import preview_steps, step_warnings_payload

pytestmark = pytest.mark.unit


def _codes(preview: dict) -> list[str]:
    return [i["code"] for s in preview["steps"] for i in s["issues"]]


def _step_issues(preview: dict, index: int) -> list[dict]:
    step = next(s for s in preview["steps"] if s["index"] == index)
    return step["issues"]


def test_empty_text_returns_empty_preview():
    for text in ("", "   ", None):
        preview = preview_steps(text)
        assert preview == {"steps": [], "summary": {}, "warnings": []}


def test_executable_basic_call_has_no_issues():
    text = "1.主叫(633000)摘机;2.拨号633001;3.被叫(633001)应答;4.主叫挂机"
    preview = preview_steps(text, caller_number="633000", callee_number="633001")
    assert preview["steps"], "应解析出步骤"
    assert preview["warnings"] == []
    assert preview["summary"] == {}
    assert all(s["ok"] for s in preview["steps"])
    # 动作应映射到插件
    plugins = {s["action"]: s["plugin"] for s in preview["steps"]}
    assert plugins["call"] == "SipTerminal"
    assert plugins["off_hook"] == "builtin"


def test_call_without_callee_warns():
    # 全文无号码且用例未提供 caller/callee → call 缺 to_uri
    text = "1.主叫摘机;2.拨号;3.被叫应答"
    preview = preview_steps(text)
    codes = _codes(preview)
    assert "call_without_callee" in codes
    assert preview["summary"]["call_without_callee"] == 1
    assert preview["summary"]["warn"] >= 1
    warn_indexes = [w["index"] for w in preview["warnings"]]
    assert 2 in warn_indexes
    # call 步骤本身 ok=False
    call_step = next(s for s in preview["steps"] if s["action"] == "call")
    assert call_step["ok"] is False


def test_call_with_case_callee_number_no_issue():
    # 步骤没写号码，但用例提供了 callee_number → 补参后 to_uri 存在
    text = "1.主叫摘机;2.拨号;3.被叫应答"
    preview = preview_steps(text, caller_number="633000", callee_number="633001")
    assert "call_without_callee" not in _codes(preview)
    assert preview["warnings"] == []


def test_observation_descriptions_never_warn():
    # 观察/确认/核对类描述句：当前 step_parser 已映射为 builtin verify（无 issue）；
    # 旧版解析为 unknown_action → info。两种状态下都不应产生 warn 级提示。
    preview = preview_steps("1.观察C是否振铃;2.核对告警是否清除")
    assert preview["warnings"] == []
    assert preview["summary"].get("warn", 0) == 0
    assert all(s["ok"] for s in preview["steps"])


def test_unknown_action_observation_description_is_info():
    # 仍为 unknown 但含观察类关键词（是否/显示）→ info，建议并入 verify_points
    text = "1.主叫摘机;2.拨号633001;3.C是否振铃"
    preview = preview_steps(text)
    issues = _step_issues(preview, 3)
    assert issues[0]["code"] == "unknown_action"
    assert issues[0]["severity"] == "info"
    # info 不影响 ok，也不产生 warn
    step = next(s for s in preview["steps"] if s["index"] == 3)
    assert step["ok"] is True
    assert "warn" not in preview["summary"]
    assert preview["warnings"] == []
    assert preview["summary"]["info"] == 1


@pytest.mark.parametrize(
    "description",
    ["C是否振铃", "页面显示正常", "记录是否成功"],
)
def test_unknown_action_observation_keywords_info(description):
    preview = preview_steps(f"1.{description}")
    issues = _step_issues(preview, 1)
    assert issues[0]["code"] == "unknown_action"
    assert issues[0]["severity"] == "info"


def test_unknown_action_non_observation_warns():
    text = "1.准备测试数据并记录基线"
    preview = preview_steps(text)
    issues = _step_issues(preview, 1)
    assert issues[0]["code"] == "unknown_action"
    assert issues[0]["severity"] == "warn"
    assert preview["warnings"], "warn 级 issue 应进入 warnings 扁平列表"


def test_forward_without_target_warns_and_case_callee_fills():
    # 无任何目标号码 → warn
    preview = preview_steps("1.前转", caller_number="633000")
    assert "forward_without_target" in _codes(preview)
    # 用例提供 callee_number → _find_forward_target 兜底 → 不再告警
    preview = preview_steps(
        "1.前转", caller_number="633000", callee_number="633001"
    )
    assert "forward_without_target" not in _codes(preview)


def test_transfer_without_target_warns():
    preview = preview_steps("1.A转接B", caller_number="633000")
    assert "transfer_without_target" in _codes(preview)
    # "转接至634998" 显式目标 → 不告警
    preview = preview_steps("1.A转接B至634998", caller_number="633000")
    assert "transfer_without_target" not in _codes(preview)


def test_ssh_without_command_warns():
    preview = preview_steps("1.执行命令")
    assert "ssh_without_command" in _codes(preview)
    # 带 command 的 SSH 步骤 → 不告警
    preview = preview_steps("1.SSH: ls /tmp")
    assert "ssh_without_command" not in _codes(preview)


def test_register_without_number_warns():
    preview = preview_steps("1.注册")
    assert "register_without_number" in _codes(preview)
    preview = preview_steps("1.注册", caller_number="633000")
    assert "register_without_number" not in _codes(preview)


def test_web_sub_mapped_and_unmapped():
    mapped = preview_steps("1.web:登录(user=admin)")
    assert _codes(mapped) == []
    assert mapped["steps"][0]["plugin"] == "PBXWeb"
    assert mapped["steps"][0]["exec_action"] == "pbx_login"

    unmapped = preview_steps("1.web:自定义操作(page=X)")
    issues = _step_issues(unmapped, 1)
    assert issues[0]["code"] == "unmapped_web_sub"
    assert issues[0]["severity"] == "info"
    assert unmapped["steps"][0]["exec_action"] == "pbx_call_page_method"
    assert "warn" not in unmapped["summary"]


def test_self_call_blocked_is_reported():
    # 主叫号码与被叫相同且未显式 allow_self_call → 自呼叫保护异常转 issue
    preview = preview_steps("1.拨号633000", caller_number="633000")
    codes = _codes(preview)
    assert "param_build_error" in codes
    call_step = next(s for s in preview["steps"] if s["action"] == "call")
    assert call_step["ok"] is False
    assert "自呼叫" in call_step["issues"][0]["message"]


def test_summary_aggregates_across_steps():
    text = (
        "1.准备测试数据;"          # unknown warn
        "2.执行命令;"              # ssh_without_command
        "3.前转;"                  # forward_without_target
        "4.C是否振铃"              # unknown info
    )
    preview = preview_steps(text)
    summary = preview["summary"]
    assert summary["unknown_action"] == 2
    assert summary["ssh_without_command"] == 1
    assert summary["forward_without_target"] == 1
    assert summary["warn"] == 3
    assert summary["info"] == 1
    assert [w["index"] for w in preview["warnings"]] == [1, 2, 3]


def test_step_warnings_payload_shape():
    payload = step_warnings_payload(
        "1.主叫摘机;2.拨号", caller_number="633000"
    )
    # 无 warn（被叫号码缺失时拨号会告警）→ 应有 call_without_callee
    assert payload is not None
    assert set(payload.keys()) == {"warnings", "summary"}
    assert all(w["severity"] == "warn" for w in payload["warnings"])
    # info 级不进 step_warnings
    payload = step_warnings_payload("1.观察C是否振铃")
    assert payload is None


def test_step_warnings_payload_clean_case_returns_none():
    payload = step_warnings_payload(
        "1.主叫摘机;2.拨号633001",
        caller_number="633000",
        callee_number="633001",
    )
    assert payload is None


def test_step_warnings_payload_never_raises_on_garbage():
    # 任何输入都不应抛异常（advisory 契约）
    payload = step_warnings_payload(None)
    assert payload is None
