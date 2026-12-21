"""
步骤预检（advisory）— 保存/导入前暴露"不可执行"的步骤。

只做纯内存 dry-run，不落库、不执行任何真实动作、不阻断保存：

1. step_parser.parse_test_steps 解析 test_steps 编号文本；
2. 逐步按 step_resolver.ACTION_PLUGIN_MAP 判定 plugin/action（web_sub 子动作
   用 map_web_sub_action 映射）；
3. 实例化一个不落库的轻量 TestCase 内存对象，调用
   step_resolver.build_step_params 复刻执行前的补参逻辑，捕获异常转为 issue。

issue 分类（code → 含义 / 默认 severity）：
- unknown_action         动作无法映射到插件，执行时会被跳过；
                         描述含 观察|确认|是否|核对|显示 → info（观察类描述句，
                         建议并入 verify_points），否则 warn
- call_without_callee    call 步骤 dry-run 后无 to_uri（缺被叫号码）→ warn
- forward_without_target 前转步骤未提取到 target → warn
- transfer_without_target 转接步骤未提取到 target → warn
- ssh_without_command    SSH 步骤未提取到 command → warn
- register_without_number 注册步骤未提取到分机号 extension → warn
- unmapped_web_sub       web 子动作不在 WEB_SUB_ACTION_MAP，落入通用
                         pbx_call_page_method 通道 → info
- param_build_error      补参 dry-run 抛出其他异常（含自呼叫保护等）→ warn

输出结构：
{
    "steps": [{"index", "action", "plugin", "exec_action", "description",
               "ok", "issues": [{"code", "severity", "message"}]}],
    "summary": {<issue code>: 次数, ..., "warn": warn 总数, "info": info 总数},
    "warnings": [warn 级 issue 扁平列表（含步骤 index）],
}

ok = True 表示该步骤没有 warn 级问题（仅有 info/观察类提示不影响可执行性）。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.engine.step_resolver import ACTION_PLUGIN_MAP, StepResolver
from app.models.test_case import TestCase
from app.services.step_parser import (
    WEB_SUB_ACTION_MAP,
    map_web_sub_action,
    parse_test_steps,
)

logger = logging.getLogger(__name__)

# 观察类描述关键词：这类 unknown 步骤多为"观察/确认/是否/核对/显示"类描述句，
# 本就不期望映射为可执行动作，降级为 info 并建议并入 verify_points。
_OBSERVATION_RE = re.compile(r"观察|确认|是否|核对|显示")

# call 缺被叫的特征报错片段（step_resolver._build_call 抛出的 ValueError 文案）
_CALL_WITHOUT_CALLEE_SNIPPET = "缺少被叫号码"

# dry-run 后需要校验的关键参数：(StepDef.action) → (issue code, 参数名)
_REQUIRED_PARAMS = {
    "forward": ("forward_without_target", "target"),
    "register_forward": ("forward_without_target", "target"),
    "transfer": ("transfer_without_target", "target"),
    "ssh": ("ssh_without_command", "command"),
    "register": ("register_without_number", "extension"),
}


def _build_lightweight_case(
    test_steps: str,
    caller_number: Optional[str],
    callee_number: Optional[str],
    parameters: Optional[dict],
) -> TestCase:
    """实例化一个不落库的轻量 TestCase（SQLAlchemy 模型可直接实例化）。

    build_step_params 只读取 case_id/name/caller_number/callee_number/
    parameters/test_steps 这几个属性，因此无需任何默认枚举值。
    """
    return TestCase(
        case_id="step-preview",
        case_name="step-preview",
        caller_number=(caller_number or None),
        callee_number=(callee_number or None),
        parameters=parameters if isinstance(parameters, dict) else {},
        test_steps=test_steps,
    )


def _classify_call_error(message: str) -> tuple[str, str]:
    """把 call 步骤补参异常归类为 issue code 与 severity。"""
    if _CALL_WITHOUT_CALLEE_SNIPPET in message:
        return "call_without_callee", "warn"
    return "param_build_error", "warn"


def preview_steps(
    test_steps: str,
    *,
    caller_number: Optional[str] = None,
    callee_number: Optional[str] = None,
    parameters: Optional[dict] = None,
) -> dict:
    """对编号文本 test_steps 做保存前预检（advisory，绝不抛出）。

    Args:
        test_steps: 编号文本步骤，如 "1.主叫摘机;2.拨号633001"
        caller_number: 用例主叫号码（用于补参 dry-run）
        callee_number: 用例被叫号码（用于补参 dry-run）
        parameters: 用例 parameters JSON（用于 ua_id 等回退）

    Returns:
        {"steps": [...], "summary": {...}, "warnings": [...]}，
        结构见模块 docstring。任何内部异常都转为 issue/summary，不向上抛。
    """
    result: dict = {"steps": [], "summary": {}, "warnings": []}
    if not test_steps or not str(test_steps).strip():
        return result

    try:
        steps = parse_test_steps(str(test_steps))
    except Exception as e:  # noqa: BLE001 — 预检层必须吞掉所有解析异常
        logger.warning("step_preview: parse_test_steps 失败: %s", e)
        result["summary"]["parse_error"] = 1
        result["warnings"].append({
            "index": None,
            "code": "parse_error",
            "severity": "warn",
            "message": f"步骤文本解析失败: {e}",
        })
        return result

    resolver = StepResolver()
    light_case = _build_lightweight_case(
        str(test_steps), caller_number, callee_number, parameters
    )
    summary: dict = result["summary"]
    warnings: list = result["warnings"]

    for step in steps:
        issues: list[dict] = []
        plugin: Optional[str] = None
        exec_action: Optional[str] = None

        def add_issue(code: str, severity: str, message: str) -> None:
            issues.append({"code": code, "severity": severity, "message": message})

        if step.action == "unknown":
            is_observation = bool(_OBSERVATION_RE.search(step.description or ""))
            severity = "info" if is_observation else "warn"
            message = (
                f"步骤 {step.index}『{step.description}』动作无法识别（unknown），"
                "执行时将被跳过"
            )
            if is_observation:
                message += "；观察/确认类描述建议并入验证点(verify_points)"
            add_issue("unknown_action", severity, message)
        else:
            plugin_action = ACTION_PLUGIN_MAP.get(step.action)
            if plugin_action is None:
                # 解析器产出的动作都应在 ACTION_PLUGIN_MAP 中；防御性兜底
                add_issue(
                    "unknown_action", "warn",
                    f"步骤 {step.index}『{step.description}』动作"
                    f"{step.action!r} 未映射到插件，执行时将被跳过",
                )
            else:
                plugin, exec_action = plugin_action
                if step.action == "web_sub":
                    sub_action = (step.params or {}).get("sub_action", "")
                    exec_action = map_web_sub_action(sub_action)
                    if sub_action and sub_action not in WEB_SUB_ACTION_MAP:
                        add_issue(
                            "unmapped_web_sub", "info",
                            f"步骤 {step.index} web 子动作『{sub_action}』"
                            "不在 WEB_SUB_ACTION_MAP，将走通用 "
                            "pbx_call_page_method 通道执行",
                        )

            # 补参 dry-run：复用执行器同款 build_step_params，捕获异常转 issue
            try:
                params = resolver.build_step_params(step, light_case, {})
            except Exception as e:  # noqa: BLE001 — 单步失败不影响其他步骤
                code, severity = _classify_call_error(str(e))
                add_issue(code, severity, f"步骤 {step.index}『{step.description}』{e}")
                params = None
            else:
                # call 步骤补参成功但缺 to_uri（正常应已被 _build_call 拦截，防御性兜底）
                if step.action == "call" and not params.get("to_uri"):
                    add_issue(
                        "call_without_callee", "warn",
                        f"步骤 {step.index}『{step.description}』"
                        "缺少被叫号码(callee_number)，无法发起呼叫",
                    )
                if step.action in _REQUIRED_PARAMS:
                    code, param_name = _REQUIRED_PARAMS[step.action]
                    if not params.get(param_name):
                        add_issue(
                            code, "warn",
                            f"步骤 {step.index}『{step.description}』"
                            f"未提取到 {param_name}，将尝试以空值执行",
                        )

        ok = not any(i["severity"] == "warn" for i in issues)
        result["steps"].append({
            "index": step.index,
            "action": step.action,
            "plugin": plugin,
            "exec_action": exec_action,
            "description": step.description,
            "ok": ok,
            "issues": issues,
        })
        for issue in issues:
            code = issue["code"]
            summary[code] = summary.get(code, 0) + 1
            summary[issue["severity"]] = summary.get(issue["severity"], 0) + 1
            if issue["severity"] == "warn":
                warnings.append({
                    "index": step.index,
                    "code": code,
                    "severity": "warn",
                    "message": issue["message"],
                })

    return result


def step_warnings_payload(
    test_steps: str,
    *,
    caller_number: Optional[str] = None,
    callee_number: Optional[str] = None,
    parameters: Optional[dict] = None,
) -> Optional[dict]:
    """构造 create/update 响应里的 step_warnings（只放 warn 级 + summary）。

    预检是 advisory：任何内部异常都记录日志并返回 None，绝不阻断保存。
    test_steps 为空或没有 warn 级问题时也返回 None（响应保持轻量）。
    """
    try:
        preview = preview_steps(
            test_steps,
            caller_number=caller_number,
            callee_number=callee_number,
            parameters=parameters,
        )
    except Exception:  # noqa: BLE001 — 预检失败不影响保存主流程
        logger.exception("step_warnings_payload 预检失败（忽略，不阻断保存）")
        return None
    if not preview.get("warnings"):
        return None
    return {
        "warnings": preview.get("warnings", []),
        "summary": preview.get("summary", {}),
    }
