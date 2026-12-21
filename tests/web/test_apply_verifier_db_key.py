"""配置生效验证：复合主键表（call_timer）必须按真实主键定位记录。"""

import pytest

from app.web.apply_verifier import ConfigApplier

pytestmark = pytest.mark.unit


class FakeSsh:
    def __init__(self, stdout):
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


def _applier(ssh):
    return ConfigApplier(
        ssh_host="198.51.100.45",
        ssh_user="u",
        ssh_password="p",
        db_user="d",
        db_password="secret",
        ssh_plugin=ssh,
    )


async def test_call_timer_composite_key_reads_correct_row():
    ssh = FakeSsh("id\ttype\tvalue\n1\t1\t10\n")
    result = await _applier(ssh)._verify_db_record(
        "call_timer", ("id", "type"), {"id": 1, "type": 1, "value": 10}
    )
    assert result["verified"] is True
    sql = ssh.calls[0]["command"]
    assert "WHERE id=1 AND type=1" in sql
    assert "timer_id" not in sql


async def test_call_timer_composite_key_detects_value_mismatch():
    # 旧实现只按 id=1 取首行（type=0,value=30），会误判通过或错报字段
    ssh = FakeSsh("id\ttype\tvalue\n1\t1\t30\n")
    result = await _applier(ssh)._verify_db_record(
        "call_timer", ("id", "type"), {"id": 1, "type": 1, "value": 10}
    )
    assert result["verified"] is False
    assert result["mismatch_field"] == "value"
    assert result["mismatch"] == {"expect": 10, "actual": "30"}


async def test_single_key_remains_backward_compatible():
    ssh = FakeSsh("plan_id\n1\n")
    result = await _applier(ssh)._verify_db_record(
        "route_plan", "plan_id", {"plan_id": 1}
    )
    assert result["verified"] is True
    assert "WHERE plan_id=1" in ssh.calls[0]["command"]
