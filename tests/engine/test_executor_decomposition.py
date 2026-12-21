"""R-03 执行器拆分守护：门面行数、反向依赖与兼容符号。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.engine import executor, executor_state, verification_adapter

pytestmark = pytest.mark.unit

ENGINE_DIR = Path(executor.__file__).resolve().parent
SPLIT_MODULES = (
    "executor_state.py",
    "runtime_evidence.py",
    "step_runner.py",
    "builtin_actions.py",
    "default_chain.py",
    "verification_adapter.py",
)
FACADE_METHODS = (
    "execute_test_case",
    "execute_batch",
    "_execute_single",
    "_resolve_steps",
    "_verify",
    "_finish_with_verification",
    "_run_step",
    "_run_plugin_step",
    "_run_builtin_step",
    "_execute_builtin",
    "_execute_default",
    "_run_default_chain",
    "_default_status_check",
    "_collect_rtp_stats",
    "_collect_phone_status",
    "_start_capture",
    "_stop_capture",
    "_start_pbx_log",
    "_finalize_pbx_log",
    "_persist_evidence",
)
COMPAT_SYMBOLS = (
    "_RESULT_STEP_NAME_MAX_LENGTH",
    "_UA_REQUIRED_ACTIONS",
    "_ACTIVE_UA_ACTIONS",
    "_PHONE_STATUS_ACTIONS",
    "_RTP_SAMPLE_ACTIONS",
    "_SIP_VERIFY_METHODS",
    "_PLUGIN_FAILED_STATUSES",
    "_PLUGIN_UNREGISTERED_STATUSES",
    "_plugin_result_failed",
    "_plugin_result_error",
    "_StepRunState",
    "_contains_unresolved_var",
)


def _runtime_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    ignored: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            test = node.test
            name = getattr(test, "id", None) or getattr(test, "attr", None)
            if name == "TYPE_CHECKING":
                for child in node.body:
                    ignored.update(range(child.lineno, child.end_lineno + 1))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) in ignored:
            continue
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def test_executor_facade_stays_under_line_budget():
    lines = Path(executor.__file__).read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 1000, f"app/engine/executor.py 应保持 ≤1000 行，当前 {len(lines)} 行"


def test_split_modules_do_not_import_executor_at_runtime():
    offenders = {}
    for filename in SPLIT_MODULES:
        imports = _runtime_imports(ENGINE_DIR / filename)
        bad = sorted(name for name in imports if name == "app.engine.executor")
        if bad:
            offenders[filename] = bad
    assert not offenders, f"拆分模块不得运行时反向导入 executor：{offenders}"


def test_executor_keeps_legacy_methods_and_symbols():
    missing = [name for name in FACADE_METHODS if not callable(getattr(executor.TestExecutor, name, None))]
    assert not missing, f"TestExecutor 缺少兼容方法：{missing}"
    for name in COMPAT_SYMBOLS:
        assert hasattr(executor, name), f"executor 缺少兼容符号：{name}"
    assert executor._StepRunState is executor_state._StepRunState
    assert executor._plugin_result_failed is executor_state._plugin_result_failed
    assert executor.TestExecutor._merge_verify_results is verification_adapter.VerificationAdapterMixin._merge_verify_results


MAX_FUNCTION_SPAN_LINES = 120
LENGTH_GUARDED_MODULES = (
    "executor.py",
    "executor_state.py",
    "runtime_evidence.py",
    "step_runner.py",
    "builtin_actions.py",
    "default_chain.py",
    "verification_adapter.py",
)


def _function_spans(path: Path) -> list[tuple[str, int, int]]:
    """返回 (qualname, lineno, span) 列表；span=def 首行到末行（含）的总行数。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    spans: list[tuple[str, int, int]] = []

    def walk(node, prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                spans.append((name, child.lineno, child.end_lineno - child.lineno + 1))
                walk(child, f"{name}.")
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")

    walk(tree)
    return spans


def test_engine_function_lengths_stay_within_120_lines():
    offenders = []
    for filename in LENGTH_GUARDED_MODULES:
        for qualname, lineno, span in _function_spans(ENGINE_DIR / filename):
            if span > MAX_FUNCTION_SPAN_LINES:
                offenders.append(f"{filename}:{lineno} {qualname} = {span} lines")
    assert not offenders, (
        f"单函数不得超过 {MAX_FUNCTION_SPAN_LINES} 行（def 首行到末行）：{offenders}"
    )
