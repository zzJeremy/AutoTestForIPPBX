"""页面对象注册表：类名 → 类对象

惰性注册：导入时不强制加载所有页面，第一次调用 get_page_class 时按需导入。
这样减少初始化开销，且单测时可只加载需要的页面。
"""
import importlib

# 页面类名 → 模块路径（类名与模块内类同名）
_PAGE_MODULES: dict[str, str] = {
    "LoginPage": "app.web.pages.login_page",

    # 用户配置
    "NumberConfigPage": "app.web.pages.user_config.number_config_page",
    "PickupGroupPage": "app.web.pages.user_config.pickup_group_page",
    "RingingGroupPage": "app.web.pages.user_config.ringing_group_page",
    "ServiceManagePage": "app.web.pages.user_config.service_manage_page",
    "CallBarringPage": "app.web.pages.user_config.call_barring_page",

    # 路由配置
    "RouteConfigPage": "app.web.pages.route_config.route_config_page",
    "RouteGroupPage": "app.web.pages.route_config.route_group_page",
    "RoutePlanPage": "app.web.pages.route_config.route_plan_page",
    "BlackWhiteListPage": "app.web.pages.route_config.black_white_list_page",

    # 中继配置
    "DtTrunkSignallingPage": "app.web.pages.trunk_config.dt_trunk_signalling_page",
    "TrunkCicGroupPage": "app.web.pages.trunk_config.trunk_cic_group_page",
    "TrunkFxoPage": "app.web.pages.trunk_config.trunk_fxo_page",
    "TrunkSs7OpcPage": "app.web.pages.trunk_config.trunk_ss7_opc_page",

    # AA 配置
    "HolidayConfigPage": "app.web.pages.aa_config.holiday_config_page",
    "AaConfigPage": "app.web.pages.aa_config.aa_config_page",
    "ScriptConfigPage": "app.web.pages.aa_config.script_config_page",

    # 安全配置
    "AdminGroupPage": "app.web.pages.security_config.admin_group_page",
    "AdminUserPage": "app.web.pages.security_config.admin_user_page",
    "RemoteConfigPage": "app.web.pages.security_config.remote_config_page",
    "AccessWhiteListPage": "app.web.pages.security_config.access_white_list_page",
    "FirewallConfigPage": "app.web.pages.security_config.firewall_config_page",

    # 系统工具
    "NetworkDiagnosePage": "app.web.pages.sys_tools.network_diagnose_page",
    "SystemTimingPage": "app.web.pages.sys_tools.system_timing_page",
    "ElseToolsPage": "app.web.pages.sys_tools.else_tools_page",

    # 日志查询
    "AlarmLogPage": "app.web.pages.logging.alarm_log_page",
    "OperationLogPage": "app.web.pages.logging.operation_log_page",
    "CdrLogPage": "app.web.pages.logging.cdr_log_page",

    # 设备维护
    "DataRecoveryPage": "app.web.pages.maintenance.data_recovery_page",
    "UserLineTestPage": "app.web.pages.maintenance.user_line_test_page",
    "Ss7MaintenancePage": "app.web.pages.maintenance.ss7_maintenance_page",
    "CallStatisticPage": "app.web.pages.maintenance.call_statistic_page",

    # 系统状态
    "DeviceStatusPage": "app.web.pages.system_status.device_status_page",
    "CallStatusPage": "app.web.pages.system_status.call_status_page",
    "DtCircuitStatusPage": "app.web.pages.system_status.dt_circuit_status_page",
    "SignalLinkStatusPage": "app.web.pages.system_status.signal_link_status_page",

    # 呼叫追踪
    "SipTracePage": "app.web.pages.call_trace.sip_trace_page",
    "SignalTracePage": "app.web.pages.call_trace.signal_trace_page",

    # 基本配置
    "ComponentConfigPage": "app.web.pages.base_config.component_config_page",
    "NetworkConfigPage": "app.web.pages.base_config.network_config_page",
    "CallGatewayPage": "app.web.pages.base_config.call_gateway_page",
    "MediaConfigPage": "app.web.pages.base_config.media_config_page",
    "FaxConfigPage": "app.web.pages.base_config.fax_config_page",
    "TimerConfigPage": "app.web.pages.base_config.timer_config_page",
    "DigitMapPage": "app.web.pages.base_config.digit_map_page",
    "VoiceFilePage": "app.web.pages.base_config.voice_file_page",
    "CallServerConfigPage": "app.web.pages.base_config.call_server_config_page",
    "SysParamPage": "app.web.pages.base_config.sys_param_page",
    "UserLineFeaturePage": "app.web.pages.base_config.user_line_feature_page",
}

# 兼容原注册表结构（类名 → (模块路径, 类名)）
_PAGE_REGISTRY: dict[str, tuple[str, str]] = {
    name: (module, name) for name, module in _PAGE_MODULES.items()
}

# 类缓存：避免每次调用都重新导入
_PAGE_CLASS_CACHE: dict[str, type] = {}


def get_page_class(name: str) -> type:
    """按类名获取页面对象类（惰性导入）"""
    if name in _PAGE_CLASS_CACHE:
        return _PAGE_CLASS_CACHE[name]

    entry = _PAGE_REGISTRY.get(name)
    if not entry:
        raise KeyError(f"Unknown page class: {name}")

    module_path, class_name = entry
    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    if not cls:
        raise AttributeError(
            f"Module {module_path} has no attribute {class_name}"
        )
    _PAGE_CLASS_CACHE[name] = cls
    return cls


def list_pages() -> list[str]:
    """列出所有已注册的页面类名"""
    return list(_PAGE_REGISTRY.keys())
