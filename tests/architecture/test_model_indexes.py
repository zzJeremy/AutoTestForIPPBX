"""模型索引声明守护测试（评审 F-06）。

`alembic check` 需要真实数据库；CI 容器无库时该门禁会跳过。
这里用纯元数据静态校验 DB 中已存在的索引在模型侧有对应声明，
防止后续改动再次让 `alembic revision --autogenerate` 生成 drop_index。

索引以数据库现状为准（只读核对 pg_indexes 得到），见
docs/reports/2026-12-04-project-review.md F-06。
"""

import pytest

import app.models  # noqa: F401  注册全部模型
from app.models.base import Base

pytestmark = pytest.mark.unit

# 表名 -> {索引名: (列顺序, 是否唯一)}
EXPECTED_INDEXES: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
    "resource_leases": {
        "ix_resource_leases_execution_id": (("execution_id",), False),
        "ix_resource_leases_expires_at": (("expires_at",), False),
    },
    "result_evidence": {
        "ix_result_evidence_case": (("test_case_id",), False),
        "ix_result_evidence_execution": (("execution_id",), False),
    },
    "evidence_assets": {
        "ix_evidence_assets_execution_id": (("execution_id",), False),
        "ix_evidence_assets_result_id": (("result_id",), False),
        "ix_evidence_assets_test_case_id": (("test_case_id",), False),
        "ix_evidence_assets_kind": (("kind",), False),
        "ix_evidence_assets_sha256": (("sha256",), False),
    },
    "signaling_traces": {
        "ix_signaling_traces_execution_id": (("execution_id",), False),
        "ix_signaling_traces_result_id": (("result_id",), False),
    },
    "test_cases": {
        "ix_test_cases_scenario": (("scenario_id", "scenario_version"), False),
    },
    "test_executions": {
        "ix_test_executions_plan_id": (("plan_id",), False),
    },
    "test_plan_cases": {
        "ix_test_plan_cases_plan_seq": (("plan_id", "seq"), False),
    },
    "test_plans": {
        "ix_test_plans_plan_id": (("plan_id",), True),
    },
    "test_results": {
        "ix_test_results_execution_id": (("execution_id",), False),
        "ix_test_results_test_case_id": (("test_case_id",), False),
    },
}


def test_all_expected_indexes_declared() -> None:
    """DB 中每个 ix_* 索引都能在模型 metadata 找到同名声明。"""
    tables = {t.name: t for t in Base.metadata.sorted_tables}
    missing: list[str] = []
    mismatched: list[str] = []

    for table_name, expected in EXPECTED_INDEXES.items():
        table = tables.get(table_name)
        assert table is not None, f"模型缺少表 {table_name}"
        declared = {idx.name: idx for idx in table.indexes}
        for name, (columns, unique) in expected.items():
            idx = declared.get(name)
            if idx is None:
                missing.append(f"{table_name}.{name}")
                continue
            actual_cols = tuple(c.name for c in idx.columns)
            if actual_cols != columns or bool(idx.unique) != unique:
                mismatched.append(
                    f"{table_name}.{name}: 期望 {columns} unique={unique}，"
                    f"实际 {actual_cols} unique={bool(idx.unique)}"
                )

    assert not missing, f"缺少索引声明：{missing}"
    assert not mismatched, f"索引定义不一致：{mismatched}"
