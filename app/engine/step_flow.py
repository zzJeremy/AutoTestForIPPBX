"""
step_flow — 结构化步骤编排（structured-v1）纯变换模块。

设计文档: docs/design/structured-steps-design.md

职责：
- validate_steps_structured(data): 校验结构化步骤声明，返回错误列表（空=通过）；
- expand_steps(data, variables): 展开变量替换 / when 条件跳过 / times 重复，
  输出执行器可直接消费的步骤字典 {"name", "description", "plugin", "action", "params"}。

刻意约束（避免与并行改动耦合）：
- 只导入 stdlib 与本仓库 actions 注册表（stdlib-only 模块，不引入 app 依赖环）；
  registrar 等环境参数由调用方注入，本模块只做纯变换（参数补齐仍由引擎侧
  step_resolver 负责）；
- 条件求值为白名单语法（exists / == / != / in / 数值比较，均可选 not 前缀），
  禁止 eval()；
- plugin/action 映射与词汇表统一来自 app.engine.actions（F-02 收敛，唯一事实源）。
"""

from __future__ import annotations

import copy
import re

from app.engine.actions import (
    ACTION_PLUGIN_MAP,
    WEB_SUB_ACTION_MAP,
    WEB_SUB_DEFAULT_ACTION,
)

# ---- 词汇表 ----

STEPS_FORMAT = "structured-v1"

# v1 动作词汇表（与 step_parser 动作名一致，显式编排不允许自然语言歧义）。
# 由 actions 注册表派生，因此是"全部动作"（含 capacity/sipp 压测模板动作）；
# flow-v1 的图白名单另见 actions.FLOW_ACTION_NAMES（排除 capacity/sipp）。
ACTIONS: frozenset[str] = frozenset(ACTION_PLUGIN_MAP)

# action → (plugin, plugin_action) 与 step_resolver 同源（app.engine.actions）。


# 结构化步骤的合法顶层字段；未知字段一律报错（显式编排的意义就在于可校验，
# 例如 "param" 这类手误必须被拦下而不是静默丢弃）。
_VALID_STEP_KEYS = frozenset({
    "name", "description", "action", "params", "when", "times", "interval", "capture",
    # 兼容 structured-v1 旧数据：导入用例的步骤带 plugin（builtin/SipTerminal 等）。
    # 执行期只按 action 解析，plugin 仅作历史标注；不接收会让老用例在执行前整条失败。
    "plugin",
    # P1.3 运行期守卫：与 when 同语法，在执行器 _run_step 入口按执行期变量求值。
    # 需要特性开关 IPPBX_FLOW_RUN_WHEN（关闭时含 run_when 的步骤拒绝激活）。
    "run_when",
})

# 设备配置可注入展开期变量的白名单（flow-v1 静态条件用 device.* 命名空间）。
# 只允许非凭据键：registrar/password/ua_id 等标识或凭据键禁止注入，避免
# ${var} 替换后写进步骤文本与执行日志（见设计 §6.4）。
DEVICE_VAR_ALLOWLIST: frozenset[str] = frozenset({
    "device_type", "device_model", "board_type", "board_types", "fxs_ports",
    "fxs_port", "fxo_port", "voip_ports", "supports_dtmf", "supports_hold",
    "supports_pri", "supports_sip_trunk", "caller_interface", "callee_interface",
    "protocol", "access_mode", "vendor", "version",
})


def device_variables(device_config: dict | None) -> dict:
    """按白名单从设备配置提取 ``device.*`` 变量（不含凭据键）。"""
    if not isinstance(device_config, dict):
        return {}
    return {
        key: device_config[key]
        for key in DEVICE_VAR_ALLOWLIST
        if key in device_config and device_config[key] is not None
    }

_VAR_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
# 捕获路径：params.xxx（展开期可求值）/ result.xxx（执行期，需执行器集成）
_CAPTURE_PATH_RE = re.compile(r"^(params|result)(?:\.[A-Za-z_]\w*)+$")


# ---- 输入形态 ----

def _unwrap(data) -> tuple[list | None, list[str]]:
    """接受 list 或 {"format": "structured-v1", "steps": [...]} 两种输入。

    Returns:
        (steps 或 None, 错误列表)；steps 非 None 表示可继续逐条校验/展开。
    """
    if isinstance(data, list):
        return data, []
    if isinstance(data, dict):
        errors: list[str] = []
        fmt = data.get("format")
        if fmt != STEPS_FORMAT:
            errors.append(f"format 必须为 '{STEPS_FORMAT}'，实际: {fmt!r}")
        steps = data.get("steps")
        if not isinstance(steps, list):
            errors.append("steps 必须为数组")
            return None, errors
        return steps, errors
    return None, [
        "steps_structured 必须为步骤数组或 {'format': 'structured-v1', 'steps': [...]}"
    ]


# ---- when 条件：白名单语法，禁止 eval ----

_WHEN_EXISTS_RE = re.compile(r"^\s*(not\s+)?exists\s+([A-Za-z_]\w*(?:\.\w+)*)\s*$")
_WHEN_IN_RE = re.compile(r"^\s*(not\s+)?([A-Za-z_]\w*(?:\.\w+)*)\s+in\s+(.+?)\s*$")
_WHEN_NUM_RE = re.compile(
    r"^\s*(not\s+)?([A-Za-z_]\w*(?:\.\w+)*)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$"
)
# (?!=)：禁止把 '===' 里多余的 '=' 吸进比较右值（'x === y' 必须判为语法错误）
_WHEN_CMP_RE = re.compile(r"^\s*(not\s+)?([A-Za-z_]\w*(?:\.\w+)*)\s*(==|!=)\s*(?!=)(.+?)\s*$")

_WHEN_GRAMMAR_HINT = (
    "支持的语法: 'exists x' / 'x == 值' / 'x != 值' / 'x in a,b,c' / "
    "'x > 3'（>= <= < 同理），均可选 'not ' 前缀，多个条件可用 'and' 连接；"
    "值可加单/双引号（求值时去除）"
)

_QUOTES_PAIRS = {"'": "'", '"': '"', "‘": "’", "“": "”"}


def _split_conjunction(expr: str) -> list[str]:
    """按顶层 ' and ' / '&&' 拆分条件；引号内的 and 不拆。"""
    parts: list[str] = []
    buffer: list[str] = []
    quote: str | None = None
    index = 0
    text = str(expr or "")
    while index < len(text):
        char = text[index]
        if quote is not None:
            buffer.append(char)
            if char == quote:
                quote = None
            index += 1
            continue
        if char in _QUOTES_PAIRS:
            quote = _QUOTES_PAIRS[char]
            buffer.append(char)
            index += 1
            continue
        if char == "&" and text[index:index + 2] == "&&":
            parts.append("".join(buffer).strip())
            buffer = []
            index += 2
            continue
        if (
            char in " \t"
            and text[index:index + 5].lower() == " and "
        ):
            parts.append("".join(buffer).strip())
            buffer = []
            index += 5
            continue
        buffer.append(char)
        index += 1
    parts.append("".join(buffer).strip())
    return [part for part in parts if part]



def _strip_quotes(text: str) -> str:
    """去除比较值两侧成对的单/双引号（'yes'、\"yes\"、'yes' 均按 yes 比较）。"""
    if len(text) >= 2:
        first = text[0]
        closer = _QUOTES_PAIRS.get(first)
        if closer and text[-1] == closer:
            return text[1:-1]
    return text


def _compile_when_error(expr: str) -> str | None:
    """when 语法静态检查；合法返回 None，非法返回错误描述。"""
    atoms = _split_conjunction(expr)
    if not atoms:
        return f"'{expr}'；{_WHEN_GRAMMAR_HINT}"
    for atom in atoms:
        if not (
            _WHEN_EXISTS_RE.match(atom)
            or _WHEN_IN_RE.match(atom)
            or _WHEN_NUM_RE.match(atom)
            or _WHEN_CMP_RE.match(atom)
        ):
            return f"'{atom}'；{_WHEN_GRAMMAR_HINT}"
    return None


_MISSING = object()


def _lookup(variables: dict, path: str):
    """按 'a.b.c' 点路径查嵌套 dict；查不到返回 _MISSING 哨兵。"""
    cur = variables
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


def _to_text(value) -> str:
    """变量 → 比较文本：None→''，True/False→'true'/'false'，其余 str()。"""
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _as_number(value) -> float | None:
    """可解析为数字则返回 float，否则 None（bool 不算数字）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _compare(left: float, op: str, right: float) -> bool:
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    if op == "<":
        return left < right
    return left <= right  # "<="


def _is_undefined(value) -> bool:
    return value is _MISSING or value is None


def evaluate_when(expr: str, variables: dict) -> bool:
    """求值 when 表达式（白名单语法）。

    语义约定：
    - 未定义（或 None）变量参与比较/in/数值比较时整个条件为 False（保守跳过）；
      需要显式区分"未定义"请用 exists / not exists 守卫；
    - == / != 先尝试数值比较（"200" 与 200 相等），失败再按文本比较；
    - in 的右侧为逗号分隔的字面量列表，支持数值等值回退；
    - 'not ' 前缀对最终结果取反。
    """
    variables = variables or {}

    atoms = _split_conjunction(expr)
    if len(atoms) > 1:
        # 合取：任一原子为假即整体为假（嵌套条件/循环守卫用）。
        return all(evaluate_when(atom, variables) for atom in atoms)

    m = _WHEN_EXISTS_RE.match(expr)
    if m:
        neg, path = m.group(1), m.group(2)
        value = _lookup(variables, path)
        result = not _is_undefined(value)
        return (not result) if neg else result

    m = _WHEN_IN_RE.match(expr)
    if m:
        neg, path, rhs = m.group(1), m.group(2), m.group(3)
        value = _lookup(variables, path)
        if _is_undefined(value):
            return bool(neg)
        candidates = [_strip_quotes(p) for p in (q.strip() for q in rhs.split(","))]
        candidates = [c for c in candidates if c]
        text = _to_text(value)
        num = _as_number(value)
        hit = text in candidates or (
            num is not None and any(_as_number(c) == num for c in candidates)
        )
        return (not hit) if neg else hit

    m = _WHEN_NUM_RE.match(expr)
    if m:
        neg, path, op, rhs = m.group(1), m.group(2), m.group(3), m.group(4)
        value = _lookup(variables, path)
        left = _as_number(value)
        if left is None:
            return bool(neg)
        result = _compare(left, op, float(rhs))
        return (not result) if neg else result

    m = _WHEN_CMP_RE.match(expr)
    if m:
        neg, path, op, rhs = m.group(1), m.group(2), m.group(3), m.group(4)
        value = _lookup(variables, path)
        if _is_undefined(value):
            return bool(neg)
        rhs_text = _strip_quotes(substitute_variables(rhs, variables))
        left_num, right_num = _as_number(value), _as_number(rhs_text)
        if left_num is not None and right_num is not None:
            result = _compare(left_num, op, right_num)
        else:
            result = (_to_text(value) == rhs_text) if op == "==" else (_to_text(value) != rhs_text)
        return (not result) if neg else result

    # 不可达：validate_steps_structured 已拦截非法语法；防御性返回 False
    return False


# ---- 变量替换 ----

_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_]\w*(?:\.\w+)*)\}")

_IMMUTABLE_PARAM_TYPES = (str, int, float, bool, type(None))


def _copy_params(params: dict) -> dict:
    """步骤展开副本：全为不可变标量时浅拷贝，含嵌套容器时深拷贝。

    执行器会就地修改 params 顶层键，重复步骤必须各自持有独立副本；嵌套
    （dict/list 等可能被插件修改的值）仍走 deepcopy 保持与旧行为一致。
    """
    if all(isinstance(value, _IMMUTABLE_PARAM_TYPES) for value in params.values()):
        return dict(params)
    return copy.deepcopy(params)


def substitute_variables(text: str, variables: dict) -> str:
    """替换文本中的 ${var} / ${a.b}；未定义的引用原样保留。"""
    def _replace(m: re.Match) -> str:
        value = _lookup(variables or {}, m.group(1))
        return _to_text(value) if value is not _MISSING else m.group(0)

    return _VAR_REF_RE.sub(_replace, text)


def substitute_deep(value, variables: dict):
    """递归替换 str 值中的 ${var}；dict 的键不替换（避免结构意外变化）。"""
    if isinstance(value, str):
        return substitute_variables(value, variables)
    if isinstance(value, dict):
        return {k: substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


def lookup_path(variables: dict, path: str):
    """公开封装：按 'a.b.c' 点路径查值；查不到返回 None（执行器 capture 消费用）。"""
    value = _lookup(variables or {}, path)
    return None if value is _MISSING else value


# ---- 校验 ----

def validate_steps_structured(data) -> list[str]:
    """校验结构化步骤声明。

    Args:
        data: list[dict] 或 {"format": "structured-v1", "steps": [...]}。

    Returns:
        错误列表（带 steps[i] 前缀便于定位）；空列表 = 通过。
    """
    steps, errors = _unwrap(data)
    if steps is None:
        return errors

    seen_names: set[str] = set()
    for i, step in enumerate(steps):
        prefix = f"steps[{i}]"
        if not isinstance(step, dict):
            errors.append(f"{prefix}: 必须为对象")
            continue

        unknown = sorted(set(step) - _VALID_STEP_KEYS)
        if unknown:
            errors.append(
                f"{prefix}: 未知字段 {unknown}，可用字段: {sorted(_VALID_STEP_KEYS)}"
            )

        action = step.get("action")
        if not isinstance(action, str) or not action.strip():
            errors.append(f"{prefix}: 缺少必填字段 'action'（非空字符串）")
        elif action not in ACTIONS:
            errors.append(
                f"{prefix}: 未知 action '{action}'，可用动作: {', '.join(sorted(ACTIONS))}"
            )

        for str_field in ("name", "description"):
            value = step.get(str_field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                errors.append(f"{prefix}: 字段 '{str_field}' 必须为非空字符串")

        name = step.get("name")
        if isinstance(name, str) and name.strip():
            if name in seen_names:
                errors.append(f"{prefix}: 重复的步骤 name '{name}'")
            seen_names.add(name)

        params = step.get("params")
        if params is not None and not isinstance(params, dict):
            errors.append(f"{prefix}: 字段 'params' 必须为对象")

        for when_field in ("when", "run_when"):
            when = step.get(when_field)
            if when is None:
                continue
            if not isinstance(when, str) or not when.strip():
                errors.append(f"{prefix}: 字段 '{when_field}' 必须为非空字符串")
                continue
            grammar_error = _compile_when_error(when.strip())
            if grammar_error:
                errors.append(f"{prefix}: {when_field} 表达式无效 {grammar_error}")

        times = step.get("times")
        if times is not None and (
            not isinstance(times, int) or isinstance(times, bool) or times < 1
        ):
            errors.append(f"{prefix}: 字段 'times' 必须为 ≥1 的整数")

        interval = step.get("interval")
        if interval is not None and (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or interval < 0
        ):
            errors.append(f"{prefix}: 字段 'interval' 必须为 ≥0 的数字")

        capture = step.get("capture")
        if capture is not None:
            if not isinstance(capture, dict):
                errors.append(f"{prefix}: 字段 'capture' 必须为 {{变量名: 路径}} 对象")
            else:
                for var, path in capture.items():
                    if not isinstance(var, str) or not _VAR_NAME_RE.match(var):
                        errors.append(
                            f"{prefix}: capture 变量名 '{var}' 无效，"
                            f"须匹配 {_VAR_NAME_RE.pattern}"
                        )
                    if not isinstance(path, str) or not _CAPTURE_PATH_RE.match(path):
                        errors.append(
                            f"{prefix}: capture 路径 '{path}' 无效，"
                            "须为 'params.xxx' 或 'result.xxx' 形式"
                        )
    return errors


# ---- 展开 ----

def expand_steps(
    data,
    variables: dict,
    *,
    web_sub_action_map: dict | None = None,
    validate: bool = True,
) -> list[dict]:
    """把结构化步骤展开为执行器可消费的步骤列表。

    Args:
        data: steps_structured（list 或 {"format": "structured-v1", "steps": [...]} 包装）。
        variables: 初始变量（如 test_case.parameters）；展开期已知值，
            步骤间的 params.* 捕获会按顺序累加进本 dict。
        web_sub_action_map: 可选注入的 web_sub 子动作映射（默认内置表）。
        validate: 调用方已完成校验时传 False，避免重复校验同一批步骤。

    Returns:
        [{"name", "description", "plugin", "action", "params"}]，步骤带 capture 时
        附加 "capture" 键（执行期捕获，由执行器集成消费）。when 为 False 的步骤
        被跳过；times > 1 展开为多份，并在相邻两次之间按 interval 插入 builtin wait。

    Raises:
        ValueError: 数据结构非法或含未知 action（建议调用方先经
            validate_steps_structured 校验并把错误返回给用户）。
    """
    variables = dict(variables or {})
    sub_map = web_sub_action_map if web_sub_action_map is not None else WEB_SUB_ACTION_MAP

    steps, errors = _unwrap(data)
    if steps is None or errors:
        raise ValueError(f"steps_structured 无效: {'; '.join(errors)}")
    if validate:
        flow_errors = validate_steps_structured(steps)
        if flow_errors:
            raise ValueError("steps_structured 无效: " + "; ".join(flow_errors))

    out: list[dict] = []
    for i, step in enumerate(steps):
        when = step.get("when")
        if when is not None:
            # RHS 支持 ${var}：先做变量替换再按白名单语法求值
            if not evaluate_when(substitute_variables(when.strip(), variables), variables):
                continue

        action = step["action"]
        params = substitute_deep(step.get("params") or {}, variables)
        description = step.get("description") or ""
        if description:
            description = substitute_variables(description, variables)

        plugin, plugin_action = ACTION_PLUGIN_MAP[action]
        if action == "web_sub":
            sub_action = str(params.get("sub_action") or "")
            plugin_action = sub_map.get(sub_action, WEB_SUB_DEFAULT_ACTION)

        base_name = substitute_variables(
            step.get("name") or f"{action}_{i + 1}", variables
        )
        times = step.get("times") or 1
        interval = step.get("interval") or 0
        capture = step.get("capture")

        for k in range(1, times + 1):
            if k > 1 and interval > 0:
                out.append({
                    "name": f"{base_name}_interval_{k}",
                    "description": f"{base_name} 重复间隔等待 {interval}s（第{k - 1}次后）",
                    "plugin": "builtin",
                    "action": "wait",
                    "params": {"duration": interval},
                })
            desc = description or action
            if times > 1:
                desc = f"{desc}（第{k}次/共{times}次）"
            emitted: dict = {
                "name": f"{base_name}_{k}" if times > 1 else base_name,
                "description": desc,
                "plugin": plugin,
                "action": plugin_action,
                # 执行器会就地修改 params（补参），重复步骤必须各自持有独立副本
                "params": _copy_params(params),
            }
            if capture:
                emitted["capture"] = dict(capture)
            # P1.3 运行期守卫必须透传到执行器（展开期不求值）；变量在 _run_step 求值前替换。
            if step.get("run_when"):
                emitted["run_when"] = step["run_when"]
            out.append(emitted)

        # 变量捕获（展开期）：params.* 路径此刻即可求值，供后续步骤 ${var} 引用；
        # result.* 是执行期数据，展开期无法求值，原样透传（见 expanded 步骤的 capture 键）。
        if capture:
            for var, path in capture.items():
                if not isinstance(path, str) or not path.startswith("params."):
                    continue
                value = _lookup(params, path[len("params."):])
                if value is not _MISSING and value is not None:
                    variables[var] = value

    return out
