"""flow-v1 的规范句式：节点 ↔ NL 句子（附录 B）。

原则
----
- 渲染器只用 ``step_parser`` 能还原的句式；少数无解析器覆盖的动作（hold/unhold/
  cancel_forward）由本模块的固定句式 + 本地覆盖识别，保证同一文本不会被解析成
  别的动作；
- 解析优先本地固定句式（摘机/挂机/应答/条件/断言/循环），其余退回
  ``step_parser.parse_test_steps``；
- 渲染与解析对同一节点必须得到同一组语义字段（C12 往返幂等的基础）。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from app.services.flow_graph.model import (
    _TEXT_PARAM_KEYS,
    ASSERTION_TYPES,
    FLOW_ACTIONS,
    slug_node_id,
)
from app.services.step_parser import StepDef, parse_test_steps

# 动作 → 中文短标签（新建节点默认描述；也是无法生成规范句时的兜底）。
ACTION_LABELS: dict[str, str] = {
    "register": "注册",
    "call": "呼叫",
    "answer": "应答",
    "hangup": "挂机",
    "dtmf": "发送DTMF",
    "wait": "等待",
    "off_hook": "摘机",
    "hold": "保持通话",
    "unhold": "取消保持",
    "transfer": "转接",
    "forward": "前转",
    "cancel_forward": "取消前转",
    "feature_code": "功能码",
    "web_sub": "Web操作",
    "ssh": "SSH命令",
    "expect_timeout": "超时",
    "expect_4xx": "空号",
    "expect_busy": "遇忙",
    "expect_status": "期望状态码",
    "verify": "验证",
}

# hold/unhold/cancel_forward 没有 step_parser 关键词，用固定句 + 本地覆盖识别。
_LOCAL_SENTENCE_ACTIONS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"^保持通话$"), "hold"),
    (re.compile(r"^取消保持$"), "unhold"),
    (re.compile(r"^取消前转(?:至\s*\S+)?$"), "cancel_forward"),
    (re.compile(r"^撤销前转(?:至\s*\S+)?$"), "cancel_forward"),
)

# 号码既可以是字面量，也可以是运行时变量（flow-v1 常规写法 ${caller}/${callee}）。
# 只认字面量会让「注册号码${caller}」回退到 step_parser 被解析成 call，C12 往返失配。
_NUMBER_PATTERN = r"(?:\$\{[^}]+\}|\d{3,})"
_ROLE_PREFIX_RE = re.compile(
    rf"^(主叫|被叫|用户)({_NUMBER_PATTERN})(摘机|挂机|应答|取消保持|保持通话)$"
)
_REGISTER_RE = re.compile(rf"^注册号码\s*({_NUMBER_PATTERN})$")
_CALL_RE = re.compile(
    rf"^(?:(主叫|被叫|用户)\s*({_NUMBER_PATTERN})\s*)?(?:呼叫|拨号)\s*({_NUMBER_PATTERN})$"
)
_TALK_RE = re.compile(r"^双方通话\s*(\d+(?:\.\d+)?)\s*秒$")
_WAIT_RE = re.compile(r"^等待\s*(\d+(?:\.\d+)?)\s*秒$")
_DTMF_RE = re.compile(r"^发送\s*DTMF\s*([0-9*#+]+)$", re.IGNORECASE)
_TRANSFER_RE = re.compile(rf"^转接至\s*({_NUMBER_PATTERN})$")
_FORWARD_RE = re.compile(rf"^前转至\s*({_NUMBER_PATTERN})$")
_CANCEL_FORWARD_RE = re.compile(rf"^取消前转至\s*({_NUMBER_PATTERN})$")
_BUSY_RE = re.compile(r"^(?:遇忙|期望遇忙)\s*(?:\(486\)|（486）)?$")
_TIMEOUT_RE = re.compile(r"^超时\s*(\d+)\s*秒$")
_EMPTY_NUMBER_RE = re.compile(r"^空号\s*(?:\(404\)|（404）)?$")
_STATUS_RE = re.compile(r"^期望收到\s*(\d{3})$")
_FEATURE_RE = re.compile(r"^(拨|发送)\s*(撤销码|查询本机号码)$")
_WEB_RE = re.compile(r"^web\s*[:：]\s*([\u4e00-\u9fa5\w]+)(?:\((.*)\))?$", re.IGNORECASE)
_SSH_RE = re.compile(r"^SSH\s*执行\s*[:：]\s*(.+)$", re.IGNORECASE)
_VERIFY_RE = re.compile(r"^验证$")
_CONDITION_RE = re.compile(r"^如果\s*(.+?)\s*则(执行后续分支|按运行期条件执行)$")
_ASSERTION_RE = re.compile(r"^断言\[([A-Za-z_]+)\](?:\[(required|optional)\])?\s*(.*)$")
_LOOP_RE = re.compile(r"^重复\s*(\d+)\s*次$")
_ANALOG_RE = re.compile(r"^模拟线路场景\s+([A-Za-z0-9_]+)\s+端口\s*(-?\d+)(?:\s+参数\s+(.+))?$")
_ANALOG_PARAM_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)")
_NUMBER_IN_TEXT_RE = re.compile(rf"({_NUMBER_PATTERN})")


class SentenceError(ValueError):
    """句子无法解析为节点。"""


def _wording_matches(node: dict[str, Any], description: str, case: Any) -> bool:
    """原始措辞是否与节点动作/参数一致（一致则保留措辞）。"""
    try:
        parsed = parse_sentence(description, case=case)
    except Exception:  # pragma: no cover - 防御：解析异常按不一致处理
        return False
    if parsed.get("type") != "action" or parsed.get("action") != node.get("action"):
        return False
    params = _params(node)
    parsed_params = parsed.get("params") or {}
    for key in _TEXT_PARAM_KEYS.get(str(node.get("action")), ()):
        if _num(parsed_params.get(key)) != _num(params.get(key)):
            return False
    if str(node.get("action")) == "wait":
        if (parsed.get("phase") or "") != (node.get("phase") or ""):
            return False
    return True


# ---------------------------------------------------------------------------
# 上下文
# ---------------------------------------------------------------------------

def _value(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def case_numbers(case: Any) -> tuple[str, str]:
    """用例主/被叫号码（case 可为模型或字典）。"""
    caller = str(_value(case, "caller_number", "") or "")
    callee = str(_value(case, "callee_number", "") or "")
    return caller, callee


def role_label(number: Any, case: Any) -> str:
    """号码 → 主叫/被叫/用户（用于摘机、挂机、应答句式）。"""
    text = str(number or "")
    if not text:
        return "用户"
    caller, callee = case_numbers(case)
    if text == caller:
        return "主叫"
    if text == callee:
        return "被叫"
    return "用户"


def _num(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _params(node: dict[str, Any]) -> dict[str, Any]:
    params = node.get("params")
    return params if isinstance(params, dict) else {}


def _analog_value_to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(_analog_value_to_text(item) for item in value)
    return str(value)


def _analog_value_from_text(text: str) -> Any:
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if "," in text:
        return [_analog_value_from_text(item) for item in text.split(",")]
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else number


def _analog_sentence(params: dict[str, Any]) -> str:
    scenario = str(params.get("scenario") or "fxs_inbound_answer")
    port = params.get("port", 0)
    extras: list[str] = []
    for key in sorted(params):
        if key in {"scenario", "port"}:
            continue
        value = params.get(key)
        if value is None or isinstance(value, dict):
            continue
        extras.append(f"{key}={_analog_value_to_text(value)}")
    sentence = f"模拟线路场景 {scenario} 端口{port}"
    if extras:
        sentence += " 参数 " + " ".join(extras)
    return sentence


def _node_from_analog(sentence: str) -> dict[str, Any] | None:
    match = _ANALOG_RE.match(sentence)
    if not match:
        return None
    params: dict[str, Any] = {
        "scenario": match.group(1),
        "port": int(match.group(2)),
    }
    for key, raw in _ANALOG_PARAM_RE.findall(match.group(3) or ""):
        params[key] = _analog_value_from_text(raw)
    return {
        "type": "action",
        "action": "analog_case",
        "params": params,
        "description": sentence,
        "confidence": 0.95,
    }


def node_sentence(node: dict[str, Any]) -> str:
    """节点的规范句子（未编号）。落库的 ``test_steps`` 就用它按拓扑序编号。"""
    node_type = node.get("type")
    if node_type == "unmapped":
        return str(node.get("text") or node.get("description") or "").strip()
    if node_type == "condition":
        suffix = "按运行期条件执行" if (node.get("scope") or "static") == "runtime" else "执行后续分支"
        return f"如果 {str(node.get('expr') or '').strip()} 则{suffix}"
    if node_type == "loop":
        return f"重复 {int(node.get('max_iterations') or 1)} 次"
    if node_type == "assertion":
        assertion = node.get("assertion") or {}
        level = "required" if assertion.get("required", True) else "optional"
        return f"断言[{assertion.get('type')}][{level}] {node.get('description') or ''}".strip()
    if node_type != "action":
        return str(node.get("description") or "").strip()

    action = str(node.get("action") or "")
    params = _params(node)
    description = str(node.get("description") or "").strip()

    # 措辞保留：用户/存量用例的原始描述只要与节点语义一致，就原样输出，
    # 渲染器只在参数与措辞不一致时才改写为规范句式（§4.3）。
    if description and _wording_matches(node, description, node.get("_case")):
        return description

    def _fallback() -> str:
        return description or ACTION_LABELS.get(action, action)

    if action == "analog_case":
        return _analog_sentence(params)
    if action == "register":
        extension = _num(params.get("extension"))
        return f"注册号码{extension}" if extension else _fallback()
    if action == "call":
        callee = _num(params.get("callee"))
        if not callee:
            return _fallback()
        from_ua = _num(params.get("from_ua"))
        return f"主叫{from_ua}呼叫{callee}" if from_ua else f"呼叫{callee}"
    if action == "off_hook":
        number = _num(params.get("from_ua") or params.get("ua_id"))
        return f"{role_label(number, node.get('_case'))}{number}摘机" if number else _fallback()
    if action in {"hangup", "answer", "hold", "unhold"}:
        number = _num(params.get("ua_id") or params.get("number"))
        if action == "answer":
            return f"{role_label(number, node.get('_case'))}{number}应答" if number else _fallback()
        if action == "hangup":
            return f"{role_label(number, node.get('_case'))}{number}挂机" if number else _fallback()
        label = "保持通话" if action == "hold" else "取消保持"
        return f"{role_label(number, node.get('_case'))}{number}{label}" if number else f"{label}"
    if action == "wait":
        duration = _num(params.get("duration"))
        if not duration:
            return _fallback()
        return f"双方通话{duration}秒" if node.get("phase") == "talk" else f"等待{duration}秒"
    if action == "dtmf":
        digits = _num(params.get("digits") or params.get("dtmf"))
        return f"发送 DTMF {digits}" if digits else _fallback()
    if action == "transfer":
        target = _num(params.get("target"))
        return f"转接至{target}" if target else _fallback()
    if action == "forward":
        target = _num(params.get("target"))
        return f"前转至{target}" if target else _fallback()
    if action == "cancel_forward":
        target = _num(params.get("target"))
        return f"取消前转至{target}" if target else "取消前转"
    if action == "expect_busy":
        return "遇忙(486)"
    if action == "expect_timeout":
        timeout = _num(params.get("timeout"))
        return f"超时{timeout}秒" if timeout else "超时30秒"
    if action == "expect_4xx":
        return "空号(404)"
    if action == "expect_status":
        status = _num(params.get("expected_status"))
        return f"期望收到{status}" if status else _fallback()
    if action == "feature_code":
        code = str(params.get("feature_code") or "")
        if code == "cancel_all_supplementary":
            return "拨撤销码"
        if code == "number_query":
            return "查询本机号码"
        return _fallback()
    if action == "web_sub":
        sub = str(params.get("sub_action") or "").strip()
        if not sub:
            return _fallback()
        extras = {
            key: value
            for key, value in params.items()
            if key in {"page_name", "method", "url"} and value not in (None, "")
        }
        suffix = ",".join(f"{key}={value}" for key, value in extras.items())
        return f"web:{sub}" + (f"({suffix})" if suffix else "")
    if action == "ssh":
        command = str(params.get("command") or "").strip()
        return f"SSH 执行：{command}" if command else _fallback()
    if action == "verify":
        return "验证"
    return _fallback()


def render_text(flow: dict[str, Any], *, case: Any = None) -> str:
    """IR → 编号文本（C3 的唯一文本来源）。"""
    from app.services.flow_graph.model import text_nodes

    lines: list[str] = []
    for index, node in enumerate(text_nodes(flow), start=1):
        decorated = {**node, "_case": case} if node.get("type") == "action" else node
        sentence = node_sentence(decorated).strip()
        if not sentence:
            continue
        lines.append(f"{index}.{sentence}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 句子 → 节点
# ---------------------------------------------------------------------------

def _normalize_action(action: str, params: dict[str, Any]) -> str:
    """修正 step_parser 的动作判定（只针对规范句式的已知歧义）。"""
    if action == "register_forward":
        return "forward"
    if action == "web":
        return "web_sub"
    return action


def _normalize_params(action: str, params: dict[str, Any]) -> dict[str, Any]:
    """把 step_parser 的参数整理成 IR 参数名（与渲染器对称）。"""
    clean: dict[str, Any] = {}

    def _take(*names: str) -> str:
        for name in names:
            value = params.get(name)
            if value not in (None, ""):
                return str(value)
        return ""

    if action == "register":
        extension = _take("extension", "number")
        if extension:
            clean["extension"] = extension
    elif action == "call":
        callee = _take("callee", "target")
        if callee:
            clean["callee"] = callee
        from_ua = _take("from_ua", "caller")
        if from_ua:
            clean["from_ua"] = from_ua
    elif action == "off_hook":
        number = _take("from_ua", "ua_id", "number", "caller")
        if number:
            clean["from_ua"] = number
    elif action in {"hangup", "answer", "hold", "unhold"}:
        number = _take("ua_id", "number", "callee", "caller")
        if number:
            clean["ua_id"] = number
    elif action == "wait":
        duration = _take("duration", "timeout")
        if duration:
            clean["duration"] = _as_number(duration)
    elif action == "dtmf":
        digits = _take("digits", "dtmf")
        if digits:
            clean["digits"] = digits
    elif action in {"transfer", "forward", "cancel_forward"}:
        target = _take("target")
        if target:
            clean["target"] = target
    elif action == "expect_busy":
        clean["expected_status"] = "486"
    elif action == "expect_timeout":
        clean["timeout"] = int(float(_take("timeout") or 30))
    elif action == "expect_4xx":
        clean["expected_status"] = "404"
    elif action == "expect_status":
        status = _take("expected_status")
        if status:
            clean["expected_status"] = status
    elif action == "feature_code":
        code = _take("feature_code")
        if code:
            clean["feature_code"] = code
    elif action == "web_sub":
        sub = _take("sub_action")
        if sub:
            clean["sub_action"] = sub
        for key in ("page_name", "method", "url"):
            if params.get(key) not in (None, ""):
                clean[key] = str(params[key])
    elif action == "ssh":
        command = _take("command")
        if command:
            clean["command"] = command
    else:
        # 其余动作保留可文本化参数，避免静默丢失
        for key, value in params.items():
            if isinstance(value, (str, int, float)) and value not in (None, ""):
                clean[key] = value
    return clean


def _as_number(text: str) -> int | float:
    try:
        value = float(text)
    except (TypeError, ValueError):
        return text
    return int(value) if value.is_integer() else value


def _confidence(action: str, params: dict[str, Any], *, local: bool) -> float:
    if action in {"off_hook", "call"}:
        return 0.98
    if action in {"answer", "wait", "hangup"}:
        return 0.95
    if action in {"register", "dtmf"}:
        return 0.9
    if action in {"condition", "assertion", "loop"}:
        return 0.9 if local else 0.7
    if not params:
        return 0.6
    return 0.8


def _node_from_local(text: str) -> dict[str, Any] | None:
    match = _ROLE_PREFIX_RE.match(text)
    if match:
        role, number, verb = match.groups()
        if verb == "摘机":
            return {"type": "action", "action": "off_hook", "params": {"from_ua": number},
                    "description": text, "confidence": 0.98}
        if verb in {"应答", "挂机", "取消保持", "保持通话"}:
            action = {"应答": "answer", "挂机": "hangup", "取消保持": "unhold", "保持通话": "hold"}[verb]
            return {"type": "action", "action": action, "params": {"ua_id": number},
                    "description": text, "confidence": 0.95}
        return None

    for pattern, action in _LOCAL_SENTENCE_ACTIONS:
        if pattern.match(text):
            params: dict[str, Any] = {}
            target = _NUMBER_IN_TEXT_RE.search(text)
            if action == "cancel_forward" and target:
                params["target"] = target.group(1)
            return {"type": "action", "action": action, "params": params,
                    "description": text, "confidence": 0.9}

    analog = _node_from_analog(text)
    if analog is not None:
        return analog

    match = _REGISTER_RE.match(text)
    if match:
        return {"type": "action", "action": "register", "params": {"extension": match.group(1)},
                "description": text, "confidence": 0.9}
    match = _CALL_RE.match(text)
    if match:
        role, number, callee = match.groups()
        params = {"callee": callee}
        if number:
            params["from_ua"] = number
        return {"type": "action", "action": "call", "params": params,
                "description": text, "confidence": 0.98}
    for pattern, action, key, cast, phase in (
        (_TALK_RE, "wait", "duration", _as_number, "talk"),
        (_WAIT_RE, "wait", "duration", _as_number, "pause"),
        (_DTMF_RE, "dtmf", "digits", str, None),
        (_TRANSFER_RE, "transfer", "target", str, None),
        (_FORWARD_RE, "forward", "target", str, None),
        (_CANCEL_FORWARD_RE, "cancel_forward", "target", str, None),
        (_TIMEOUT_RE, "expect_timeout", "timeout", lambda v: int(float(v)), None),
        (_STATUS_RE, "expect_status", "expected_status", str, None),
    ):
        match = pattern.match(text)
        if match:
            spec = {"type": "action", "action": action,
                    "params": {key: cast(match.group(1))},
                    "description": text, "confidence": _confidence(action, {key: 1}, local=True)}
            if phase:
                spec["phase"] = phase
            return spec
    if _BUSY_RE.match(text):
        return {"type": "action", "action": "expect_busy", "params": {"expected_status": "486"},
                "description": text, "confidence": 0.9}
    if _EMPTY_NUMBER_RE.match(text):
        return {"type": "action", "action": "expect_4xx", "params": {"expected_status": "404"},
                "description": text, "confidence": 0.9}
    match = _FEATURE_RE.match(text)
    if match:
        code = "cancel_all_supplementary" if "撤销" in match.group(2) else "number_query"
        return {"type": "action", "action": "feature_code", "params": {"feature_code": code},
                "description": text, "confidence": 0.9}
    match = _WEB_RE.match(text)
    if match:
        params: dict[str, Any] = {"sub_action": match.group(1)}
        if match.group(2):
            for part in re.split(r"[,，]\s*", match.group(2)):
                kv = re.match(r"(\w+)\s*=\s*(.*)", part.strip())
                if kv:
                    params[kv.group(1)] = kv.group(2).strip()
        return {"type": "action", "action": "web_sub", "params": params,
                "description": text, "confidence": 0.9}
    match = _SSH_RE.match(text)
    if match:
        return {"type": "action", "action": "ssh", "params": {"command": match.group(1).strip()},
                "description": text, "confidence": 0.85}
    if _VERIFY_RE.match(text):
        return {"type": "action", "action": "verify", "params": {},
                "description": text, "confidence": 0.8}

    match = _CONDITION_RE.match(text)
    if match:
        scope = "runtime" if match.group(2) == "按运行期条件执行" else "static"
        return {"type": "condition", "expr": match.group(1).strip(), "scope": scope,
                "description": text, "confidence": 0.9}
    match = _LOOP_RE.match(text)
    if match:
        return {"type": "loop", "max_iterations": int(match.group(1)), "body": [],
                "description": text, "confidence": 0.9}
    match = _ASSERTION_RE.match(text)
    if match:
        assertion_type = match.group(1)
        level = match.group(2) or "required"
        return {
            "type": "assertion",
            "assertion": {"type": assertion_type, "required": level == "required"},
            "description": (match.group(3) or "").strip(),
            "confidence": 0.9,
        }
    return None


def _parse_sentence_uncached(sentence: str) -> dict[str, Any]:
    local = _node_from_local(sentence)
    if local is not None:
        return local

    parsed = parse_test_steps(sentence)
    if parsed:
        step: StepDef = parsed[0]
        action = _normalize_action(step.action, step.params)
        if action in FLOW_ACTIONS:
            params = _normalize_params(action, step.params)
            return {
                "type": "action",
                "action": action,
                "params": params,
                "description": sentence,
                "confidence": _confidence(action, params, local=False),
            }
    return {
        "type": "unmapped",
        "text": sentence,
        "description": sentence,
        "suggestion": "无法识别为可执行动作，请用图/列表编辑或改写这句",
        "confidence": 0.0,
    }


@lru_cache(maxsize=8192)
def _parse_sentence_json(sentence: str) -> str:
    """同一句在渲染/校验/同步中会被解析多次；缓存成 JSON 保证每次返回新对象。"""
    return json.dumps(
        _parse_sentence_uncached(sentence), ensure_ascii=False, sort_keys=True
    )


def parse_sentence(text: str, *, case: Any = None) -> dict[str, Any]:
    """单句 → 节点（不含 id）。无法识别时返回 ``unmapped`` 节点。"""
    sentence = str(text or "").strip()
    return json.loads(_parse_sentence_json(sentence))


def make_node(
    spec: dict[str, Any],
    *,
    node_id: str,
    index: int,
    origin: str = "nl",
    case: Any = None,
) -> dict[str, Any]:
    """把 parse_sentence 的结果包装为完整节点（补 id/position/source）。"""
    from app.services.flow_graph.model import make_position

    node = {
        "id": node_id,
        "type": spec.get("type") or "unmapped",
        "description": spec.get("description") or "",
        "source": {
            "origin": origin,
            "confidence": spec.get("confidence"),
        },
        "position": make_position(index),
    }
    for key in ("action", "params", "expr", "scope", "assertion", "max_iterations", "body", "text", "suggestion", "phase"):
        if spec.get(key) not in (None, ""):
            node[key] = spec[key]
    if node["type"] == "action" and not node.get("params"):
        node["params"] = {}
    if node["type"] == "unmapped" and not node.get("text"):
        node["text"] = node["description"]
    return node


def next_node_id(action: str, existing: set[str]) -> str:
    """生成不与现有 id 冲突的稳定 id。"""
    index = 1
    while slug_node_id(action, index) in existing:
        index += 1
    return slug_node_id(action, index)


def is_assertion_type(value: str) -> bool:
    return value in ASSERTION_TYPES
