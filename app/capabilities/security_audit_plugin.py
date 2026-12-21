"""
安全配置插件

F601-F604 按需求文档映射到 PBXWebPlugin 的既有写操作，并要求写操作返回
提交后的真实页面回读（表格记录或表单控件值）：
- F601 用户组管理：pbx_add_admin_group
- F602 用户管理：pbx_add_admin_user
- F603 远程管理：pbx_set_remote_config
- F604 访问白名单：pbx_add_white_list

现有 PBXWeb 动作与回读仍只覆盖各需求的部分子项；返回结果会明确列出
unsupported 子项，full_audit 不会把弱密码、SIP 鉴权或端口检查当作
F601-F604。旧 SSH 检查仅保留为 legacy auxiliary check，requirement_id 固定为 None。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.config import setting_or

logger = logging.getLogger(__name__)


# 默认弱密码黑名单（legacy auxiliary check，不对应 F601）
WEAK_PASSWORDS: set[str] = {
    "1234", "12345", "123456", "1234567", "12345678",
    "password", "admin", "root", "0000", "1111", "8888",
    "abc123", "qwerty", "passw0rd",
}

# 默认管理员凭据（legacy auxiliary check，不对应 F604）
DEFAULT_ADMIN_CREDENTIALS: list[tuple[str, str]] = [
    ("admin", "admin"),
    ("admin", "ExampleAdminPass01"),
    ("root", "ExampleSshPass01"),
    ("admin", "ExampleAdminPass02"),
]

REQUIREMENT_PBX_ACTIONS: dict[str, str] = {
    "F601": "pbx_add_admin_group",
    "F602": "pbx_add_admin_user",
    "F603": "pbx_set_remote_config",
    "F604": "pbx_add_white_list",
}

REQUIREMENT_UNSUPPORTED: dict[str, list[str]] = {
    "F601": [
        "默认用户组不可编辑性验证",
        "自定义用户组编辑及菜单权限分配结果回读",
    ],
    "F602": [
        "默认 admin 用户不可删除性验证",
        "自定义用户编辑、密码重置、所属组及启用状态结果回读",
    ],
    "F603": [
        "WebSocket / Secure WebSocket 端口、登录超时时间配置及回读",
    ],
    "F604": [
        "白名单内可访问、白名单外拒绝访问的 enforcement 验证",
    ],
}


class SecurityAuditPlugin(BasePlugin):
    """安全配置插件（F601-F604）。

    F601-F604 依赖 PBXWebPlugin；legacy SSH 检查不对应这四个需求。
    """

    def __init__(self):
        self._ssh_plugin: Optional[Any] = None

    @property
    def name(self) -> str:
        return "SecurityAuditPlugin"

    @property
    def description(self) -> str:
        return "安全配置：用户组、用户、远程管理、白名单（F601-F604）；旧 SSH 检查仅为辅助项"

    @property
    def supported_domains(self) -> list[str]:
        return ["security_audit"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "check_admin_group",
            "check_admin_user",
            "check_remote_config",
            "check_white_list",
            "full_audit",
            # 兼容旧调用；这些检查不对应 F601-F604。
            "check_weak_password",
            "check_sip_auth",
            "check_port_exposure",
            "check_admin_credentials",
        ]

    async def setup(self, **kwargs):
        logger.info("SecurityAuditPlugin: Initialized")

    async def teardown(self):
        pass

    def _ensure_ssh(self):
        if self._ssh_plugin is None:
            self._ssh_plugin = self._get_peer("SshPlugin")
        if self._ssh_plugin is None:
            raise RuntimeError("SshPlugin not available, legacy security audit cannot proceed")

    async def _ssh_first_success(
        self,
        host: str,
        commands: list[str],
        *,
        username: str | None,
        password: str | None,
        port: int,
        **kwargs,
    ) -> str:
        """依次尝试候选只读命令，返回首个成功且非空 stdout（失败静默跳过）。"""
        for cmd in commands:
            try:
                result = await self._ssh_plugin.execute(
                    "execute",
                    host=host,
                    command=cmd,
                    username=username,
                    password=password,
                    port=port,
                    **kwargs,
                )
                if result.get("exit_code") == 0 and result.get("stdout"):
                    return result["stdout"]
            except Exception:
                continue
        return ""

    _HANDLERS: dict[str, str] = {
        "check_admin_group": "_check_admin_group",
        "check_admin_user": "_check_admin_user",
        "check_remote_config": "_check_remote_config",
        "check_white_list": "_check_white_list",
        "full_audit": "_full_audit",
        "check_weak_password": "_check_weak_password",
        "check_sip_auth": "_check_sip_auth",
        "check_port_exposure": "_check_port_exposure",
        "check_admin_credentials": "_check_admin_credentials",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}. Supported: {self.supported_actions}")
        return await getattr(self, method_name)(**kwargs)

    @staticmethod
    def _legacy_result(host: str, check: str, passed: bool, message: str, **extra) -> dict:
        """legacy SSH 辅助检查统一结果包装（requirement_id 固定为 None）。"""
        return {
            "host": host,
            "check": check,
            "requirement_id": None,
            "scope": "legacy_auxiliary",
            **extra,
            "passed": passed,
            "status": "passed" if passed else "failed",
            "message": message,
        }

    async def _execute_requirement(self, requirement_id: str, params: dict) -> dict:
        """执行 F601-F604 对应的 PBXWeb 动作，并校验提交后的真实页面回读。"""
        pbx_action = REQUIREMENT_PBX_ACTIONS[requirement_id]
        base = {
            "requirement_id": requirement_id,
            "pbx_action": pbx_action,
            "unsupported": list(REQUIREMENT_UNSUPPORTED[requirement_id]),
            "requirement_complete": not REQUIREMENT_UNSUPPORTED[requirement_id],
        }
        peer = self._get_peer("PBXWeb")
        if peer is None:
            return {
                **base,
                "status": "unsupported",
                "passed": False,
                "operation_passed": False,
                "message": f"{requirement_id} requires PBXWebPlugin action {pbx_action}, but PBXWeb is unavailable",
                "evidence": None,
            }
        if pbx_action not in getattr(peer, "supported_actions", []):
            return {
                **base,
                "status": "unsupported",
                "passed": False,
                "operation_passed": False,
                "message": f"PBXWebPlugin does not support required action {pbx_action}",
                "evidence": None,
            }
        try:
            evidence = await peer.execute(pbx_action, **params)
        except Exception as exc:
            logger.error("Security requirement %s (%s) failed: %s", requirement_id, pbx_action, exc)
            return {
                **base,
                "status": "error",
                "passed": False,
                "operation_passed": False,
                "message": f"{requirement_id} failed in {pbx_action}: {exc}",
                "evidence": None,
            }

        operation_passed = self._requirement_evidence_is_valid(requirement_id, params, evidence)
        requirement_complete = base["requirement_complete"]
        passed = operation_passed and requirement_complete
        return {
            **base,
            "status": (
                "passed" if passed
                else "partial" if operation_passed
                else "failed"
            ),
            # 已支持子操作成功不等于仍有 unsupported 子项的完整需求通过。
            "passed": passed,
            "operation_passed": operation_passed,
            "message": (
                f"{requirement_id} passed"
                if passed
                else f"{requirement_id} supported operation passed via {pbx_action}; "
                f"unsupported subrequirements remain: {', '.join(base['unsupported'])}"
                if operation_passed
                else f"{requirement_id} failed: {pbx_action} returned missing or mismatched readback evidence"
            ),
            "evidence": evidence,
        }

    @staticmethod
    def _requirement_evidence_is_valid(requirement_id: str, params: dict, evidence: Any) -> bool:
        if not isinstance(evidence, dict):
            return False
        if evidence.get("passed") is False or evidence.get("success") is False:
            return False
        if str(evidence.get("status", "")).lower() in {"failed", "failure", "error", "unsupported"}:
            return False

        if requirement_id == "F601":
            readback = evidence.get("readback")
            return (
                evidence.get("added") is True
                and evidence.get("submitted_menus") == params["menus"]
                and isinstance(readback, dict)
                and readback.get("name") == params["name"]
                and readback.get("found") is True
                and isinstance(readback.get("row"), dict)
                and bool(readback["row"])
            )
        if requirement_id == "F602":
            readback = evidence.get("readback")
            return (
                evidence.get("added") is True
                and evidence.get("submitted_group") == params["group"]
                and evidence.get("submitted_enable") is params["enable"]
                and isinstance(readback, dict)
                and readback.get("username") == params["username"]
                and readback.get("found") is True
                and isinstance(readback.get("row"), dict)
                and bool(readback["row"])
            )
        if requirement_id == "F603":
            readback = evidence.get("readback")
            if evidence.get("applied") is not True or not isinstance(readback, dict):
                return False
            for key, expected in params.items():
                if key == "device_id":
                    continue
                if key not in readback:
                    return False
                actual = readback[key]
                if isinstance(expected, bool):
                    if actual is not expected:
                        return False
                elif type(actual) is not int or actual != expected:
                    return False
            return True
        if requirement_id == "F604":
            readback = evidence.get("readback")
            state_readback = evidence.get("state_readback")
            if (
                evidence.get("added") is not True
                or evidence.get("ip") != params["ip"]
                or not isinstance(readback, dict)
                or readback.get("ip") != params["ip"]
                or readback.get("found") is not True
                or not isinstance(readback.get("row"), dict)
                or not bool(readback["row"])
                or not isinstance(state_readback, dict)
            ):
                return False
            enabled = state_readback.get("enabled")
            if params["enable"]:
                return enabled is True
            # enable=False 只表示不主动启用；已启用状态需如实回读，不伪报关闭。
            return isinstance(enabled, bool)
        return False

    async def _check_admin_group(
        self,
        device_id: str,
        name: str,
        menus: list[str] | None = None,
        **kwargs,
    ) -> dict:
        """F601 支持子项：创建自定义用户组、提交菜单权限并回读已保存记录。"""
        return await self._execute_requirement(
            "F601",
            {"device_id": device_id, "name": name, "menus": list(menus or [])},
        )

    async def _check_admin_user(
        self,
        device_id: str,
        username: str,
        password: str,
        group: str = "default",
        enable: bool = False,
        **kwargs,
    ) -> dict:
        """F602 支持子项：创建自定义用户并回读已保存记录；默认禁用。"""
        return await self._execute_requirement(
            "F602",
            {
                "device_id": device_id,
                "username": username,
                "password": password,
                "group": group,
                "enable": enable,
            },
        )

    async def _check_remote_config(
        self,
        device_id: str,
        http_port: int = 80,
        https_port: int = 443,
        ssh_enable: bool = True,
        ssh_port: int = 22,
        **kwargs,
    ) -> dict:
        """F603 支持子项：HTTP/HTTPS/SSH 访问设置及真实控件回读。"""
        return await self._execute_requirement(
            "F603",
            {
                "device_id": device_id,
                "http_port": http_port,
                "https_port": https_port,
                "ssh_enable": ssh_enable,
                "ssh_port": ssh_port,
            },
        )

    async def _check_white_list(
        self,
        device_id: str,
        ip: str,
        enable: bool = True,
        **kwargs,
    ) -> dict:
        """F604 支持子项：添加白名单 IP，并按请求启用，回读记录与开关。"""
        return await self._execute_requirement(
            "F604",
            {"device_id": device_id, "ip": ip, "enable": enable},
        )

    async def _check_weak_password(
        self,
        host: str,
        username: str | None = None,
        password: str | None = None,
        port: int = 22,
        extensions: Optional[list[str]] = None,
        **kwargs,
    ) -> dict:
        """Legacy auxiliary: 弱密码检测，不对应 F601。

        通过 SSH 查询 IPPBX 分机配置，检测是否有分机使用默认/弱密码。
        若提供 extensions 列表，仅检测指定分机；否则检测全部。

        Args:
            host: IPPBX 主机地址
            extensions: 待检测分机号列表（可选）
        """
        username = setting_or(username, "device_admin_user")
        password = setting_or(password, "device_admin_password")
        self._ensure_ssh()
        # 查询分机配置（命令因 IPPBX 型号而异，尝试常见命令）
        candidates = [
            "show sip extensions",
            "display sip user",
            "cat /etc/ippbx/sip_users.conf",
        ]
        result_stdout = await self._ssh_first_success(
            host, candidates, username=username, password=password, port=port, **kwargs
        )

        # 解析分机-密码对（简化：按行解析 extension=password 或 extension password）
        found_weak: list[dict] = []
        all_entries: list[dict] = []
        for line in result_stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # 尝试匹配 extension password 模式
            m = re.match(r'(\d{2,8})\s*[=:,\s]\s*(\S+)', line)
            if not m:
                continue
            ext, pwd = m.group(1), m.group(2)
            entry = {"extension": ext, "password_length": len(pwd)}
            all_entries.append(entry)
            if extensions and ext not in extensions:
                continue
            if pwd in WEAK_PASSWORDS or len(pwd) < 4:
                entry["weak"] = True
                entry["reason"] = "default/weak password" if pwd in WEAK_PASSWORDS else "password too short"
                found_weak.append(entry)

        passed = not found_weak
        return self._legacy_result(
            host, "weak_password", passed,
            (
                f"No weak passwords found ({len(all_entries)} extensions checked)"
                if passed
                else f"{len(found_weak)} weak password(s) detected"
            ),
            total_extensions=len(all_entries),
            weak_extensions=found_weak,
        )

    async def _check_sip_auth(
        self,
        host: str,
        registrar: str = "",
        username: str | None = None,
        password: str | None = None,
        port: int = 22,
        **kwargs,
    ) -> dict:
        """Legacy auxiliary: SIP 注册鉴权检查，不对应 F602。

        通过 SSH 检查 SIP 配置是否强制鉴权（不允许无鉴权注册）。
        """
        username = setting_or(username, "device_admin_user")
        password = setting_or(password, "device_admin_password")
        self._ensure_ssh()
        candidates = [
            "show sip settings",
            "display sip config",
            "cat /etc/ippbx/sip.conf",
        ]
        result_stdout = await self._ssh_first_success(
            host, candidates, username=username, password=password, port=port, **kwargs
        )

        # 检查是否允许无鉴权注册（关键字 allowguest / auth=no）
        allows_guest = False
        auth_disabled = False
        for line in result_stdout.splitlines():
            line_lower = line.lower()
            if "allowguest" in line_lower and "yes" in line_lower:
                allows_guest = True
            if "auth" in line_lower and ("no" in line_lower or "off" in line_lower or "disabled" in line_lower):
                auth_disabled = True

        passed = not allows_guest and not auth_disabled
        return self._legacy_result(
            host, "sip_auth", passed,
            (
                "SIP registration enforces authentication"
                if passed
                else "SIP registration allows unauthenticated access"
            ),
            allows_guest=allows_guest,
            auth_disabled=auth_disabled,
        )

    async def _check_port_exposure(
        self,
        host: str,
        username: str | None = None,
        password: str | None = None,
        port: int = 22,
        external_network: str = "0.0.0.0/0",
        **kwargs,
    ) -> dict:
        """Legacy auxiliary: 防火墙/端口暴露检查，不对应 F603。

        通过 SSH 检查防火墙规则，识别 SIP(5060)、RTP(10000-20000)、
        管理(22/80/443)端口是否对外网开放。
        """
        username = setting_or(username, "device_admin_user")
        password = setting_or(password, "device_admin_password")
        self._ensure_ssh()
        candidates = [
            "iptables -L -n",
            "firewall-cmd --list-all",
            "ufw status",
        ]
        result_stdout = await self._ssh_first_success(
            host, candidates, username=username, password=password, port=port, **kwargs
        )

        # 检查关键端口是否对外网开放（简化：查找 0.0.0.0/0 或 anywhere 上的 ACCEPT 规则）
        exposed_ports: list[dict] = []
        critical_ports = {
            "22": "SSH",
            "80": "HTTP",
            "443": "HTTPS",
            "5060": "SIP",
            "5061": "SIP-TLS",
        }
        for port_num, label in critical_ports.items():
            # 查找包含端口号且允许 0.0.0.0/0 的规则
            pattern = re.compile(
                rf'ACCEPT.*{port_num}.*0\.0\.0\.0/0|ACCEPT.*0\.0\.0\.0/0.*{port_num}',
                re.IGNORECASE,
            )
            if pattern.search(result_stdout):
                exposed_ports.append({"port": port_num, "label": label, "exposed_to": external_network})

        # RTP 范围（10000-20000）简化检查
        if re.search(r'10000:20000.*0\.0\.0\.0/0|0\.0\.0\.0/0.*10000:20000', result_stdout, re.IGNORECASE):
            exposed_ports.append({"port": "10000-20000", "label": "RTP", "exposed_to": external_network})

        passed = not exposed_ports
        return self._legacy_result(
            host, "port_exposure", passed,
            (
                "No critical ports exposed to external network"
                if passed
                else f"{len(exposed_ports)} port(s) exposed to {external_network}"
            ),
            exposed_ports=exposed_ports,
        )

    async def _check_admin_credentials(
        self,
        host: str,
        username: str | None = None,
        password: str | None = None,
        port: int = 22,
        **kwargs,
    ) -> dict:
        """Legacy auxiliary: 管理员账户安全检查，不对应 F604。

        检查 IPPBX 管理员账户是否仍使用默认凭据。
        """
        username = setting_or(username, "device_admin_user")
        password = setting_or(password, "device_admin_password")
        self._ensure_ssh()
        # 查询管理员账户配置
        candidates = [
            "show admin users",
            "display admin account",
            "cat /etc/ippbx/admin.conf",
        ]
        result_stdout = await self._ssh_first_success(
            host, candidates, username=username, password=password, port=port, **kwargs
        )

        # 检测默认凭据是否仍存在
        default_found: list[dict] = []
        result_lower = result_stdout.lower()
        for default_user, default_pwd in DEFAULT_ADMIN_CREDENTIALS:
            if default_user.lower() in result_lower and default_pwd.lower() in result_lower:
                default_found.append({"username": default_user, "password": default_pwd})

        # 同时检查当前 SSH 登录凭据是否为默认值
        current_is_default = (username, password) in DEFAULT_ADMIN_CREDENTIALS
        if current_is_default:
            default_found.append({
                "username": username,
                "password": password,
                "note": "current SSH login uses default credentials",
            })

        passed = not default_found and not current_is_default
        return self._legacy_result(
            host, "admin_credentials", passed,
            (
                "No default admin credentials detected"
                if passed
                else f"{len(default_found)} default credential(s) still in use"
            ),
            default_credentials_found=default_found,
            current_login_is_default=current_is_default,
        )

    async def _full_audit(self, **kwargs) -> dict:
        """执行 F601-F604 的已支持操作并汇总；不执行 legacy SSH 检查。"""
        actions = {
            "F601": "check_admin_group",
            "F602": "check_admin_user",
            "F603": "check_remote_config",
            "F604": "check_white_list",
        }
        results: list[dict] = []
        for requirement_id, action in actions.items():
            try:
                result = await self.execute(action, **kwargs)
            except Exception as exc:
                logger.error("Security requirement %s (%s) failed: %s", requirement_id, action, exc)
                result = {
                    "requirement_id": requirement_id,
                    "pbx_action": REQUIREMENT_PBX_ACTIONS[requirement_id],
                    "unsupported": list(REQUIREMENT_UNSUPPORTED[requirement_id]),
                    "requirement_complete": False,
                    "passed": False,
                    "operation_passed": False,
                    "status": "error",
                    "message": f"{requirement_id} parameter or execution error: {exc}",
                    "evidence": None,
                }
            results.append(result)

        supported_operations_passed = all(result.get("operation_passed", False) for result in results)
        unsupported = [
            f"{requirement_id}: {item}"
            for requirement_id in actions
            for item in REQUIREMENT_UNSUPPORTED[requirement_id]
        ]
        requirements_complete = not unsupported
        return {
            "device_id": kwargs.get("device_id"),
            "check": "full_audit",
            "items": results,
            "passed": supported_operations_passed and requirements_complete,
            "status": (
                "passed"
                if supported_operations_passed and requirements_complete
                else "partial"
                if supported_operations_passed
                else "failed"
            ),
            "requirements_complete": requirements_complete,
            "unsupported": unsupported,
            "message": (
                "All supported F601-F604 operations passed; unsupported subrequirements remain"
                if supported_operations_passed
                else "One or more supported F601-F604 operations failed or are unsupported"
            ),
        }
