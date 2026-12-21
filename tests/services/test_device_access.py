"""设备能力检查（ippbx 库直连 / SSH 主控 / 生效判据）单元测试。

只测平台代码逻辑；真实设备的连接与查询由 lease 门控的 live 环节覆盖，
单元测试一律 mock 连接层，不触真机。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import device_access

pytestmark = pytest.mark.unit


def _device(**overrides):
    values = dict(
        id=1,
        name="6U 被测",
        ip_address="192.0.2.10",
        ssh_user="root",
        ssh_port=22,
        db_user="voxera",
        db_port=3306,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class TestDbParams:
    def test_params_from_device_and_credentials(self):
        params = device_access.db_params_from_device(
            _device(), {"db_password": "secret"}
        )
        assert params == {
            "host": "192.0.2.10", "port": 3306, "user": "voxera",
            "password": "secret", "db": "ippbx",
        }

    def test_missing_db_user_raises(self):
        with pytest.raises(ValueError, match="db_user"):
            device_access.db_params_from_device(_device(db_user=None), {})

    def test_missing_ip_raises(self):
        with pytest.raises(ValueError, match="IP"):
            device_access.db_params_from_device(_device(ip_address=""), {})


class TestSshParams:
    def test_params_from_device_and_credentials(self):
        params = device_access.ssh_params_from_device(_device(), {"ssh_password": "pw"})
        assert params == {
            "host": "192.0.2.10", "port": 22, "username": "root", "password": "pw",
        }

    def test_missing_ssh_user_raises(self):
        with pytest.raises(ValueError, match="ssh_user"):
            device_access.ssh_params_from_device(_device(ssh_user=None), {})


async def test_check_device_db_returns_counts_without_credentials_echo():
    device = _device()
    creds = {"db_password": "secret"}

    fake_conn = MagicMock()
    fake_cursor = MagicMock()

    async def fake_execute(sql, *a):
        pass

    async def fake_fetchone():
        return {"n": 7}

    fake_cursor.execute = AsyncMock(side_effect=fake_execute)
    fake_cursor.fetchone = AsyncMock(side_effect=lambda: {"n": 7})
    fake_cursor.__aenter__ = AsyncMock(return_value=fake_cursor)
    fake_cursor.__aexit__ = AsyncMock(return_value=False)
    fake_conn.cursor = MagicMock(return_value=fake_cursor)
    fake_conn.close = MagicMock()

    with patch("aiomysql.connect", AsyncMock(return_value=fake_conn)):
        result = await device_access.check_device_db(device, creds)

    assert result["ok"] is True
    assert result["num_list_count"] == 7
    assert result["route_list_count"] == 7
    assert result["num_business_count"] == 7
    assert "latency_ms" in result
    # 凭据绝不回显
    assert all("password" not in k for k in result)


async def test_check_device_db_connection_error_is_reported_not_raised():
    with patch("aiomysql.connect", AsyncMock(side_effect=OSError("refused"))):
        result = await device_access.check_device_db(_device(), {"db_password": "x"})

    assert result["ok"] is False
    assert "refused" in result["error"]


async def test_check_device_ssh_reports_output():
    fake_conn = MagicMock()
    fake_proc = SimpleNamespace(exit_status=0, stdout="ok\n", stderr="")
    fake_conn.run = AsyncMock(return_value=fake_proc)
    fake_conn.__aenter__ = AsyncMock(return_value=fake_conn)
    fake_conn.__aexit__ = AsyncMock(return_value=False)

    # asyncssh.connect 是同步函数返回可 async-with 的连接对象
    with patch("asyncssh.connect", MagicMock(return_value=fake_conn)) as connect_mock:
        result = await device_access.check_device_ssh(_device(), {"ssh_password": "pw"})

    assert result["ok"] is True
    assert result["output"] == "ok"
    assert result["exit_code"] == 0
    # API 进程用户可能读不到 ~/.ssh/crt：密码认证必须禁用默认私钥/配置/X509 路径发现
    assert connect_mock.call_args.kwargs["client_keys"] == []
    assert connect_mock.call_args.kwargs["agent_path"] is None
    assert connect_mock.call_args.kwargs["config"] is None
    assert connect_mock.call_args.kwargs["x509_trusted_certs"] == []
    assert connect_mock.call_args.kwargs["x509_trusted_cert_paths"] == []


async def test_check_device_ssh_failure_is_reported_not_raised():
    with patch("asyncssh.connect", MagicMock(side_effect=OSError("unreachable"))):
        result = await device_access.check_device_ssh(_device(), {"ssh_password": "pw"})

    assert result["ok"] is False
    assert "unreachable" in result["error"]


def test_parse_dial_rule_prefix():
    assert device_access.parse_dial_rule_prefix("9xxxxxx") == "9"
    assert device_access.parse_dial_rule_prefix("83@") == "83"
    # 纯字面规则（无通配符）不是"字冠+号码"组合，不做字冠
    assert device_access.parse_dial_rule_prefix("*7788#") == ""
    assert device_access.parse_dial_rule_prefix("x9") == ""
    assert device_access.parse_dial_rule_prefix("") == ""


def test_select_route_prefix_by_protocol_and_target_office():
    rows = [
        {"to": "6局", "signaling": "SIP", "prefix": "48", "direction_code": 2},
        {"to": "6局", "signaling": "NO.1", "prefix": "47", "direction_code": 0},
        {"to": "其他局", "signaling": "NO.1", "prefix": "99", "direction_code": 2},
    ]

    assert device_access.select_route_prefix(
        rows, protocol="中国1号", target_office=" 6局 "
    ) == "47"
    assert device_access.select_route_prefix(
        rows, protocol="SIP", target_office="6局"
    ) == "48"
    assert device_access.select_route_prefix(
        rows, protocol="SIP", target_office="不存在"
    ) is None
    # 无筛选条件时保持首个可用前缀的历史行为。
    assert device_access.select_route_prefix(rows) == "48"


def test_select_route_prefix_excludes_inbound_and_parses_dial_rule():
    rows = [
        {"to": "6局", "signaling": "SIP", "prefix": "90", "direction_code": 1},
        {"to": "6局", "signaling": "SIP", "prefix": "91", "direction": "来话禁出局"},
        {"to": "6局", "signaling": "SIP", "dial_rule": "92@", "direction": "双向"},
    ]

    assert device_access.select_route_prefix(
        rows, protocol="SIP", target_office="6局"
    ) == "92"


async def test_db_list_prefixes_accepts_injected_parser():
    fake_conn = MagicMock()
    fake_cursor = MagicMock()
    fake_cursor.execute = AsyncMock()
    fake_cursor.fetchall = AsyncMock(return_value=[
        {"route_id": 1, "route_name": "测试路由", "dial_rule": "47@"}
    ])
    fake_cursor.__aenter__ = AsyncMock(return_value=fake_cursor)
    fake_cursor.__aexit__ = AsyncMock(return_value=False)
    fake_conn.cursor = MagicMock(return_value=fake_cursor)
    fake_conn.close = MagicMock()

    with patch("aiomysql.connect", AsyncMock(return_value=fake_conn)):
        rows = await device_access.db_list_prefixes(
            {"host": "192.0.2.10", "port": 3306, "user": "u", "password": "x", "db": "ippbx"},
            prefix_parser=lambda rule: f"parsed:{rule}",
        )

    assert rows[0]["prefix"] == "parsed:47@"


class TestVerifyBusiness:
    @staticmethod
    def _db_mock(row):
        db = MagicMock()
        db.query_num_business = AsyncMock(return_value=row)
        db.close = AsyncMock()
        return db

    async def test_verify_business_matched(self):
        db = self._db_mock(
            {"number": "633000", "business_id": 15, "enable": 1, "value": "633001"}
        )
        with patch("app.services.device_db.DeviceDb", return_value=db):
            result = await device_access.verify_device_business(
                _device(), {"db_password": "x"},
                number="633000", forward_type="unconditional",
                expected_enable=True, expected_value="633001",
            )

        assert result["ok"] is True
        assert result["actual_enable"] is True
        db.query_num_business.assert_awaited_once_with("633000", 15)

    async def test_verify_business_mismatch(self):
        db = self._db_mock({"number": "633000", "business_id": 15, "enable": 0, "value": ""})
        with patch("app.services.device_db.DeviceDb", return_value=db):
            result = await device_access.verify_device_business(
                _device(), {"db_password": "x"},
                number="633000", business_id=15,
            )

        assert result["ok"] is False
        assert result["actual_enable"] is False

    async def test_verify_business_requires_business_id_or_type(self):
        with pytest.raises(ValueError, match="business_id"):
            await device_access.verify_device_business(
                _device(), {"db_password": "x"}, number="633000"
            )

    async def test_verify_business_unknown_forward_type(self):
        with pytest.raises(ValueError, match="forward_type"):
            await device_access.verify_device_business(
                _device(), {"db_password": "x"}, number="633000", forward_type="nope"
            )
