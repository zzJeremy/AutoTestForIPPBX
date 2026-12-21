"""
报告统计（M14）

统一 report_api 中三处重复的「按模块统计」聚合逻辑，并修正：
- 旧代码读取 tc.domain.value，但 TestCase.domain 是字符串列，有值时直接 AttributeError；
  无值时全部落入 "unknown"。现按新字段 module 分组，旧 domain 经 DOMAIN_TO_MODULE 兼容。
- 结果状态 "error" 与统计键 "errors" 不一致，错误数恒为 0；skipped 未统计。
- 通过率分母包含被跳过的用例（例如未激活用例），跳过越多通过率越低。
  现按「实际执行数 = 总数 - 跳过数」计算。
"""

from typing import Any, Iterable, Optional

from app.models.test_case import DOMAIN_TO_MODULE, Module

UNCATEGORIZED = "未分类"

# 结果状态 → 统计字段
_STATUS_FIELD = {
    "passed": "passed",
    "failed": "failed",
    "timeout": "failed",  # 超时视为失败（executor 对超时本身也记 FAILED）
    "error": "errors",
    "skipped": "skipped",
}

# 图表与分页按模块枚举的定义顺序排列，其余（旧数据、未分类）排在后面
_MODULE_ORDER = {m.value: i for i, m in enumerate(Module)}


def _value(v: Any) -> Any:
    """枚举取 value，其他原样返回"""
    return getattr(v, "value", v)


def pass_rate(passed: Optional[int], total: Optional[int], skipped: Optional[int] = 0) -> float:
    """通过率（百分比，保留 2 位小数），分母为实际执行数（总数 - 跳过数）"""
    executed = (total or 0) - (skipped or 0)
    if executed <= 0:
        return 0.0
    return round((passed or 0) / executed * 100.0, 2)


def module_of(test_case: Any) -> str:
    """用例所属模块：优先 module，其次旧 domain（映射到模块名），都没有则「未分类」"""
    if test_case is None:
        return UNCATEGORIZED
    module = _value(getattr(test_case, "module", None))
    if module:
        return str(module)
    legacy = _value(getattr(test_case, "domain", None))
    if legacy:
        return DOMAIN_TO_MODULE.get(str(legacy), str(legacy))
    return UNCATEGORIZED


def _sort_key(name: str) -> tuple[int, int, str]:
    if name in _MODULE_ORDER:
        return (0, _MODULE_ORDER[name], name)
    if name == UNCATEGORIZED:
        return (2, 0, name)
    return (1, 0, name)


def aggregate_domain_stats(results: Iterable[Any]) -> list[dict]:
    """按模块聚合测试结果。

    Args:
        results: TestResult 列表（需已预加载 test_case 关系）

    Returns:
        [{domain, total, passed, failed, errors, skipped, pass_rate}]，按模块顺序排列。
        字段名沿用 domain 以兼容前端与 DomainStats schema。
    """
    buckets: dict[str, dict] = {}
    for r in results:
        key = module_of(getattr(r, "test_case", None))
        bucket = buckets.setdefault(
            key,
            {"domain": key, "total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0},
        )
        bucket["total"] += 1
        field = _STATUS_FIELD.get(_value(getattr(r, "status", None)))
        if field:
            bucket[field] += 1

    stats = []
    for key in sorted(buckets, key=_sort_key):
        b = buckets[key]
        b["pass_rate"] = pass_rate(b["passed"], b["total"], b["skipped"])
        stats.append(b)
    return stats
