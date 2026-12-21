"""0B.4 WEB-08：MySQL 命令使用配置账号，口令不进入 argv/日志。"""

import logging
from datetime import datetime

import pytest

from app.capabilities.ssh_plugin import SshPlugin
from app.web.apply_verifier import DEVICE_TZ, ConfigApplier

pytestmark = pytest.mark.unit


class FakeSsh:
    def __init__(self, stdout=""):
        self.stdout = stdout
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "host": kwargs.get("host"),
            "command": kwargs.get("command"),
            "stdout": self.stdout,
            "stderr": "",
            "exit_code": 0,
        }


def _applier(ssh_plugin):
    return ConfigApplier(
        ssh_host="198.51.100.45",
        ssh_user="ssh_user",
        ssh_password="ssh_secret",
        db_user="ippbx_user",
        db_password="db_secret_value",
        ssh_plugin=ssh_plugin,
    )


def _assert_safe(command, env):
    assert "-uippbx_user" in command
    assert "-uroot" not in command
    assert "-pdb_secret_value" not in command
    assert "db_secret_value" not in command
    assert env == {"MYSQL_PWD": "db_secret_value"}


async def test_log_verification_mysql_command_uses_db_user_without_password():
    ssh = FakeSsh(
        "datetime\tusername\taction\n"
        "2026-01-01 10:00:00\tadmin\t应用路由配置 成功\n"
    )
    result = await _applier(ssh)._verify_log(
        "应用路由配置", datetime.now(DEVICE_TZ)
    )

    assert result["verified"] is True
    call = ssh.calls[0]
    _assert_safe(call["command"], call["env"])


async def test_db_verification_mysql_command_uses_db_user_without_password():
    ssh = FakeSsh("plan_id\n1\n")
    result = await _applier(ssh)._verify_db_record(
        "route_plan", "plan_id", {"plan_id": 1}
    )

    assert result["verified"] is True
    call = ssh.calls[0]
    _assert_safe(call["command"], call["env"])


async def test_ssh_plugin_redacts_password_in_rejection_log(caplog):
    plugin = SshPlugin()

    with caplog.at_level(logging.WARNING):
        assert plugin._validate_command(
            "mysql -uroot -pMYSQLSECRET; rm -rf /"
        ) is False

    assert "MYSQLSECRET" not in caplog.text
    assert "***" in caplog.text


async def test_ssh_plugin_redacts_password_in_error_message():
    plugin = SshPlugin()

    with pytest.raises(ValueError) as exc_info:
        await plugin._execute_command(
            host="198.51.100.45",
            command="mysql -uroot -pMYSQLSECRET; rm -rf /",
            username="u",
            password="p",
        )

    assert "MYSQLSECRET" not in str(exc_info.value)


def test_redact_command_handles_mysql_env():
    redacted = ConfigApplier._redact_command(
        "MYSQL_PWD=topsecret mysql -uuser ippbx -e 'select 1'"
    )
    assert "topsecret" not in redacted
