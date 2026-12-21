"""F601-F604 安全配置映射回归测试。

正常路径使用 fake PBXWeb peer 的返回数据，不 mock 插件自身，也不以旧 SSH
弱密码/SIP/端口检查替代用户组、用户、远程管理和白名单需求。
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.capabilities import security_audit_plugin as security_module
from app.capabilities.base_plugin import BasePlugin
from app.capabilities.security_audit_plugin import SecurityAuditPlugin
from app.engine.plugin_registry import PluginRegistry

pytestmark = pytest.mark.unit


class FakeUGWebPeer(BasePlugin):
    def __init__(self, responses: dict | None = None, actions: list[str] | None = None):
        self.responses = responses or {}
        self.calls: list[tuple[str, dict]] = []
        self._actions = actions if actions is not None else [
            "pbx_add_admin_group",
            "pbx_add_admin_user",
            "pbx_set_remote_config",
            "pbx_add_white_list",
        ]

    @property
    def name(self) -> str:
        return "PBXWeb"

    @property
    def supported_domains(self) -> list[str]:
        return []

    @property
    def supported_actions(self) -> list[str]:
        return list(self._actions)

    async def execute(self, action: str, **kwargs):
        self.calls.append((action, kwargs))
        response = self.responses[action]
        if isinstance(response, Exception):
            raise response
        return deepcopy(response)


class FakeSshPeer(BasePlugin):
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    @property
    def name(self) -> str:
        return "SshPlugin"

    @property
    def supported_domains(self) -> list[str]:
        return []

    async def execute(self, action: str, **kwargs):
        self.calls.append((action, kwargs))
        return {"exit_code": 0, "stdout": "1001 1234\n"}


def make_plugin(*peers: BasePlugin) -> SecurityAuditPlugin:
    registry = PluginRegistry()
    for peer in peers:
        registry.register(peer)
    plugin = SecurityAuditPlugin()
    plugin.bind_registry(registry)
    return plugin


def test_requirement_mapping_uses_pbx_web_actions():
    assert security_module.REQUIREMENT_PBX_ACTIONS == {
        "F601": "pbx_add_admin_group",
        "F602": "pbx_add_admin_user",
        "F603": "pbx_set_remote_config",
        "F604": "pbx_add_white_list",
    }


def _group_evidence(name="ops", menus=None):
    menus = ["system_status"] if menus is None else menus
    return {
        "name": name,
        "submitted_menus": menus,
        "added": True,
        "readback": {"name": name, "found": True, "row": {"用户组": name}},
    }


def _user_evidence(username="auditor", group="ops", enable=False):
    return {
        "username": username,
        "submitted_group": group,
        "submitted_enable": enable,
        "added": True,
        "readback": {
            "username": username,
            "found": True,
            "row": {"用户名": username},
        },
    }


def _remote_evidence(**overrides):
    readback = {
        "http_port": 8080,
        "https_port": 8443,
        "ssh_enable": False,
        "ssh_port": 2222,
    }
    readback.update(overrides)
    return {"applied": True, "readback": readback}


def _white_list_evidence(ip="192.0.2.10", enabled=True):
    return {
        "ip": ip,
        "added": True,
        "enabled": enabled,
        "readback": {"ip": ip, "found": True, "row": {"IP地址": ip}},
        "state_readback": {"enabled": enabled},
    }


@pytest.mark.parametrize(
    "action,requirement_id,pbx_action,kwargs,response",
    [
        (
            "check_admin_group",
            "F601",
            "pbx_add_admin_group",
            {"device_id": "dev1", "name": "ops", "menus": ["system_status"]},
            _group_evidence(),
        ),
        (
            "check_admin_user",
            "F602",
            "pbx_add_admin_user",
            {
                "device_id": "dev1",
                "username": "auditor",
                "password": "Strong@123",
                "group": "ops",
                "enable": False,
            },
            _user_evidence(),
        ),
        (
            "check_remote_config",
            "F603",
            "pbx_set_remote_config",
            {
                "device_id": "dev1",
                "http_port": 8080,
                "https_port": 8443,
                "ssh_enable": False,
                "ssh_port": 2222,
            },
            _remote_evidence(),
        ),
        (
            "check_white_list",
            "F604",
            "pbx_add_white_list",
            {"device_id": "dev1", "ip": "192.0.2.10", "enable": True},
            _white_list_evidence(),
        ),
    ],
)
async def test_f601_f604_delegate_to_matching_pbx_web_action(
    action, requirement_id, pbx_action, kwargs, response
):
    peer = FakeUGWebPeer({pbx_action: response})
    result = await make_plugin(peer).execute(action, **kwargs)

    assert result["status"] == "partial"
    assert result["passed"] is False
    assert result["operation_passed"] is True
    assert result["requirement_id"] == requirement_id
    assert result["pbx_action"] == pbx_action
    assert result["evidence"] == response
    assert result["unsupported"]
    assert result["requirement_complete"] is False
    assert peer.calls == [(pbx_action, kwargs)]


async def test_admin_user_defaults_to_disabled_per_f602():
    peer = FakeUGWebPeer(
        {
            "pbx_add_admin_user": _user_evidence(group="default"),
        }
    )

    result = await make_plugin(peer).execute(
        "check_admin_user",
        device_id="dev1",
        username="auditor",
        password="Strong@123",
    )

    assert result["status"] == "partial"
    assert result["operation_passed"] is True
    assert result["passed"] is False
    assert peer.calls[0][1]["enable"] is False


@pytest.mark.parametrize(
    "action,pbx_action,kwargs,response",
    [
        (
            "check_admin_group",
            "pbx_add_admin_group",
            {"device_id": "dev1", "name": "ops"},
            {"name": "ops", "submitted_menus": [], "added": False},
        ),
        (
            "check_admin_group",
            "pbx_add_admin_group",
            {"device_id": "dev1", "name": "ops", "menus": []},
            {
                "name": "ops",
                "submitted_menus": [],
                "added": True,
                "readback": {"name": "other", "found": True, "row": {"用户组": "other"}},
            },
        ),
        (
            "check_admin_user",
            "pbx_add_admin_user",
            {"device_id": "dev1", "username": "auditor", "password": "Strong@123"},
            {"username": "someone-else", "added": True},
        ),
        (
            "check_remote_config",
            "pbx_set_remote_config",
            {"device_id": "dev1"},
            {"applied": True, "readback": {"http_port": 80, "https_port": 443, "ssh_enable": True}},
        ),
        (
            "check_remote_config",
            "pbx_set_remote_config",
            {"device_id": "dev1", "http_port": 8080},
            _remote_evidence(http_port=8081),
        ),
        (
            "check_white_list",
            "pbx_add_white_list",
            {"device_id": "dev1", "ip": "192.0.2.10", "enable": True},
            {"ip": "192.0.2.10", "added": True, "readback": {"ip": "192.0.2.10", "found": True, "row": {"IP地址": "192.0.2.10"}}},
        ),
        (
            "check_white_list",
            "pbx_add_white_list",
            {"device_id": "dev1", "ip": "192.0.2.10", "enable": True},
            {
                "ip": "192.0.2.10",
                "added": True,
                "readback": {"ip": "192.0.2.10", "found": True, "row": {}},
                "state_readback": {"enabled": True},
            },
        ),
        (
            "check_white_list",
            "pbx_add_white_list",
            {"device_id": "dev1", "ip": "192.0.2.10", "enable": True},
            _white_list_evidence(enabled=False),
        ),
    ],
)
async def test_missing_or_mismatched_pbx_evidence_does_not_pass(action, pbx_action, kwargs, response):
    peer = FakeUGWebPeer({pbx_action: response})
    result = await make_plugin(peer).execute(action, **kwargs)

    assert result["status"] == "failed"
    assert result["passed"] is False
    assert result["operation_passed"] is False
    assert result["evidence"] == response


async def test_missing_pbx_web_peer_is_explicitly_unsupported():
    result = await make_plugin().execute(
        "check_admin_group", device_id="dev1", name="ops", menus=[]
    )

    assert result["status"] == "unsupported"
    assert result["passed"] is False
    assert result["operation_passed"] is False
    assert result["pbx_action"] == "pbx_add_admin_group"
    assert "PBXWeb" in result["message"]


async def test_pbx_web_without_required_action_is_explicitly_unsupported():
    peer = FakeUGWebPeer(actions=[])
    result = await make_plugin(peer).execute(
        "check_admin_group", device_id="dev1", name="ops", menus=[]
    )

    assert result["status"] == "unsupported"
    assert result["passed"] is False
    assert result["operation_passed"] is False
    assert peer.calls == []


async def test_pbx_web_error_never_falls_back_to_unrelated_ssh_checks():
    peer = FakeUGWebPeer({"pbx_add_admin_group": RuntimeError("browser unavailable")})
    ssh = FakeSshPeer()

    result = await make_plugin(peer, ssh).execute(
        "check_admin_group", device_id="dev1", name="ops", menus=[]
    )

    assert result["status"] == "error"
    assert result["passed"] is False
    assert result["operation_passed"] is False
    assert "browser unavailable" in result["message"]
    assert ssh.calls == []


async def test_full_audit_runs_f601_f604_not_legacy_checks():
    peer = FakeUGWebPeer(
        {
            "pbx_add_admin_group": _group_evidence(menus=[]),
            "pbx_add_admin_user": _user_evidence(),
            "pbx_set_remote_config": {
                "applied": True,
                "readback": {
                    "http_port": 80,
                    "https_port": 443,
                    "ssh_enable": True,
                    "ssh_port": 22,
                },
            },
            "pbx_add_white_list": _white_list_evidence(),
        }
    )
    ssh = FakeSshPeer()

    result = await make_plugin(peer, ssh).execute(
        "full_audit",
        device_id="dev1",
        name="ops",
        menus=[],
        username="auditor",
        password="Strong@123",
        group="ops",
        ip="192.0.2.10",
    )

    assert [item["requirement_id"] for item in result["items"]] == ["F601", "F602", "F603", "F604"]
    assert [action for action, _ in peer.calls] == [
        "pbx_add_admin_group",
        "pbx_add_admin_user",
        "pbx_set_remote_config",
        "pbx_add_white_list",
    ]
    assert all(item["operation_passed"] for item in result["items"])
    assert all(item["passed"] is False for item in result["items"])
    assert result["status"] == "partial"
    assert result["passed"] is False
    assert result["requirements_complete"] is False
    assert result["unsupported"]
    assert ssh.calls == []


async def test_white_list_add_without_enable_reports_actual_switch_state():
    peer = FakeUGWebPeer(
        {"pbx_add_white_list": _white_list_evidence(enabled=True)}
    )

    result = await make_plugin(peer).execute(
        "check_white_list", device_id="dev1", ip="192.0.2.10", enable=False
    )

    assert result["status"] == "partial"
    assert result["operation_passed"] is True
    assert result["evidence"]["enabled"] is True
    assert peer.calls[0][1]["enable"] is False


def test_unsupported_boundaries_only_cover_missing_device_semantics():
    assert security_module.REQUIREMENT_UNSUPPORTED == {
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


async def test_legacy_weak_password_check_is_not_labeled_f601():
    plugin = make_plugin(FakeSshPeer())
    result = await plugin.execute(
        "check_weak_password",
        host="192.0.2.20",
        username="root",
        password="secret",
    )

    assert result["requirement_id"] is None
    assert result["scope"] == "legacy_auxiliary"
