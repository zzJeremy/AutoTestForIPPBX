"""设备 sshd 不转发 env 请求时，MYSQL_PWD 的内联重试与脱敏。"""

import pytest

from app.web.apply_verifier import ConfigApplier

pytestmark = pytest.mark.unit


class FakeSshNoEnv:
    """首轮忽略 env（模拟 Buildroot sshd），次轮接受内联 MYSQL_PWD。"""

    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        if "env" in kwargs:
            return {
                "host": kwargs["host"],
                "command": kwargs["command"],
                "stdout": "",
                "stderr": "ERROR 1045 (28000): Access denied for user 'root'@'localhost' (using password: NO)",
                "exit_code": 1,
            }
        return {
            "host": kwargs["host"],
            "command": kwargs["command"],
            "stdout": "id\ttype\tvalue\n1\t1\t10\n",
            "stderr": "",
            "exit_code": 0,
        }


def _applier(ssh):
    return ConfigApplier(
        ssh_host="198.51.100.45",
        ssh_user="u",
        ssh_password="p",
        db_user="d",
        db_password="secret",
        ssh_plugin=ssh,
    )


async def test_inline_mysql_pwd_fallback_verifies_record(caplog):
    ssh = FakeSshNoEnv()
    result = await _applier(ssh)._verify_db_record(
        "call_timer", ("id", "type"), {"id": 1, "type": 1, "value": 10}
    )
    assert result["verified"] is True
    assert len(ssh.calls) == 2
    assert "MYSQL_PWD=secret" in ssh.calls[1]["command"]
    assert "env" not in ssh.calls[1]
    assert "secret" not in caplog.text  # 日志必须脱敏
