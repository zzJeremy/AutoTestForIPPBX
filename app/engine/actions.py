"""动作词表单一事实源（F-02/F-03 收敛）。

本模块是执行侧（``step_resolver``）、编排/编译侧（``step_flow`` → ``flow_graph``）
与前端生成器共用的动作注册表。刻意保持 **stdlib-only**：不导入任何 app.* 模块，
避免 ``engine`` 内部的循环依赖，也让纯变换模块（``step_flow``）可以安全引用。

收录的是 ``step_resolver.ACTION_PLUGIN_MAP`` 与 ``step_flow.ACTION_PLUGIN_MAP``
两份历史副本的并集，plugin / plugin_action 取值与执行侧保持一致。新增动作时
只改这里，两处派生即可自动同步。

``flow_visible`` 表示该动作能否出现在 flow-v1 图里；``capacity`` / ``sipp``
属压测模板动作（走 case-spec capacity 模板），禁止入图。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ActionSpec:
    """一个可执行动作的注册项。

    Attributes:
        name: 步骤 ``action`` 名（structured-v1 / flow-v1 词汇）。
        plugin: 执行插件名（SipTerminal / builtin / SIPp ...）。
        plugin_action: 插件内部动作名。
        aliases: 同义动作名（仅作说明/兼容检索，``ACTION_SPECS`` 仍以全名为键）。
        flow_visible: 是否允许出现在 flow-v1 图中。
    """

    name: str
    plugin: str
    plugin_action: str
    aliases: tuple[str, ...] = ()
    flow_visible: bool = True


# 顺序即 ACTION_PLUGIN_MAP 的插入顺序：step_resolver 反转派生
# ``_PLUGIN_ACTION_TO_PARSER`` 时取首个命中，顺序变化会改变回退动作名。
# 因此保持历史上"规范名在前"的顺序（hangup→disconnect、forward→register_forward、
# feature_code→send_feature_code、sipp→capacity）。
_ORDERED_SPECS: tuple[ActionSpec, ...] = (
    ActionSpec("register", "SipTerminal", "register"),
    ActionSpec("unregister", "SipTerminal", "unregister"),
    ActionSpec("off_hook", "builtin", "off_hook"),  # 摘机 → 内置动作（等待后续拨号）
    ActionSpec("call", "SipTerminal", "call"),
    ActionSpec("answer", "SipTerminal", "answer"),
    ActionSpec("hangup", "SipTerminal", "hangup", aliases=("disconnect",)),
    ActionSpec("disconnect", "SipTerminal", "hangup"),
    ActionSpec("dtmf", "SipTerminal", "dtmf"),
    ActionSpec("forward", "SipTerminal", "register_forward", aliases=("register_forward",)),
    ActionSpec("register_forward", "SipTerminal", "register_forward"),
    ActionSpec("cancel_forward", "SipTerminal", "cancel_forward"),
    # F210/F211/F217/F218 DTMF 功能码
    ActionSpec("feature_code", "SipTerminal", "send_feature_code", aliases=("send_feature_code",)),
    ActionSpec("send_feature_code", "SipTerminal", "send_feature_code"),
    ActionSpec("hold", "SipTerminal", "hold"),
    ActionSpec("unhold", "SipTerminal", "unhold"),
    ActionSpec("transfer", "SipTerminal", "transfer"),
    ActionSpec("wait", "builtin", "wait"),  # 内置等待
    ActionSpec("ssh", "SshPlugin", "execute"),
    ActionSpec("web", "WebPage", "navigate"),
    ActionSpec("web_sub", "PBXWeb", "pbx_call_page_method"),  # 子动作经 WEB_SUB_ACTION_MAP 映射
    ActionSpec("verify", "builtin", "verify"),
    ActionSpec("alarm", "builtin", "alarm"),
    ActionSpec("restore", "builtin", "restore"),
    # 异常分支动作
    ActionSpec("expect_timeout", "builtin", "expect_timeout"),
    ActionSpec("expect_4xx", "builtin", "expect_4xx"),
    ActionSpec("expect_busy", "builtin", "expect_busy"),
    ActionSpec("expect_status", "builtin", "expect_status"),
    ActionSpec("cancel", "SipTerminal", "cancel"),
    ActionSpec("sipp", "SIPp", "run_scenario", flow_visible=False),
    ActionSpec("capacity", "SIPp", "run_scenario", flow_visible=False),
    ActionSpec("capacity_load", "SIPp", "run_capacity_load", flow_visible=False),
    # 模拟线路环回场景（executor 内置动作）
    ActionSpec("analog_case", "builtin", "analog_case"),
)

#: 动作名 → 注册项（含全部 31 个动作，含 capacity/sipp）。
ACTION_SPECS: dict[str, ActionSpec] = {spec.name: spec for spec in _ORDERED_SPECS}

#: flow-v1 图中允许的动作（capacity/sipp 禁止入图）。
FLOW_ACTION_NAMES: frozenset[str] = frozenset(
    spec.name for spec in _ORDERED_SPECS if spec.flow_visible
)

#: 执行侧公共映射：action → (plugin, plugin_action)。保持既有公开名与取值。
ACTION_PLUGIN_MAP: dict[str, tuple[str, str]] = {
    spec.name: (spec.plugin, spec.plugin_action) for spec in _ORDERED_SPECS
}

#: 同义动作名 → 注册项（用于 resolve_action 兜底；规范名优先）。
_ALIAS_INDEX: dict[str, ActionSpec] = {}
for _spec in _ORDERED_SPECS:
    for _alias in _spec.aliases:
        _ALIAS_INDEX.setdefault(_alias, _spec)


def resolve_action(name: str) -> ActionSpec | None:
    """按动作名（或同义名）查找注册项；未知动作返回 ``None``。"""
    spec = ACTION_SPECS.get(name)
    if spec is not None:
        return spec
    return _ALIAS_INDEX.get(name)


def is_flow_action(name: str) -> bool:
    """动作是否允许出现在 flow-v1 图中（capacity/sipp 为 False）。"""
    return name in FLOW_ACTION_NAMES


# web_sub 子动作中文名 → PBXWeb action 名（原 step_parser / step_flow 双副本，
# 现收敛到本模块，两处共享同一对象；未命中回退 WEB_SUB_DEFAULT_ACTION）。
WEB_SUB_ACTION_MAP: dict[str, str] = {
    "登录": "pbx_login",
    "注销": "pbx_logout",
    "导航": "pbx_navigate",
    "应用": "pbx_apply",
    "应用并验证": "pbx_apply_and_verify",
    "一键应用": "pbx_one_key_apply",
    "一键应用并验证": "pbx_one_key_apply_and_verify",
    "一键重启": "pbx_one_key_reboot",
    "截图": "pbx_screenshot",
    "添加号码": "pbx_add_number",
    "删除号码": "pbx_delete_number",
    "查询号码": "pbx_query_number",
    "添加路由": "pbx_add_route",
    "删除路由": "pbx_delete_route",
    "配置路由": "pbx_setup_route",
    "配置SS7中继": "pbx_setup_ss7_trunk",
    "配置AA": "pbx_setup_aa",
    "查询告警": "pbx_query_alarm",
    "查询操作日志": "pbx_query_operation_log",
    "查询话单": "pbx_query_cdr",
    "设备状态": "pbx_get_device_status",
    "备份": "pbx_backup",
    "恢复": "pbx_restore",
    "PING": "pbx_ping",
    "标准组网": "pbx_standard_setup",
    "清理配置": "pbx_cleanup",
    "批量开户": "pbx_batch_provision",
}

WEB_SUB_DEFAULT_ACTION = "pbx_call_page_method"

__all__ = [
    "ACTION_PLUGIN_MAP",
    "ACTION_SPECS",
    "ActionSpec",
    "FLOW_ACTION_NAMES",
    "WEB_SUB_ACTION_MAP",
    "WEB_SUB_DEFAULT_ACTION",
    "is_flow_action",
    "resolve_action",
]
