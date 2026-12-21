"""验证方式解析单元测试（M6）

修复：导入校验允许 , ; 、 / 分隔多个验证方式，但执行侧只按逗号拆分，
「SIP信令;CDR话单」能导入，执行时却被当成一个未知方式判失败。
"""

import pytest

from app.services.verify_methods import drop_methods, split_verify_methods
from app.services.verify_service import VerifyService

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value, expected",
    [
        ("SIP信令,CDR话单", ["SIP信令", "CDR话单"]),
        ("SIP信令;CDR话单", ["SIP信令", "CDR话单"]),
        ("SIP信令、CDR话单/RTP媒体", ["SIP信令", "CDR话单", "RTP媒体"]),
        ("SIP信令，CDR话单；话机状态", ["SIP信令", "CDR话单", "话机状态"]),  # 全角
        (" SIP信令 , ,CDR话单 ", ["SIP信令", "CDR话单"]),
        ("SIP信令", ["SIP信令"]),
        ("", []),
        (None, []),
        (["SIP信令", " ", " CDR话单 "], ["SIP信令", "CDR话单"]),
    ],
)
def test_split_verify_methods(value, expected):
    assert split_verify_methods(value) == expected


def test_drop_methods():
    assert drop_methods("SIP信令;CDR话单", lambda m: m == "SIP信令") == ("CDR话单", True)
    assert drop_methods("CDR话单", lambda m: m == "SIP信令") == ("CDR话单", False)
    assert drop_methods("SIP信令", lambda m: m == "SIP信令") == ("", True)


def test_verify_service_parses_all_separators():
    service = VerifyService()
    assert service._parse_methods("SIP信令;CDR话单、话机状态") == ["SIP信令", "CDR话单", "话机状态"]
    assert service._parse_methods(["SIP信令"]) == ["SIP信令"]


async def test_verify_service_runs_each_semicolon_method(monkeypatch):
    """回归：分号分隔的两个方式应分别执行，而不是一个"未知的验证方法\""""
    from app.services import verify_service as module
    from app.services.verifiers.base import VerifyResult

    calls = []

    class FakeVerifier:
        def __init__(self, name):
            self.name = name

        async def verify(self, context, policy="strict"):
            calls.append(self.name)
            return VerifyResult(passed=True, verifier=self.name, message="ok")

    monkeypatch.setattr(
        module, "VERIFIER_MAP", {"SIP信令": FakeVerifier("SIP"), "CDR话单": FakeVerifier("CDR")}
    )

    results = await module.VerifyService().verify("SIP信令;CDR话单", {})

    assert calls == ["SIP", "CDR"]
    assert all(r.passed for r in results)


def test_testcase_io_uses_same_splitter():
    from app.services import testcase_io

    assert testcase_io.split_verify_methods is split_verify_methods


def test_canonical_verify_methods_set():
    """白名单唯一事实源：verify_methods.VERIFY_METHODS == 后端验证器覆盖的 10 项。"""
    from app.services import testcase_io
    from app.services.verify_methods import VERIFY_METHODS
    from app.services.verify_service import VERIFIER_MAP

    expected = {
        "SIP信令",
        "CDR话单",
        "SSH命令",
        "Web网管",
        "RTP媒体",
        "话机状态",
        "告警日志",
        "设备配置",
        "PBX日志",
        "模拟线路",
    }
    assert isinstance(VERIFY_METHODS, frozenset)
    assert VERIFY_METHODS == frozenset(expected)
    # testcase_io 保留的模块级别名必须指向同一集合
    assert testcase_io.VERIFY_METHODS == VERIFY_METHODS
    # 每个规范验证方式都必须有验证器实现
    assert VERIFY_METHODS <= set(VERIFIER_MAP)
