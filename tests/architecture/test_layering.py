"""架构分层守护测试

用 AST 扫描 app/ 下每个模块的导入语句，确保依赖方向不被破坏：

    main / api → workers → engine → scenarios / capabilities
                → protocol / web / services → repositories → models / security → config

规则说明：
- 每个顶层包只能导入 ALLOWED 中列出的其他包（同包内导入不受限）。
- 函数内的延迟导入同样计入（循环依赖正是靠它们"藏"起来的）。
- `if TYPE_CHECKING:` 块中的导入只用于类型标注，运行时不执行，不计入。
- 除 app/main.py 自身外，任何模块不得导入 app.main。
- app/ 内的模块之间不得存在运行时导入环（包括靠函数内延迟导入"绕开"的环），
  见 test_no_runtime_import_cycles。

新增顶层包时必须在 ALLOWED 中登记，否则 test_every_package_has_a_rule 失败。
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"

# 每个包都可以依赖的基础包：config（配置）与 core（领域异常等，M4）
BASE = {"config", "core"}

# 顶层包 → 允许依赖的 app 内其他顶层包（都隐含 BASE）。
# None 表示入口层，不做限制（但仍禁止导入 app.main）。
ALLOWED: dict[str, set[str] | None] = {
    "core": set(),
    "config": {"core"},
    "db": BASE,
    "events": BASE,
    "security": BASE,
    "models": BASE,
    "protocol": BASE,
    "web": BASE,
    "services": BASE | {"models", "engine", "scenario_templates", "scenario_matrix"},
    "repositories": BASE | {"models", "security"},
    "capabilities": BASE | {"protocol", "services", "web"},
    "scenarios": BASE | {"capabilities"},
    "scenario_templates": BASE | {"engine"},
    "scenario_matrix": BASE,
    "engine": BASE | {"capabilities", "events", "models", "repositories", "services"},
    "workers": BASE | {"db", "engine", "events", "models", "repositories"},
    "api": None,
    "main": None,
}

# 已知、已排期整改的越层导入：(源文件相对路径, 被导入模块) → 整改项。
# 整改完成后必须删除对应条目（test_known_exceptions_are_still_needed 会提醒）。
# M2 已清空：sipp_runner 已下沉到 app/protocol/sipp_runner.py。
KNOWN_EXCEPTIONS: dict[tuple[str, str], str] = {}


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _top_package(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "app" or len(parts) < 2:
        return None
    return parts[1]


def _resolve_relative(current_module: str, is_package: bool, level: int, module: str | None) -> str:
    base = current_module.split(".")
    if not is_package:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def _all_modules() -> set[str]:
    return {
        _module_name(p) for p in APP.rglob("*.py") if "__pycache__" not in p.parts
    }


MODULES = _all_modules()


def _collect_imports() -> list[tuple[str, int, str]]:
    """返回 [(源文件相对路径, 行号, 被导入模块)]，只含 app.* 且排除 TYPE_CHECKING 块。

    `from pkg import name` 中若 pkg.name 本身是模块，会额外记录一条 pkg.name，
    这样 `from app.web.pages import login_page` 也能被识别为依赖 login_page。
    """
    found = []
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(ROOT).as_posix()
        current = _module_name(path)
        is_package = path.name == "__init__.py"

        type_checking_lines: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.If):
                test = node.test
                name = getattr(test, "id", None) or getattr(test, "attr", None)
                if name == "TYPE_CHECKING":
                    for child in node.body:
                        type_checking_lines.update(range(child.lineno, child.end_lineno + 1))

        for node in ast.walk(tree):
            if getattr(node, "lineno", None) in type_checking_lines:
                continue
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    target = _resolve_relative(current, is_package, node.level, node.module)
                else:
                    target = node.module or ""
                if target.startswith("app"):
                    found.append((rel, node.lineno, target))
                    for alias in node.names:
                        sub = f"{target}.{alias.name}"
                        if sub in MODULES:
                            found.append((rel, node.lineno, sub))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("app"):
                        found.append((rel, node.lineno, alias.name))
    return found


IMPORTS = _collect_imports()


def _source_package(rel_path: str) -> str | None:
    parts = rel_path.split("/")
    if len(parts) < 2:
        return None
    if len(parts) == 2:
        return parts[1].removesuffix(".py")
    return parts[1]


def test_every_package_has_a_rule():
    packages = {_source_package(rel) for rel, _, _ in IMPORTS}
    packages |= {
        p.name if p.is_dir() else p.stem
        for p in APP.iterdir()
        if (p.is_dir() and any(p.rglob("*.py"))) or (p.suffix == ".py" and p.stem != "__init__")
    }
    packages.discard(None)
    packages.discard("__pycache__")

    missing = sorted(packages - ALLOWED.keys())
    assert not missing, f"新增的顶层包需要在 ALLOWED 中登记依赖规则：{missing}"


def test_layer_dependencies():
    violations = []
    for rel, lineno, target in IMPORTS:
        src_pkg = _source_package(rel)
        dst_pkg = _top_package(target)
        if src_pkg is None or dst_pkg is None or src_pkg == dst_pkg:
            continue
        allowed = ALLOWED.get(src_pkg)
        if allowed is None or dst_pkg in allowed:
            continue
        if (rel, target) in KNOWN_EXCEPTIONS:
            continue
        violations.append(f"{rel}:{lineno} [{src_pkg} → {dst_pkg}] import {target}")

    assert not violations, "发现越层导入（见 tests/architecture/test_layering.py 的 ALLOWED）：\n" + "\n".join(
        violations
    )


def test_no_module_imports_app_main():
    offenders = [
        f"{rel}:{lineno}"
        for rel, lineno, target in IMPORTS
        if rel != "app/main.py" and (target == "app.main" or target.startswith("app.main."))
    ]
    assert not offenders, f"app.main 是应用入口，其他模块不得导入它（DB session 请用 app.db.session）：{offenders}"


def test_known_exceptions_are_still_needed():
    present = {(rel, target) for rel, _, target in IMPORTS}
    stale = [f"{k[0]} → {k[1]}（{v}）" for k, v in KNOWN_EXCEPTIONS.items() if k not in present]
    assert not stale, f"以下例外已整改完毕，请从 KNOWN_EXCEPTIONS 删除：{stale}"


def _resolve_module(target: str) -> str | None:
    """把被导入的名字归到实际存在的模块（`app.a.b.C` → `app.a.b`）"""
    while target and target not in MODULES:
        if "." not in target:
            return None
        target = target.rsplit(".", 1)[0]
    return target or None


def _import_graph() -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {m: set() for m in MODULES}
    for rel, _, target in IMPORTS:
        src = _module_name(ROOT / rel)
        dst = _resolve_module(target)
        if dst and dst != src:
            graph[src].add(dst)
    return graph


def _find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan 强连通分量（迭代实现，避免递归深度问题），返回大小 > 1 的分量"""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []
    counter = 0

    for start in sorted(graph):
        if start in index:
            continue
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on_stack.add(start)
        work = [(start, iter(sorted(graph[start])))]
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(graph.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    cycles.append(sorted(component))
    return cycles


def test_no_runtime_import_cycles():
    cycles = _find_cycles(_import_graph())
    assert not cycles, (
        "发现运行时导入环（函数内延迟导入也算；仅类型标注用的请放进 `if TYPE_CHECKING:`）：\n"
        + "\n".join(" ↔ ".join(c) for c in cycles)
    )


def test_cycle_detector_finds_known_patterns():
    """自检：检测器能识别直接环与间接环，且不把单向依赖误报为环"""
    assert _find_cycles({"a": {"b"}, "b": {"a"}}) == [["a", "b"]]
    assert _find_cycles({"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}) == [["a", "b", "c"]]
    assert _find_cycles({"a": {"b"}, "b": {"c"}, "c": set()}) == []


def test_scanner_sees_imports():
    """防止扫描器失效导致其他用例"假绿"""
    assert len(IMPORTS) > 100
    assert any(target == "app.config" for _, _, target in IMPORTS)
