"""报告统计单元测试（M14）

覆盖 app.services.report_stats：
- pass_rate：分母为实际执行数（总数 - 跳过数）
- module_of：module 优先，旧 domain 字符串兼容（旧代码对字符串调用 .value 会崩溃）
- aggregate_domain_stats：各状态归类（error→errors、timeout→failed、skipped）、排序
"""

from types import SimpleNamespace

import pytest

from app.models.test_case import Module
from app.models.test_result import ResultStatus
from app.services.report_stats import (
    UNCATEGORIZED,
    aggregate_domain_stats,
    module_of,
    pass_rate,
)

pytestmark = pytest.mark.unit


def _case(module=None, domain=None):
    return SimpleNamespace(module=module, domain=domain)


def _result(status, module=Module.BASIC_CALL, domain=None, with_case=True):
    return SimpleNamespace(
        status=status,
        test_case=_case(module, domain) if with_case else None,
    )


# ---------------------------------------------------------------------------
# pass_rate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "passed, total, skipped, expected",
    [
        (8, 10, 0, 80.0),
        (8, 10, 2, 100.0),      # 2 个跳过不计入分母
        (1, 3, 0, 33.33),       # 保留 2 位小数
        (0, 5, 5, 0.0),         # 全部跳过
        (0, 0, 0, 0.0),         # 空执行
        (3, 2, 5, 0.0),         # 异常数据（跳过数大于总数）不报错
        (None, None, None, 0.0),
    ],
)
def test_pass_rate(passed, total, skipped, expected):
    assert pass_rate(passed, total, skipped) == expected


def test_pass_rate_default_skipped_is_zero():
    assert pass_rate(1, 4) == 25.0


# ---------------------------------------------------------------------------
# module_of
# ---------------------------------------------------------------------------

def test_module_of_prefers_module_enum():
    assert module_of(_case(Module.TRUNK, "basic_call")) == "中继对接"


def test_module_of_accepts_plain_string_module():
    assert module_of(_case("补充业务")) == "补充业务"


def test_module_of_maps_legacy_domain_string():
    """回归：TestCase.domain 是字符串列，旧代码 tc.domain.value 会抛 AttributeError"""
    assert module_of(_case(None, "supplementary")) == "补充业务"


def test_module_of_keeps_unknown_legacy_domain():
    assert module_of(_case(None, "custom_area")) == "custom_area"


@pytest.mark.parametrize("case", [None, _case(None, None), _case("", "")])
def test_module_of_uncategorized(case):
    assert module_of(case) == UNCATEGORIZED


# ---------------------------------------------------------------------------
# aggregate_domain_stats
# ---------------------------------------------------------------------------

def test_aggregate_counts_each_status_bucket():
    results = [
        _result(ResultStatus.PASSED),
        _result(ResultStatus.PASSED),
        _result(ResultStatus.FAILED),
        _result(ResultStatus.TIMEOUT),
        _result(ResultStatus.ERROR),
        _result(ResultStatus.SKIPPED),
    ]

    [stats] = aggregate_domain_stats(results)

    assert stats == {
        "domain": "基本呼叫",
        "total": 6,
        "passed": 2,
        "failed": 2,      # FAILED + TIMEOUT
        "errors": 1,      # 回归：旧代码 "error" 对不上 "errors"，恒为 0
        "skipped": 1,
        "pass_rate": 40.0,  # 2 / (6 - 1)
    }


def test_aggregate_accepts_plain_string_status():
    [stats] = aggregate_domain_stats([_result("passed"), _result("error")])

    assert stats["passed"] == 1
    assert stats["errors"] == 1


def test_aggregate_unknown_status_counts_only_in_total():
    [stats] = aggregate_domain_stats([_result("weird"), _result(None)])

    assert stats["total"] == 2
    assert stats["passed"] == stats["failed"] == stats["errors"] == stats["skipped"] == 0


def test_aggregate_groups_by_module_and_sorts_by_module_order():
    results = [
        _result(ResultStatus.PASSED, module=None, with_case=False),       # 未分类
        _result(ResultStatus.PASSED, module=None, domain="legacy_x"),     # 旧数据
        _result(ResultStatus.PASSED, module=Module.ALARM),
        _result(ResultStatus.PASSED, module=Module.BASIC_CALL),
        _result(ResultStatus.PASSED, module=None, domain="trunk"),        # → 中继对接
    ]

    names = [s["domain"] for s in aggregate_domain_stats(results)]

    # 先按 Module 枚举顺序，再是其他旧值，最后「未分类」
    assert names == ["基本呼叫", "中继对接", "告警验证", "legacy_x", UNCATEGORIZED]


def test_aggregate_all_skipped_module_has_zero_pass_rate():
    [stats] = aggregate_domain_stats([_result(ResultStatus.SKIPPED)] * 3)

    assert stats["skipped"] == 3
    assert stats["pass_rate"] == 0.0


def test_aggregate_empty():
    assert aggregate_domain_stats([]) == []
