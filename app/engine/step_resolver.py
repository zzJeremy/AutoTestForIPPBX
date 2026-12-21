"""
测试步骤解析与插件参数构建。

从 TestExecutor 拆出，保持现有容错、中文报错与回退语义不变。
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Optional

from app.core.sip_registrar import first_registrar
from app.engine.actions import ACTION_PLUGIN_MAP
from app.engine.capacity_guard import capacity_skip_reason, is_capacity_case
from app.engine.step_flow import (
    STEPS_FORMAT,
    device_variables,
    expand_steps,
    validate_steps_structured,
)
from app.engine.ua_lifecycle import SipCredentials

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

logger = logging.getLogger(__name__)

# flow-v1（图/列表/NL 三视图）IR 的执行期识别标记；IR/编译包在
# app.services.flow_graph 内保持只读，引擎侧只做格式识别与展开（设计 §6.2）。
FLOW_FORMAT = "flow-v1"


class SelfCallBlockedError(ValueError):
    """意外自呼叫保护：默认禁止同一 UA 呼叫自己。"""


def _self_call_allowed(params: dict, test_case) -> bool:
    step_opt_in = params.get("allow_self_call")
    case_opt_in = (test_case.parameters or {}).get("allow_self_call")
    return step_opt_in is True or case_opt_in is True


def _callee_role_device(test_case, device_config: Optional[dict]) -> Optional[dict]:
    """跨机对呼时返回被叫侧设备配置；本机对呼/未配置返回 None。"""
    from app.services.device_config import callee_device_config

    return callee_device_config(device_config)


def _call_domain(params: dict, test_case, device_config: Optional[dict], registrar: str) -> str:
    """呼叫 Request-URI 域。

    默认主叫侧 registrar：主叫 INVITE 发给主叫侧被测设备，由其出局路由送至
    对端（跨机对呼的标准路径，被测行为是主叫设备的路由）。用例
    parameters.callee_registrar 可显式改指对端域（INVITE 直发对端设备的
    直连对接场景）。
    """
    explicit = (test_case.parameters or {}).get("callee_registrar")
    return str(explicit) if explicit else registrar


def _callee_from_uri(to_uri: str) -> str:
    match = re.match(r'\s*(?:sip|sips|tel):([^@;\s]+)@', str(to_uri or ''), re.IGNORECASE)
    return match.group(1) if match else ''


def _assert_not_self_call(
    params: dict,
    description: str,
    test_case,
    allow_self_call: Optional[bool] = None,
) -> None:
    from_ua = str(params.get("from_ua") or "")
    callee = _callee_from_uri(params.get("to_uri", "")) or str(params.get("callee") or "")
    if not from_ua or not callee or from_ua != callee:
        return
    if allow_self_call is None:
        allow_self_call = _self_call_allowed(params, test_case)
    if allow_self_call:
        return
    case_id = getattr(test_case, "case_id", None) or getattr(test_case, "name", None) or "?"
    raise SelfCallBlockedError(
        f"用例『{case_id}』步骤『{description}』构成意外自呼叫："
        f"from_ua={from_ua}，被叫={callee}。已禁止发送真实 INVITE；"
        "如确需测试自呼叫，请在步骤参数或用例 parameters 中显式设置 allow_self_call=true。"
    )


# StepDef action 到 plugin/action 的映射：单一事实源在 app.engine.actions，
# 这里保留公开名（ACTION_PLUGIN_MAP）以兼容既有导入方。
# （原两份副本 step_resolver / step_flow 已收敛，见 tests/engine/test_action_registry.py）

# structured-v1 展开步骤的 plugin_action → StepParser 动作名（复用 build_step_params 补参）。
# 由 ACTION_PLUGIN_MAP 反转派生保持同源；同 plugin_action 多映射时取首个（register_forward→forward，
# 两者共用 _build_forward）。
_PLUGIN_ACTION_TO_PARSER: dict[str, str] = {}
for _parser_action, (_plugin, _plugin_action) in ACTION_PLUGIN_MAP.items():
    _PLUGIN_ACTION_TO_PARSER.setdefault(_plugin_action, _parser_action)


_TARGET_AFTER_TO_RE = r'[至到]\s*[A-Za-z]?\s*[（(]?(\d{3,})[）)]?'

# M7：inject_missing_params 的补参表。(插件, 动作) → [(参数名, device_config 候选键, settings 兜底字段)]
# 按顺序取第一个非空值；全为空则不注入。
_PARAM_INJECTIONS: dict[tuple[str, str], tuple[tuple[str, tuple[str, ...], Optional[str]], ...]] = {
    ("WebPage", "navigate"): (
        ("url", ("web_url", "ippbx_web_url"), "ippbx_web_url"),
    ),
    ("SshPlugin", "execute"): (
        ("host", ("ssh_host", "ippbx_host", "ip_address"), "ippbx_mysql_host"),
    ),
    # PBXWeb 全部 pbx_* 动作都需要 device_id；在 inject_missing_params 中按
    # 前缀统一补齐，避免新增专属 action 时遗漏。pbx_login 的完整 device_config
    # 也由该逻辑透传，以保证设备级 Web 凭据优先于全局 settings。
}
_SECRET_PARAMS = frozenset({"password"})


def _first_configured(dc: dict, keys: tuple[str, ...], settings, settings_field: Optional[str]) -> str:
    for key in keys:
        value = dc.get(key)
        if value:
            return value
    if settings_field:
        value = getattr(settings, settings_field, "")
        if value:
            return value
    return ""


def _find_forward_target(desc: str, params: dict, test_case) -> Optional[str]:
    """前转目标号码（插件 _register_forward(ua_id, target) 强制要求 target），按优先级：
    1) DTMF 码（*57*634998# → 634998）
    2) "至/到" 后的号码（"前转至B(634998)" → 634998）
    3) step_parser 括号提取的纯数字（会从 params 中取走 number）
    4) 描述中任意 3+ 位号码，排除主叫号码自身
    5) test_case.callee_number
    """
    m = re.search(r'\*\d+\*(\d{3,})', desc) or re.search(_TARGET_AFTER_TO_RE, desc)
    if m:
        return m.group(1)
    if "number" in params:
        return params.pop("number")
    caller = test_case.caller_number or ""
    for mm in re.finditer(r'(\d{3,})', desc):
        if mm.group(1) != caller:
            return mm.group(1)
    return test_case.callee_number or None


def _find_transfer_target(desc: str, test_case) -> Optional[str]:
    """转接（咨询转）目标号码，按优先级：
    1) "至/到 XX(number)" 或 "至/到 (number)"
    2) 描述中任意号码
    3) 从完整 test_steps 构建 字母→号码 映射，按 "至/到 X" 的字母查表
       （"A转接B至C" + test_steps 含 "C(634998)" → 634998）；
       没有明确字母时取映射中排除主叫/被叫后的首个号码
    4) test_case.callee_number
    """
    m = re.search(_TARGET_AFTER_TO_RE, desc) or re.search(r'(\d{3,})', desc)
    if m:
        return m.group(1)
    if test_case.test_steps:
        letter_map = {}
        for mm in re.finditer(r'([A-Za-z])\s*[（(](\d{3,})[）)]', test_case.test_steps):
            letter_map[mm.group(1)] = mm.group(2)
        m2 = re.search(r'[至到]\s*([A-Za-z])', desc)
        if m2 and m2.group(1) in letter_map:
            return letter_map[m2.group(1)]
        if letter_map:
            skip = {test_case.caller_number, test_case.callee_number}
            candidates = [n for n in letter_map.values() if n not in skip]
            if candidates:
                return candidates[0]
    return test_case.callee_number or None


def _caller_ua_id(test_case) -> str:
    """主叫侧 UA ID。

    用例 parameters.ua_id 表示 SIP 注册账号（可能不同于拨号的主叫号码），
    应在注册与呼叫两个动作中保持一致，否则会出现“注册了 A、却用 B 呼叫”的
    UA not found 错误。
    """
    params = test_case.parameters or {}
    return str(params.get("ua_id") or test_case.caller_number or params.get("from_extension") or "")


def _callee_ua_id(test_case) -> str:
    params = test_case.parameters or {}
    return str(test_case.callee_number or params.get("to_extension") or "")


_TERMINAL_ALIAS_RE = re.compile(r"(?<![A-Za-z0-9])([PIS]\d+)(?![A-Za-z0-9])", re.IGNORECASE)
_CASE_ALIAS_LABEL_RE = re.compile(
    r"(主叫|被叫)\s*(?:终端|用户|话机|电话)?\s*[:：]?\s*([PIS]\d+)",
    re.IGNORECASE,
)
_CALL_INTENT_RE = re.compile(
    r"拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite", re.IGNORECASE
)
_QUESTION_RE = re.compile(r"是否|能否|会不会|[？?]")
_CALLER_ROLE_RES = (
    re.compile(
        r"(?<![A-Za-z0-9])([PIS]\d+|[ABC])\s*(?:用户|话机|电话)?\s*(?:再次\s*)?"
        r"(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)",
        re.IGNORECASE,
    ),
    re.compile(r"(?<![A-Za-z0-9])([PIS]\d+|[ABC])\s*(?:用户)?\s*主叫", re.IGNORECASE),
    re.compile(r"主叫\s*(?:用户|话机|电话)?\s*([PIS]\d+|[ABC])", re.IGNORECASE),
)
_CALL_TARGET_ROLE_RES = (
    re.compile(
        r"(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)\s*(?:向\s*)?"
        r"([PIS]\d+|[ABC])",
        re.IGNORECASE,
    ),
    re.compile(r"向\s*([PIS]\d+|[ABC])\s*(?:发起|呼叫)", re.IGNORECASE),
)
_ALIAS_ARROW_RES = (
    re.compile(
        r"(?<![A-Za-z0-9、,，/及和与])([PIS]\d+)\s*(?:-+>|→)\s*"
        r"([PIS]\d+)(?![A-Za-z0-9、,，/及和与])",
        re.IGNORECASE,
    ),
)
_ACTOR_ROLE_RES = (
    re.compile(r"(?:主叫|被叫)\s*(?:用户|话机|电话)?\s*([PIS]\d+|[ABC])", re.IGNORECASE),
    re.compile(r"(?:用户|话机|电话)\s*([PIS]\d+|[ABC])", re.IGNORECASE),
    re.compile(
        r"(?<![A-Za-z0-9])([PIS]\d+|[ABC])\s*(?:用户|话机|电话)?\s*(?:再次\s*)?"
        r"(?:摘机|挂机|振铃|应答|接听|注册|登记|发送|按|取消|前转|转接|"
        r"拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*([PIS]\d+|[ABC])(?![A-Za-z0-9])", re.IGNORECASE),
)
_ACTION_INTENT_RES = {
    "call": _CALL_INTENT_RE,
    "register": re.compile(r"注册|登记|login|register", re.IGNORECASE),
    "answer": re.compile(r"(?<!无)应答(?!时间|秒|分钟)|接听|answer|200\s*OK", re.IGNORECASE),
    "off_hook": re.compile(r"摘机|off-?hook|拿起话机", re.IGNORECASE),
    "hangup": re.compile(r"挂机|on-?hook|挂断|hung\s?up", re.IGNORECASE),
    "ssh": re.compile(r"SSH|ssh|登录|执行命令", re.IGNORECASE),
    "web": re.compile(r"Web|网管|浏览器|打开页面", re.IGNORECASE),
    "web_sub": re.compile(r"web\s*[:：]", re.IGNORECASE),
}
_WEB_NAVIGATION_INTENT_RE = re.compile(
    r"打开|访问|导航|跳转|进入|浏览|\bgoto\b|\bnavigate\b", re.IGNORECASE
)
_DTMF_DIGITS_RE = re.compile(r"^[0-9*#A-Da-d]+$")
# 环境/物理/批量重复步骤：自动化无法安全执行，显式 SKIPPED 避免误解析为 call/hangup。
_UNEXECUTABLE_STEP_RE = re.compile(
    r"依据测试结构|搭建.*(?:组网|环境)|"
    r"断开.*(?:网线|LAN|WAN).*恢复|插拔|复位(?:CSU|TEU|SIU|主用|备用|板卡|单板)|"
    r"切换(?:CSU|主用|备用)|更新.*(?:数据|程序).*(?:重复)?|封锁开放|开关电|"
    r"以上用户分别|以上所有页面|按通用测试用例进行测试|"
    r"(?:^|[，,、\s])重复(?:\d|[）)\]】;；，,。.！!？?\s]|步骤|以上|第|$)",
    re.IGNORECASE,
)


def _parameter_skip_reason(step, params: dict, *, check_web: bool = False) -> Optional[str]:
    """插件必需参数无法安全补齐时显式 SKIPPED，不派发空参动作。"""
    from app.services.step_parser import is_safe_read_only_ssh_command

    if step.action == "ssh" and not is_safe_read_only_ssh_command(params.get("command")):
        return (
            "SSH 步骤未提取到安全的只读命令，已显式 SKIPPED；"
            "请写明 SSH: <read-only command>，登录/配置/观察描述请并入 verify_points"
        )
    if step.action == "dtmf":
        digits = params.get("digits") or params.get("dtmf")
        if not isinstance(digits, str) or not _DTMF_DIGITS_RE.fullmatch(digits.strip()):
            return "DTMF 步骤没有可发送的 digits，已显式 SKIPPED；请写明要发送的 DTMF 号码串"
    if check_web and step.action == "web" and not str(params.get("url") or "").strip():
        return (
            "Web 导航步骤没有步骤 URL、用例 URL 或设备 web_url，已显式 SKIPPED；"
            "请补充网管地址或改为明确的页面方法调用"
        )
    return None


def _skipped_step_item(index, description: str, reason: str) -> dict:
    return {
        "index": index,
        "description": description,
        "action": "skipped",
        "reason": reason,
    }


def _record_skip(dropped: list[dict], skipped: list[dict], item: dict) -> dict:
    """主动跳过的步骤同时进入 dropped（执行器逐条记 SKIPPED）与 skipped 子集。"""
    dropped.append(item)
    skipped.append(item)
    return item


def _no_steps_report(action: str, description: str, source: str) -> tuple[list, dict]:
    """模板/合规用例未产出可执行步骤时的统一解析报告。"""
    return [], {
        "dropped": [{
            "index": 0,
            "description": description[:200],
            "action": action,
            "reason": "流程图未产出可执行步骤" if action == "flow" else "场景实例未产出可执行步骤",
        }],
        "skipped": [],
        "policy": _unknown_policy(),
        "source": source,
    }


def _case_role_bindings(test_case) -> dict[str, str]:
    """把用例主/被叫已填充号码绑定到终端代称与 A/B/C 角色。

    P1/P2/P3 按主叫/被叫/第三角色解释；I1/I2/S1/S2 不按编号猜设备，
    只按用例“主叫/被叫”字段、前置条件或设备名绑定到主叫侧/被叫侧。

    返回值按字段值缓存且只读：调用方不得就地修改。
    """
    return _compute_role_bindings(
        str(getattr(test_case, "caller_number", None) or "").strip(),
        str(getattr(test_case, "callee_number", None) or "").strip(),
        str(getattr(test_case, "precondition", None) or ""),
        str(getattr(test_case, "caller_device_name", None) or "").strip(),
        str(getattr(test_case, "callee_device_name", None) or "").strip(),
    )


@lru_cache(maxsize=256)
def _compute_role_bindings(
    caller: str, callee: str, precondition: str, caller_device: str, callee_device: str,
) -> dict[str, str]:
    """``_case_role_bindings`` 的纯函数实现（按字段值缓存，用例解析期只算一次）。"""
    roles: dict[str, str] = {}

    def bind(alias, number: str) -> None:
        key = str(alias or "").strip().upper()
        if key and number:
            roles[key] = str(number)

    # 号码字段自身可能就是代称（PBX JSON 未自动填充时的形态）。
    bind(caller, caller)
    bind(callee, callee)

    labels: dict[str, str] = {}
    for match in _CASE_ALIAS_LABEL_RE.finditer(precondition):
        side = "caller" if match.group(1) == "主叫" else "callee"
        alias = match.group(2).upper()
        labels[side] = alias
        bind(alias, caller if side == "caller" else callee)

    # 导入数据可能只在设备名列保留代称；仅接受明确的 P/I/S 代称。
    for side, value, number in (
        ("caller", caller_device, caller),
        ("callee", callee_device, callee),
    ):
        if side in labels:
            continue
        match = _TERMINAL_ALIAS_RE.fullmatch(value)
        if match:
            alias = match.group(1).upper()
            labels[side] = alias
            bind(alias, number)

    if caller:
        roles["A"] = caller
    if callee:
        callee_alias = labels.get("callee")
        if not callee_alias:
            direct = _TERMINAL_ALIAS_RE.fullmatch(callee)
            callee_alias = direct.group(1).upper() if direct else None
        # P3 是用例的第三角色，不能悄悄当成 B 的默认被叫。
        roles["C" if callee_alias == "P3" else "B"] = callee
    return roles


@lru_cache(maxsize=2048)
def _call_roles(description: str) -> tuple[Optional[str], Optional[str]]:
    """提取呼叫步骤的主叫/被叫代称；显式号码仍由 StepParser 优先处理。"""
    for pattern in _ALIAS_ARROW_RES:
        match = pattern.search(description)
        if match:
            return match.group(1).upper(), match.group(2).upper()
    caller = None
    for pattern in _CALLER_ROLE_RES:
        match = pattern.search(description)
        if match:
            caller = match.group(1).upper()
            break
    target = None
    for pattern in _CALL_TARGET_ROLE_RES:
        match = pattern.search(description)
        if match:
            target = match.group(1).upper()
            break
    # “A向B发起INVITE”没有“呼叫B”直连句式。
    if target is None:
        match = re.search(
            r"(?<![A-Za-z0-9])([PIS]\d+|[ABC])\s*向\s*"
            r"([PIS]\d+|[ABC])\s*发起\s*(?:INVITE|呼叫)",
            description,
            re.IGNORECASE,
        )
        if match:
            caller = caller or match.group(1).upper()
            target = match.group(2).upper()
    return caller, target


@lru_cache(maxsize=2048)
def _actor_role(description: str) -> Optional[str]:
    """提取非呼叫动作的操作者；主叫/被叫标签可省略具体代称。"""
    for pattern in _ACTOR_ROLE_RES:
        match = pattern.search(description)
        if match:
            return match.group(1).upper()
    if re.match(r"^\s*主叫", description):
        return "A"
    if re.match(r"^\s*被叫", description):
        return "B"
    return None


def _bind_step_roles(params: dict, step, test_case) -> None:
    """执行期把步骤中的 P/I/S/A/B/C 代称替换为用例已填充号码。"""
    description = str(getattr(step, "description", None) or "")
    roles = _case_role_bindings(test_case)
    if step.action in ("call", "off_hook"):
        caller, target = _call_roles(description)
        if caller:
            if caller not in roles:
                raise RoleBindingError(
                    f"用例『{test_case.case_id}』步骤『{description}』"
                    f"无法解析主叫角色 {caller} 的号码。"
                )
            params.setdefault("from_ua", roles[caller])
        if step.action == "call" and target and not params.get("callee") and not params.get("to_uri"):
            params.setdefault("callee_role", target)
        return

    actor = _actor_role(description)
    if not actor:
        return
    if actor not in roles:
        raise RoleBindingError(
            f"用例『{test_case.case_id}』步骤『{description}』"
            f"无法解析操作角色 {actor} 的号码。"
        )
    if step.action == "register":
        params.setdefault("number", roles[actor])
    elif step.action in {
        "answer", "hangup", "disconnect", "dtmf", "feature_code",
        "send_feature_code", "forward", "register_forward", "cancel_forward", "transfer",
    }:
        params.setdefault("ua_id", roles[actor])


def _explicit_skip_reason(step) -> Optional[str]:
    """文本观察句/纯问句显式跳过，不能落入总会 PASS 的 builtin.verify。"""
    from app.services.step_parser import is_observational_question

    description = str(getattr(step, "description", None) or "")
    stripped = description.lstrip()
    # 容量/验收描述不是可执行动作（「呼叫2W次」「呼损<0.04%」），必须显式跳过，
    # 不能被「呼叫」关键词映射成单次 call。
    capacity_reason = capacity_skip_reason(description)
    if capacity_reason:
        return capacity_reason
    # 代称枚举/接续说明不是单一路呼叫，不能只执行首个目标或退化成自呼叫。
    aliases = {match.upper() for match in _TERMINAL_ALIAS_RE.findall(description)}
    has_enum_separator = bool(re.search(r"[、,，/]|和|与|及", description))
    is_scenario_note = stripped.startswith(("接续场景", "终端代称"))
    if is_scenario_note:
        return "接续场景/终端代称说明已显式 SKIPPED；它不是可执行动作"
    if len(aliases) > 1 and has_enum_separator:
        return "多代称枚举/复合接续步骤已显式 SKIPPED；请拆成单主叫、单被叫的可执行步骤"
    params = getattr(step, "params", None) or {}
    missing_reason = _parameter_skip_reason(step, params)
    if missing_reason:
        return missing_reason
    if step.action == "expect_status" and params.get("expected_status"):
        return None
    if step.action == "verify":
        return "观察/验收描述不是可执行动作，已显式 SKIPPED；请并入 verify_points 或改写为插件动作"
    if step.action == "web" and not _WEB_NAVIGATION_INTENT_RE.search(description):
        return (
            "Web 描述没有明确导航动作，已显式 SKIPPED；"
            "请使用打开/访问/导航 URL，或改写为 web:页面方法(...)"
        )
    if _UNEXECUTABLE_STEP_RE.search(description):
        return "环境/物理/批量重复步骤无法自动化执行，已显式 SKIPPED；请拆分为可执行动作或移入手工验证"
    if not is_observational_question(description):
        return None

    if re.match(r"^(?:是否|能否|会不会|观察|确认|核对|验证|检查|查询|查看|判断|记录|抓包)", stripped):
        return "观察/问句不是可执行动作，已显式 SKIPPED；请并入 verify_points 或改写为插件动作"
    if step.action == "unknown":
        return "无法映射的观察/问句已显式 SKIPPED；请并入 verify_points 或改写为插件动作"

    question = _QUESTION_RE.search(description)
    intent_pattern = _ACTION_INTENT_RES.get(step.action)
    intent = intent_pattern.search(description) if intent_pattern else None
    if question and (intent is None or question.start() < intent.start()):
        return "问句先于动作指令，已显式 SKIPPED；请拆分动作与验证点"
    if question and step.action in {"off_hook", "alarm", "restore"}:
        return "问句只有内置观察/状态动作，已显式 SKIPPED；不会记录为 PASSED"
    if (
        step.action == "call"
        and re.search(r"分别|不同用户|其他用户", description)
        and not params.get("from_ua")
        and not _call_roles(description)[0]
    ):
        return "呼叫主叫不明确或为多用户枚举，已显式 SKIPPED；不会回退成默认主叫"
    if step.action == "call" and not (params.get("callee") or params.get("callee_role") or params.get("to_uri")):
        return "呼叫问句没有明确被叫，已显式 SKIPPED；不会用默认号码发起真实呼叫"
    if step.action == "web" and "网管观察" in description:
        return "网管观察问句没有可执行页面方法，已显式 SKIPPED"
    return None


class RoleBindingError(ValueError):
    """步骤引用了终端代称，但用例没有可绑定的主/被叫/第三角色号码。"""


class StepResolutionError(ValueError):
    """用例存在无法映射到插件的可执行步骤声明（step_unknown_action_policy=strict 时拒绝执行）。

    P1 解析显式化：此前 unknown 动作步骤在 resolve_steps 中被静默跳过，
    用例可能在关键步骤从未执行的情况下判通过；strict 策略下改为显式失败。
    """


def _unknown_policy() -> str:
    """读取未知步骤动作策略（lenient/strict），异常时回退 lenient 不阻断执行。"""
    from app.config import get_settings

    try:
        return (get_settings().step_unknown_action_policy or "lenient").lower()
    except Exception:  # pragma: no cover - 配置层故障时保持旧行为
        return "lenient"


class StepResolver:
    """将测试用例/StepDef 解析为执行器可消费的步骤与参数。"""

    @staticmethod
    def inject_missing_params(
        plugin_name: str,
        action: str,
        params: dict,
        context: "TestContext",
        launch_results: list[dict],
    ) -> dict:
        """FUNC-EXEC-002/003: 注入 Web/SSH 插件缺失的必需参数。

        WebPage navigate 需要 page_id 和 url；SshPlugin execute 需要 host；
        PBXWeb pbx_* 动作需要 device_id，pbx_login 还需要 url/完整 device_config。
        这些参数在 StepParser 解析自然语言步骤时通常无法提取，
        因此从设备配置 (context.device_config)、全局配置或前序步骤结果中自动补齐
        （规则见 _PARAM_INJECTIONS）。

        Args:
            plugin_name: 插件名称 (如 "WebPage", "SshPlugin")
            action: 动作名称 (如 "navigate", "execute")
            params: 当前参数字典（会被就地修改）
            context: 测试上下文（含 device_config）
            launch_results: 前序 WebPage launch 步骤的结果列表

        Returns:
            补齐参数后的字典（同一引用）
        """
        from app.config import get_settings
        settings = get_settings()
        dc = context.device_config or {}

        # WebPage navigate 的 page_id 来自最近一次 launch 结果；无前序 launch 时
        # 由 WebPagePlugin._navigate 依据已补齐的 URL 自动 launch，避免 Python 缺参。
        if plugin_name == "WebPage" and action == "navigate":
            if not str(params.get("page_id") or "").strip():
                for launch_result in reversed(launch_results):
                    page_id = launch_result.get("page_id", "")
                    if page_id:
                        params["page_id"] = page_id
                        logger.info(f"Injected page_id={page_id} from prior launch step")
                        break

        for name, dc_keys, settings_field in _PARAM_INJECTIONS.get((plugin_name, action), ()):
            if name in params and params[name] not in (None, ""):
                continue
            value = _first_configured(dc, dc_keys, settings, settings_field)
            if value:
                params[name] = value
                shown = "***" if name in _SECRET_PARAMS else value
                logger.info(f"Injected {name}={shown} from device config")

        # PBXWeb 全部专属动作都按同一设备会话契约补参。device_config 必须
        # 透传，让设备级 web_user/web_password 优先于全局 settings；不得提前
        # 注入历史 ippbx_web_user，否则会覆盖设备级 Web 凭据。
        if plugin_name == "PBXWeb" and action.startswith("pbx_"):
            if "device_id" not in params:
                value = _first_configured(dc, ("device_id", "ip_address"), settings, None)
                if value:
                    params["device_id"] = value
                    logger.info(f"Injected device_id={value} from device config")
            if action == "pbx_login":
                if "url" not in params:
                    value = _first_configured(
                        dc, ("web_url", "ippbx_web_url"), settings, "ippbx_web_url"
                    )
                    if value:
                        params["url"] = value
                        logger.info(f"Injected url={value} from device config")
                params.setdefault("device_config", dc)
            elif action == "pbx_call_page_method":
                # 无参数页面方法使用空字典；page_name/method 无法从设备配置
                # 推断，缺失时由插件给出可执行的校验错误。
                params.setdefault("params", {})

        return params

    def resolve_steps(
        self, test_case: TestCase, device_config: Optional[dict] = None
    ) -> list[dict]:
        """B-602: 解析测试步骤（兼容入口，等价于 resolve_steps_reported()[0]）"""
        steps, _report = self.resolve_steps_reported(test_case, device_config)
        return steps

    def resolve_steps_reported(
        self, test_case: TestCase, device_config: Optional[dict] = None
    ) -> tuple[list[dict], dict]:
        """
        解析测试步骤并返回解析报告。

        优先级（改进点2 集成，设计 docs/design/structured-steps-design.md §4；
        flow-v1 见 docs/design/flowchart-steps-design.md §6.2）：
        0. case-spec-v2（场景实例快照优先）
        0.1 flow-v1（读编译快照/现场重编译，再按 structured-v1 展开）
        1. structured-v1（steps 为 dict 且 format=structured-v1）——显式结构化编排
        2. test_steps 编号文本（StepParser + ACTION_PLUGIN_MAP）
        3. 旧 JSON steps 列表（deprecated，观察期后移除，见 steps-dual-track-retire.md）
        P1 解析显式化：未映射到插件的 unknown 动作步骤不再静默丢弃，
        而是进入 report["dropped"]；文本观察句/纯问句作为主动跳过的
        report["skipped"]，不会映射成总会 PASS 的 builtin.verify。
        step_unknown_action_policy=strict 只拒绝真正 unknown。

        Returns:
            (steps, report)；report = {"dropped": [...], "skipped": [...], "policy": str, "source"?: str}
        """
        # 0) case-spec-v2：场景实例快照优先（模板 + 槽位编译产物）
        stored_spec = test_case.steps if isinstance(test_case.steps, dict) else None
        if stored_spec and stored_spec.get("format") == "case-spec-v2":
            return self._expand_case_spec(stored_spec, test_case, device_config)

        # 0.5) 容量/性能类用例：没有容量场景时，禁止把验收描述按单次动作执行。
        # 触发案例：TC-PBXTRK-022「呼叫2W次，呼损应小于万分之四」被误判为单次 call。
        if is_capacity_case(test_case):
            reason = (
                "容量/性能类用例未配置容量场景，禁止按单次呼叫执行；"
                "请使用 category=capacity 的场景模板（如 capacity.sipp_load）"
            )
            logger.warning(f"用例『{test_case.case_id}』{reason}")
            return [], {
                "dropped": [
                    {
                        "index": 0,
                        "description": str(test_case.test_steps or "")[:200],
                        "action": "capacity",
                        "reason": reason,
                    }
                ],
                "skipped": [],
                "policy": _unknown_policy(),
                "source": "capacity_guard",
            }

        dropped: list[dict] = []
        skipped: list[dict] = []
        # 0. flow-v1：图/列表/NL 共同的事实源，读编译快照后按 structured-v1 展开。
        flow = test_case.steps if isinstance(test_case.steps, dict) else None
        if flow and flow.get("format") == FLOW_FORMAT:
            return self._expand_flow(flow, test_case, device_config)
        # 0. structured-v1：显式结构化步骤，存在时优先于文本解析
        structured = flow
        if structured and structured.get("format") == STEPS_FORMAT:
            return self._expand_structured(structured, test_case, device_config)
        # 1. 尝试解析 test_steps 文本
        if test_case.test_steps:
            try:
                from app.services.step_parser import map_web_sub_action, parse_test_steps
                parsed = parse_test_steps(test_case.test_steps)
            except Exception as e:
                # 解析异常不要静默吞掉，记录完整堆栈便于排查
                # (FUNC-EXEC-007: 此前外层 except 会吞掉 _build_step_params 抛出
                # 的 ValueError，导致全部已解析步骤被丢弃、回退到空步骤，
                # 中继入局等场景因此命中 _execute_default 报 "Unsupported action: call")
                logger.warning(
                    f"StepParser 解析异常 (case={test_case.case_id}): {e}",
                    exc_info=True,
                )
                parsed = None
            if parsed:
                # 转换为执行格式
                steps = []
                for step in parsed:
                    skip_reason = _explicit_skip_reason(step)
                    if skip_reason:
                        # executor 现有 dropped 通道会逐条写 ResultStatus.SKIPPED；
                        # skipped 子集让解析报告可区分“主动跳过”和“未知动作”。
                        _record_skip(
                            dropped, skipped,
                            _skipped_step_item(step.index, step.description, skip_reason),
                        )
                        continue
                    plugin_action = ACTION_PLUGIN_MAP.get(step.action)
                    if not plugin_action:
                        # P1：不再静默丢弃，记录到报告（strict 策略下整体拒绝执行）
                        logger.warning(f"Unknown action: {step.action} in step {step.index}, case={test_case.case_id}")
                        dropped.append({
                            "index": step.index,
                            "description": step.description,
                            "action": step.action,
                        })
                        continue
                    plugin_name, action_name = plugin_action
                    if step.action == "web_sub":
                        action_name = map_web_sub_action((step.params or {}).get("sub_action", ""))
                        # PBXWeb 未注册时由执行器明确抛出 Plugin not found，不静默丢弃步骤。
                    # 构建参数：每步独立 try/except，避免单步参数构建失败
                    # 丢弃全部已解析步骤
                    try:
                        params = self.build_step_params(step, test_case, device_config)
                    except RoleBindingError as e:
                        _record_skip(
                            dropped, skipped,
                            _skipped_step_item(
                                step.index, step.description,
                                f"代称无法绑定到用例号码，已显式 SKIPPED：{e}",
                            ),
                        )
                        continue
                    except SelfCallBlockedError:
                        # 安全保护异常不能回退为原始参数，否则仍会执行自呼叫。
                        raise
                    except Exception as e:
                        logger.warning(
                            f"_build_step_params 失败 (case={test_case.case_id} "
                            f"step={step.index} action={step.action}): {e}. 使用原始参数。"
                        )
                        params = dict(step.params)
                    skip_reason = _parameter_skip_reason(step, params, check_web=True)
                    if skip_reason:
                        _record_skip(
                            dropped, skipped,
                            _skipped_step_item(step.index, step.description, skip_reason),
                        )
                        continue
                    steps.append({
                        "name": f"step_{step.index}",
                        "description": step.description,
                        "plugin": plugin_name,
                        "action": action_name,
                        "params": params,
                    })
                policy = _unknown_policy()
                unresolved = [item for item in dropped if item["action"] != "skipped"]
                if unresolved and policy == "strict":
                    listing = "；".join(
                        f"步骤{d['index']}『{d['description']}』" for d in unresolved
                    )
                    raise StepResolutionError(
                        f"用例『{test_case.case_id or test_case.name or '?'}』存在 "
                        f"{len(unresolved)} 个无法识别为可执行动作的步骤（{policy} 策略拒绝执行）：{listing}。"
                        "请改写为可执行步骤（拨号/应答/挂机/web:子动作 等），"
                        "或将观察/说明类内容移入 verify_points/precondition/expected_result；"
                        "如需保留跳过行为，可设置 IPPBX_STEP_UNKNOWN_ACTION_POLICY=lenient。"
                    )
                return steps, {"dropped": dropped, "skipped": skipped, "policy": policy}

        # 2. 回退到旧的 JSON steps 字段（deprecated：P4 摸底 DB/语料 0 行依赖，
        # 见 docs/design/steps-dual-track-retire.md §8；命中即告警观察，
        # 观察期后移除本分支——新写入面只允许 structured-v1 dict 形态）
        if test_case.steps:
            logger.warning(
                "用例『%s』使用已弃用的旧 JSON steps 字段（双轨收敛观察期）："
                "请迁移为 test_steps 文本或 structured-v1；回退分支将在观察期后移除",
                test_case.case_id,
            )
            for step in test_case.steps:
                if step.get("action") == "call":
                    params = step.get("params") or {}
                    _assert_not_self_call(
                        params,
                        step.get("description") or step.get("name") or "JSON call 步骤",
                        test_case,
                    )
            return test_case.steps, {"dropped": [], "policy": _unknown_policy()}

        return [], {"dropped": [], "policy": _unknown_policy()}

    def _expand_flow(
        self, flow: dict, test_case: TestCase, device_config: Optional[dict]
    ) -> tuple[list[dict], dict]:
        """flow-v1：读 ``compiled.steps``（缺失/过期则现场重编译）后按 structured-v1 展开。

        服务端编译才是权威：导入/存量快照可能与当前 IR 不一致（C2），这里按
        ``ir_digest`` 判定并只在内存中重编译，不改写 DB（保存/导入接口负责落库）。
        报告额外带 ``step_map`` / ``assertions`` / ``evidence`` 供执行器消费。
        """
        from app.services.flow_graph import compile_flow, ir_digest

        case_label = test_case.case_id or test_case.name or "?"
        variables = self._case_variables(test_case)
        compiled = flow.get("compiled") if isinstance(flow.get("compiled"), dict) else {}
        steps = compiled.get("steps") if isinstance(compiled.get("steps"), list) else None
        if not steps or compiled.get("ir_digest") != ir_digest(flow):
            try:
                compiled = compile_flow(flow, variables)
            except Exception as exc:  # noqa: BLE001 — 编译失败必须显式阻断执行
                raise StepResolutionError(
                    f"用例『{case_label}』flow-v1 编译失败：{exc}"
                ) from exc
            steps = compiled.get("steps") or []

        step_map = compiled.get("step_map") or {}
        extras = {
            "step_map": dict(step_map) if isinstance(step_map, dict) else {},
            "assertions": list(compiled.get("assertions") or []),
            "evidence": dict(compiled.get("evidence") or {}),
        }
        if not steps:
            snapshot = flow.get("snapshot")
            snapshot = snapshot if isinstance(snapshot, dict) else {}
            empty, report = _no_steps_report(
                "flow", str(snapshot.get("text") or ""), FLOW_FORMAT
            )
            report.update(extras)
            return empty, report

        expanded, report = self._expand_structured(
            {"format": STEPS_FORMAT, "steps": steps},
            test_case,
            device_config,
            source=FLOW_FORMAT,
            step_map=extras["step_map"],
        )
        report.update(extras)
        return expanded, report

    @staticmethod
    def _case_variables(test_case: TestCase) -> dict:
        """用例级展开/编译变量：caller/callee + parameters（不含设备配置）。"""
        variables = {
            "caller": getattr(test_case, "caller_number", None),
            "callee": getattr(test_case, "callee_number", None),
        }
        variables.update(test_case.parameters or {})
        return variables

    def _expand_structured(
        self,
        structured: dict,
        test_case: TestCase,
        device_config: Optional[dict],
        *,
        source: str = STEPS_FORMAT,
        step_map: Optional[dict] = None,
    ) -> tuple[list[dict], dict]:
        """展开 structured-v1 步骤并复用 build_step_params 补齐环境参数（改进点2，设计 §7.2）。

        校验失败抛 StepResolutionError（显式编排的价值就在于保存/解析期拦截）；
        单步补参失败保持与文本路径一致的容错（告警 + 原始参数）。
        ``source``：调用方格式（structured-v1 / flow-v1），仅影响报告与报错文案。
        ``step_map``：flow-v1 的 ``{step_name: node_id}``，用于把跳过条目对回图节点。
        """
        case_label = test_case.case_id or test_case.name or "?"
        errors = validate_steps_structured(structured)
        if errors:
            label = "flow-v1 编译步骤" if source == FLOW_FORMAT else "structured-v1 步骤"
            raise StepResolutionError(
                f"用例『{case_label}』{label}校验失败：{'; '.join(errors)}"
            )
        variables = self._case_variables(test_case)
        # 设备配置只注入白名单非凭据键（设计 §6.4）：when 可写 device.device_type；
        # 快照不落这些值，凭据键（password 等）不得进入 variables/${var}/日志。
        variables["device"] = device_variables(device_config)
        expanded = expand_steps(structured, variables, validate=False)
        return self._enrich_expanded(
            expanded,
            test_case,
            device_config,
            source=source,
            step_map=step_map,
        )

    def _expand_case_spec(
        self, spec: dict, test_case: TestCase, device_config: Optional[dict]
    ) -> tuple[list[dict], dict]:
        """case-spec-v2：读编译快照（或按模板现场编译），复用补参逻辑。"""
        from app.services.case_spec_service import CASE_SPEC_FORMAT, spec_steps

        case_label = test_case.case_id or test_case.name or "?"
        category = spec.get("category")
        try:
            expanded = spec_steps(spec)
        except StepResolutionError:
            raise
        except Exception as exc:
            raise StepResolutionError(
                f"用例『{case_label}』case-spec-v2 编译失败：{exc}"
            ) from exc
        if not expanded:
            return _no_steps_report(
                "case_spec", str(spec.get("scenario_id") or ""), CASE_SPEC_FORMAT
            )
        if category == "capacity":
            # 容量场景的参数由 SIPp 插件消费，不做 StepDef 语义补参。
            return list(expanded), {
                "dropped": [],
                "skipped": [],
                "policy": _unknown_policy(),
                "source": CASE_SPEC_FORMAT,
            }
        return self._enrich_expanded(
            expanded, test_case, device_config, source=CASE_SPEC_FORMAT
        )

    def _enrich_expanded(
        self,
        expanded: list[dict],
        test_case: TestCase,
        device_config: Optional[dict],
        *,
        source: str,
        step_map: Optional[dict] = None,
    ) -> tuple[list[dict], dict]:
        """对已展开的执行步骤补齐设备/凭据参数；跳过缺参步骤。

        跳过条目携带 ``name``/``node_id``（flow-v1），执行器据此把 SKIPPED 结果
        对回图节点；文本/旧 JSON 路径没有 name，保持原有命名。
        """
        enriched: list[dict] = []
        dropped: list[dict] = []
        skipped: list[dict] = []
        for position, exp in enumerate(expanded, start=1):
            parser_action = _PLUGIN_ACTION_TO_PARSER.get(exp.get("action"), exp.get("action"))
            # structured-v1 的 web_sub 会在 expand_steps 中映射为 pbx_login 等
            # 专属 action；这里还原为 web_sub，复用用例级设备配置补参。
            if exp.get("plugin") == "PBXWeb":
                parser_action = "web_sub"
            shim = SimpleNamespace(
                action=parser_action,
                description=exp.get("description") or exp.get("name") or parser_action,
                params=exp.get("params") or {},
            )
            try:
                params = self.build_step_params(shim, test_case, device_config)
            except SelfCallBlockedError:
                # 自呼叫保护异常不能回退为原始参数，否则仍会执行自呼叫。
                raise
            except Exception as e:
                logger.warning(
                    f"structured 步骤补参失败 (case={test_case.case_id} "
                    f"step={exp.get('name')}/{exp.get('action')}): {e}. 使用原始参数。"
                )
                params = shim.params
            skip_reason = _parameter_skip_reason(shim, params, check_web=True)
            if skip_reason:
                item = _skipped_step_item(
                    exp.get("index") or position, shim.description, skip_reason
                )
                if exp.get("name"):
                    item["name"] = exp.get("name")
                    item["node_id"] = (step_map or {}).get(exp.get("name"))
                dropped.append(item)
                skipped.append(item)
                continue
            enriched.append({**exp, "params": params})
        return enriched, {
            "dropped": dropped,
            "skipped": skipped,
            "policy": _unknown_policy(),
            "source": source,
        }

    def build_step_params(
        self, step, test_case: TestCase, device_config: Optional[dict] = None
    ) -> dict:
        """从 StepDef 构建插件动作参数（M7：按动作分发到 _build_* 方法）"""
        from app.config import get_settings
        settings = get_settings()

        params = dict(step.params)
        _bind_step_roles(params, step, test_case)
        device_config = device_config or {}
        registrar_source = (
            params.get("registrar")
            or device_config.get("sip_registrar")
            or device_config.get("registrar")
            or settings.sip_registrar
            or ""
        )
        registrar = first_registrar(registrar_source)

        builder = self._PARAM_BUILDERS.get(step.action)
        if builder is not None:
            builder(params, step, test_case, device_config, registrar)
        # 异常分支动作（expect_timeout/expect_4xx/expect_busy/expect_status）的
        # expected_status / expected_end_reason 已由 StepParser 写入，在 _execute_builtin 中使用
        return params

    # ------------------------------------------------------------------
    # 各动作的参数补齐（就地修改 params）
    # ------------------------------------------------------------------

    @staticmethod
    def _build_register(params, step, test_case, device_config, registrar):
        # 优先使用从步骤描述中提取的 number
        if "number" in params:
            params["extension"] = params.pop("number")
        else:
            params.setdefault("extension", test_case.caller_number or "")
        # 多设备对呼：按分机号判定角色——被叫号码注册到对端设备（registrar/密码
        # 取嵌套 callee_device），其余注册到主叫侧设备；步骤显式参数始终优先。
        callee_cfg = _callee_role_device(test_case, device_config)
        is_callee_role = (
            callee_cfg is not None
            and params.get("extension") is not None
            and str(params.get("extension")) == str(test_case.callee_number or "")
        )
        role_config = callee_cfg if is_callee_role else (device_config or {})
        params.setdefault(
            "password", SipCredentials.resolve(device_config=role_config).password
        )
        if is_callee_role and "registrar" not in params:
            from app.services.device_config import resolve_role_registrar

            params["registrar"] = resolve_role_registrar(callee_cfg) or registrar
        else:
            params.setdefault("registrar", registrar)

    @staticmethod
    def _build_call(params, step, test_case, device_config, registrar):
        """call / off_hook：补齐 from_ua 与 to_uri"""
        caller_ua = _caller_ua_id(test_case)
        allow_self_call = params.pop("allow_self_call", None)
        callee_role = params.pop("callee_role", None)
        if callee_role and not params.get("callee") and not params.get("to_uri"):
            role_number = _case_role_bindings(test_case).get(str(callee_role).upper())
            if not role_number:
                raise RoleBindingError(
                    f"用例『{test_case.case_id}』步骤『{step.description}』"
                    f"无法解析被叫角色 {callee_role} 的号码。"
                )
            params.setdefault("callee", role_number)

        domain = _call_domain(params, test_case, device_config, registrar)
        # 先从步骤描述中提取的主叫/被叫号码补齐
        if "caller" in params and not caller_ua:
            params.setdefault("from_ua", params["caller"])
        if "callee" in params:
            callee = params.pop("callee")
            if callee:
                params.setdefault("to_uri", f"sip:{callee}@{domain}")
        # 如果没有 to_uri，使用 test_case 的 callee_number
        if "to_uri" not in params and test_case.callee_number:
            params["to_uri"] = f"sip:{test_case.callee_number}@{domain}"
        # from_ua：用例 parameters.ua_id（SIP 账号）优先，否则仅在步骤未显式给出时回退。
        # 显式空字符串表示中继入局：主叫是外部对端，不能回退成内部 caller_number。
        if "from_ua" not in params or (test_case.parameters or {}).get("ua_id"):
            params["from_ua"] = caller_ua
        # 真实呼叫动作必须具备 to_uri，否则给出明确可执行的错误，避免 TypeError: missing to_uri。
        # from_ua 可以为空（中继入局场景主叫为外部对端，由中继模拟），仅记录警告不阻断，
        # 避免中继入局用例被整体丢弃而命中 _execute_default 报 "Unsupported action: call"。
        if step.action == "call" and not params.get("to_uri"):
            raise ValueError(
                f"用例『{test_case.case_id or test_case.name or '?'}』步骤"
                f"『{step.description}』缺少被叫号码(callee_number)，无法发起呼叫。"
                f"请在用例中填写主叫/被叫号码，或在步骤中写明号码（如『拨号633001』）。"
            )
        if step.action == "call" and not params.get("from_ua"):
            logger.warning(
                f"用例『{test_case.case_id}』步骤『{step.description}』缺少主叫号码"
                f"(caller_number)，将尝试以空主叫执行（适用于中继入局场景）。"
            )
        if step.action == "call":
            _assert_not_self_call(params, step.description, test_case, allow_self_call)

    @staticmethod
    def _default_ua_callee(params, step, test_case, device_config, registrar):
        """answer：ua_id 默认为被叫"""
        params.setdefault("ua_id", _callee_ua_id(test_case))

    @staticmethod
    def _default_ua_caller(params, step, test_case, device_config, registrar):
        """hangup / disconnect / cancel_forward：ua_id 默认为主叫"""
        params.setdefault("ua_id", _caller_ua_id(test_case))

    @staticmethod
    def _build_dtmf(params, step, test_case, device_config, registrar):
        from app.services.step_parser import extract_dtmf_digits

        params.setdefault("ua_id", _caller_ua_id(test_case))
        if not params.get("digits") and not params.get("dtmf"):
            digits = extract_dtmf_digits(step.description or "")
            if digits:
                params["dtmf"] = digits
        # step_parser 将 DTMF 码存为 params['dtmf']，插件 _dtmf() 期望 'digits'
        if not params.get("digits") and "dtmf" in params:
            params["digits"] = params.pop("dtmf")

    # Engine layer keeps only the pure mappings it needs; the full DTMF feature
    # code table stays in app.protocol.sip.sip_dtmf (engine must not import protocol).
    _FEATURE_CODE_BUILDERS = {
        "number_query": lambda: "*7788#",
        "cancel_all_supplementary": lambda ssss="0000": f"#22*{ssss}#",
    }

    @staticmethod
    def _build_feature_code(params, step, test_case, device_config, registrar):
        if "number" in params:
            params.setdefault("ua_id", params.pop("number"))
        params.setdefault("ua_id", _caller_ua_id(test_case))
        feature_code = params.pop("feature_code", None)
        if feature_code and "code" not in params:
            builder = StepResolver._FEATURE_CODE_BUILDERS.get(feature_code)
            if builder is None:
                raise ValueError(f"Unknown feature code: {feature_code}")
            if feature_code == "cancel_all_supplementary":
                password = (test_case.parameters or {}).get("supplementary_password", "0000")
                params["code"] = builder(ssss=password)
            else:
                params["code"] = builder()

    @staticmethod
    def _build_forward(params, step, test_case, device_config, registrar):
        params.setdefault("ua_id", _caller_ua_id(test_case))
        # FIX(FUNC-EXEC-006): 插件 _register_forward(ua_id, target) 强制要求 target
        # 注意：不要将 target 重命名为 target_number
        if "target" in params:
            return
        target = _find_forward_target(step.description or "", params, test_case)
        if target is not None:
            params["target"] = target
        else:
            logger.warning(
                f"前转步骤无法提取 target (case={test_case.case_id} "
                f"step={step.description})，将尝试以空值执行"
            )

    @staticmethod
    def _build_transfer(params, step, test_case, device_config, registrar):
        """转接（咨询转）：_transfer(ua_id, target)，ua_id 默认为发起转接的主叫"""
        params.setdefault("ua_id", _caller_ua_id(test_case))
        if "target" in params:
            return
        target = _find_transfer_target(step.description or "", test_case)
        if target is not None:
            params["target"] = target

    @staticmethod
    def _build_web(params, step, test_case, device_config, registrar):
        """WebPage navigate 优先使用步骤/用例 URL，其次用例级设备与全局兜底。"""
        if str(params.get("url") or "").strip():
            return
        case_params = test_case.parameters or {}
        for key in ("web_url", "url", "ippbx_web_url"):
            value = case_params.get(key)
            if value:
                params["url"] = value
                return
        from app.config import get_settings

        value = _first_configured(
            device_config,
            ("web_url", "ippbx_web_url"),
            None,
            None,
        )
        if value:
            params["url"] = value
            return
        precondition_url = re.search(
            r"https?://[^\s，。；]+", str(getattr(test_case, "precondition", None) or "")
        )
        if precondition_url:
            params["url"] = precondition_url.group(0).rstrip("）)]")
            return
        value = _first_configured({}, (), get_settings(), "ippbx_web_url")
        if value:
            params["url"] = value

    @staticmethod
    def _build_web_sub(params, step, test_case, device_config, registrar):
        """web_sub → PBXWeb 插件契约：补设备标识并归一化通用调用参数。"""
        from app.services.step_parser import map_web_sub_action

        if "device_id" not in params:
            value = _first_configured(
                device_config, ("device_id", "ip_address"), None, None
            )
            if value:
                params["device_id"] = value

        action = map_web_sub_action(params.get("sub_action", ""))
        if action == "pbx_login":
            # 登录凭据由插件按设备配置 > 全局 settings 解析。
            params.setdefault("device_config", device_config)
            if "url" not in params:
                from app.config import get_settings

                value = _first_configured(
                    device_config,
                    ("web_url", "ippbx_web_url"),
                    get_settings(),
                    "ippbx_web_url",
                )
                if value:
                    params["url"] = value
        elif action == "pbx_call_page_method":
            # StepParser 保留原始 page 键；插件契约使用 page_name。
            if "page_name" not in params and "page" in params:
                params["page_name"] = params.pop("page")
            params.setdefault("params", {})

    @staticmethod
    def _build_ssh(params, step, test_case, device_config, registrar):
        """SSH host 取用例级设备；命令只保留显式或推断出的安全只读命令。"""
        from app.services.step_parser import (
            infer_read_only_ssh_command,
            is_safe_read_only_ssh_command,
        )

        if not is_safe_read_only_ssh_command(params.get("command")):
            params.pop("command", None)
            command = infer_read_only_ssh_command(step.description or "")
            if command:
                params["command"] = command
        if str(params.get("host") or "").strip():
            return
        from app.config import get_settings

        value = _first_configured(
            device_config,
            ("ssh_host", "ippbx_host", "ip_address"),
            get_settings(),
            "ippbx_mysql_host",
        )
        if value:
            params["host"] = value

    _PARAM_BUILDERS: dict = {}


StepResolver._PARAM_BUILDERS = {
    "register": StepResolver._build_register,
    "call": StepResolver._build_call,
    "off_hook": StepResolver._build_call,
    "answer": StepResolver._default_ua_callee,
    "hangup": StepResolver._default_ua_caller,
    "disconnect": StepResolver._default_ua_caller,
    "dtmf": StepResolver._build_dtmf,
    "feature_code": StepResolver._build_feature_code,
    "send_feature_code": StepResolver._build_feature_code,
    "forward": StepResolver._build_forward,
    "register_forward": StepResolver._build_forward,
    "cancel_forward": StepResolver._default_ua_caller,
    "transfer": StepResolver._build_transfer,
    "web": StepResolver._build_web,
    "web_sub": StepResolver._build_web_sub,
    "ssh": StepResolver._build_ssh,
}


def build_default_chain(
    domain: str,
    test_case,
    registrar: str,
    device_config: Optional[dict] = None,
    callee_registrar: Optional[str] = None,
) -> Optional[list[tuple[str, str, Callable]]]:
    """构建功能域默认动作链（无 steps 用例使用）。

    多设备对呼：``callee_registrar`` 为对端设备 registrar（跨机对呼时由
    executor 从嵌套 callee_device 解析传入）；被叫注册密码按 对端设备 →
    to_password 参数 → 主叫侧设备 的优先级解析。
    """
    from app.services.device_config import callee_device_config

    callee_cfg = callee_device_config(device_config)

    def _register_password(tc, key: str) -> str:
        return SipCredentials.resolve(
            explicit=(tc.parameters or {}).get(key),
            device_config=device_config,
        ).password

    def _callee_register_password(tc, key: str) -> str:
        return SipCredentials.resolve(
            explicit=(tc.parameters or {}).get(key),
            device_config=callee_cfg or device_config,
        ).password

    callee_target_registrar = callee_registrar or registrar

    def _register_caller(tc):
        return {
            "extension": _caller_ua_id(tc),
            "password": _register_password(tc, "from_password"),
            "registrar": registrar,
        }

    def _register_callee(tc):
        return {
            "extension": _callee_ua_id(tc),
            "password": _callee_register_password(tc, "to_password"),
            "registrar": callee_target_registrar,
        }

    def _make_call(tc):
        return {
            "from_ua": _caller_ua_id(tc),
            "to_uri": f"sip:{_callee_ua_id(tc)}@{registrar}",
        }

    default_chains: dict[str, list[tuple[str, str, Callable]]] = {
        "basic_call": [
            ("register_caller", "register", _register_caller),
            ("register_callee", "register", _register_callee),
            ("make_call", "call", _make_call),
            (
                "answer",
                "answer",
                lambda tc: {
                    "ua_id": _callee_ua_id(tc),
                },
            ),
            (
                "wait",
                "wait",
                lambda tc: {"duration": 5},
            ),
            (
                "hangup",
                "hangup",
                lambda tc: {
                    "ua_id": _caller_ua_id(tc),
                },
            ),
        ],
        "supplementary": [
            ("register", "register", _register_caller),
        ],
        "trunk": [
            # 注意：不在此链中包含 "register" 步骤，因为 SipTrunkPlugin
            # 不支持 register 动作（它模拟对端中继响应，不负责终端注册）。
            # 终端 UA 注册由 _execute_single 中的自动注册逻辑在 call 动作
            # 前自动完成（见 registered_uas 检查）。
            ("make_call", "call", _make_call),
        ],
    }

    chain = default_chains.get(domain)
    if chain and any(action == "call" for _, action, _ in chain):
        call_params = {
            "from_ua": _caller_ua_id(test_case),
            "to_uri": f"sip:{_callee_ua_id(test_case)}@{registrar}",
        }
        _assert_not_self_call(call_params, "默认呼叫链", test_case)
    return chain
