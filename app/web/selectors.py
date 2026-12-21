"""PBX 网管选择器配置加载与完整性校验。

选择器缺失必须显式失败（启动/测试期），不能退化成空字典后静默跳过操作。
成功与失败提示选择器必须分开配置：成功选择器不得使用宽泛的
``.layui-layer-msg``，否则错误提示也会被当成应用成功。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_SELECTORS_PATH = Path(__file__).with_name("selectors.yaml")

REQUIRED_TOP_LEVEL = (
    "meta",
    "common",
    "login",
    "system_status",
    "call_trace",
    "base_config",
    "user_config",
    "route_config",
    "trunk_config",
    "aa_config",
    "security_config",
    "sys_tools",
    "logging",
    "maintenance",
)

REQUIRED_COMMON = (
    "menu_container",
    "menu_item",
    "content_card",
    "iframe",
    "apply_btn",
    "one_key_apply",
    "one_key_reboot",
    "layer_msg_success",
    "layer_msg_error",
    "layer_confirm_btn",
    "layer_cancel_btn",
    "table_row",
    "table_header",
)

REQUIRED_LOGIN = (
    "username",
    "password",
    "submit",
    "error_msg",
)

# 页面分组 → 必须存在的页面（缺任一 key 即失败）
REQUIRED_PAGES: dict[str, tuple[str, ...]] = {
    "system_status": (
        "device_status", "call_status", "dt_circuit_status", "signal_link_status",
    ),
    "call_trace": ("sip_trace", "signal_trace"),
    "base_config": (
        "component_config", "network_config", "call_gateway", "media_config",
        "fax_config", "timer_config", "digit_map", "voice_file",
        "call_server_config", "sys_param", "user_line_feature",
    ),
    "user_config": (
        "number_config", "pickup_group", "ringing_group", "service_manage",
        "call_barring",
    ),
    "route_config": ("route", "route_group", "route_plan", "black_white_list"),
    "trunk_config": (
        "dt_trunk_signalling", "trunk_cic_group", "trunk_fxo", "trunk_ss7_opc",
    ),
    "aa_config": ("holiday", "aa_config", "script_config"),
    "security_config": (
        "admin_group", "admin_user", "remote_config", "access_white_list",
        "firewall_config",
    ),
    "sys_tools": ("network_diagnose", "system_timing", "else_tools"),
    "logging": ("alarm_log", "operation_log", "cdr_log"),
    "maintenance": (
        "data_recovery", "user_line_test", "ss7_maintenance", "call_statistic",
    ),
}

_BROAD_SUCCESS_SELECTORS = {".layui-layer-msg", ".layui-layer"}


class SelectorConfigError(ValueError):
    """选择器配置缺键或结构非法。"""


def _require_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_selectors(data: Any) -> dict:
    """校验选择器配置，缺键/结构错误时抛出 SelectorConfigError。"""
    errors: list[str] = []

    if not isinstance(data, dict):
        raise SelectorConfigError("selectors config must be a mapping")

    for key in REQUIRED_TOP_LEVEL:
        if key not in data:
            errors.append(f"missing top-level key: {key}")

    common = data.get("common")
    if not isinstance(common, dict):
        errors.append("common must be a mapping")
        common = {}
    for key in REQUIRED_COMMON:
        if not _require_non_empty_string(common.get(key)):
            errors.append(f"missing common selector: common.{key}")

    success_sel = common.get("layer_msg_success")
    error_sel = common.get("layer_msg_error")
    if success_sel and success_sel == error_sel:
        errors.append("common.layer_msg_success and common.layer_msg_error must differ")
    if success_sel in _BROAD_SUCCESS_SELECTORS:
        errors.append(
            "common.layer_msg_success must not be the broad .layui-layer-msg selector"
        )

    login = data.get("login")
    if not isinstance(login, dict):
        errors.append("login must be a mapping")
        login = {}
    for key in REQUIRED_LOGIN:
        if not _require_non_empty_string(login.get(key)):
            errors.append(f"missing login selector: login.{key}")

    for group, pages in REQUIRED_PAGES.items():
        section = data.get(group)
        if not isinstance(section, dict):
            errors.append(f"missing/invalid page group: {group}")
            continue
        for page in pages:
            page_cfg = section.get(page)
            if not isinstance(page_cfg, dict):
                errors.append(f"missing page selectors: {group}.{page}")
                continue
            if not _require_non_empty_string(page_cfg.get("url")):
                errors.append(f"missing page url: {group}.{page}.url")

    if errors:
        raise SelectorConfigError(
            "invalid selectors config:\n  - " + "\n  - ".join(errors)
        )
    return data


def load_selectors(
    path: str | Path | None = None,
    *,
    validate: bool = True,
) -> dict:
    """加载 selectors.yaml；默认执行完整性校验。"""
    config_path = Path(path) if path is not None else DEFAULT_SELECTORS_PATH
    if not config_path.exists():
        raise SelectorConfigError(f"selectors config not found: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if validate:
        validate_selectors(data)
    return data


# 兼容常见命名
validate_selector_config = validate_selectors
