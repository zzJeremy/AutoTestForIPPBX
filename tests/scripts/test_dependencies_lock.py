# -*- coding: utf-8 -*-
"""R-10 依赖可复现性离线守卫（Python lock + 前端单一包管理器）。

只读取仓库内清单文件并调用离线检查脚本，不安装/升级依赖、不访问网络。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

try:
    from packaging.markers import Marker
except ImportError:  # pragma: no cover - fallback when packaging is unavailable
    Marker = None

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS = ROOT / "requirements.txt"
REQUIREMENTS_DEV = ROOT / "requirements-dev.txt"
REQUIREMENTS_LOCK = ROOT / "requirements.lock"
HASHES_MANIFEST = ROOT / "requirements.hashes.json"
HASHED_LOCK = ROOT / "requirements.hashed.lock"
PLATFORM_MANIFEST = ROOT / "requirements.platform.json"
MARKERS_MANIFEST = ROOT / "requirements.markers.json"
CHECK_SCRIPT = ROOT / "scripts" / "ci" / "check-deps-lock.sh"
GENERATOR_SCRIPT = ROOT / "scripts" / "ci" / "generate-requirements-hashes.py"
BACKEND_CHECKS = ROOT / "scripts" / "ci" / "backend-checks.sh"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
WEB_DIR = ROOT / "web"
WEB_PACKAGE = WEB_DIR / "package.json"
WEB_PACKAGE_LOCK = WEB_DIR / "package-lock.json"
FORBIDDEN_WEB_LOCKS = ("npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")
MULTI_ENV_LOCK_FILES = (
    "requirements.cp312-linux-aarch64.hashed.lock",
    "requirements.cp312-macosx_11_0_arm64.hashed.lock",
    "requirements.cp312-win_amd64.hashed.lock",
)
EXPECTED_ENVIRONMENTS = [
    "cp312-linux-aarch64",
    "cp312-linux-x86_64",
    "cp312-macosx_11_0_arm64",
    "cp312-win_amd64",
]
WIN_PINS = {"colorama": "0.4.6", "tzdata": "2026.6"}
FIXTURE_FILES = (
    "requirements.txt",
    "requirements-dev.txt",
    "requirements.lock",
    "requirements.hashed.lock",
    "requirements.hashes.json",
    "requirements.platform.json",
    "requirements.markers.json",
    *MULTI_ENV_LOCK_FILES,
    "web/package.json",
    "web/package-lock.json",
)
LOCK_LINE_RE = re.compile(r"^([a-z0-9][a-z0-9-]*)==([^\s;#]+)$")
ALLOWED_MARKER_VARS = {
    "os_name",
    "sys_platform",
    "platform_machine",
    "platform_system",
    "python_version",
    "python_full_version",
    "implementation_name",
}
MARKER_OPERATOR_WORDS = {"and", "or", "not", "in"}
FALLBACK_MARKER_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*\s*(?:===|==|!=|<=|>=|<|>|~=)\s*"
    r"(?:'[^']*'|\"[^\"]*\")|\(|\)|\band\b|\bor\b)"
    r"(?:\s*(?:\band\b|\bor\b)\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*"
    r"(?:===|==|!=|<=|>=|<|>|~=)\s*(?:'[^']*'|\"[^\"]*\")|\(|\)))*$"
)


def _parse_marker_expression(expression: str) -> None:
    """Parse a PEP 508 marker with packaging when available, else regex fallback."""
    if Marker is not None:
        Marker(expression)
        return
    without_literals = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "''", expression)
    variables = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", without_literals)) - MARKER_OPERATOR_WORDS
    assert variables, expression
    assert variables <= ALLOWED_MARKER_VARS, (variables, expression)
    assert FALLBACK_MARKER_RE.fullmatch(expression), expression


def _parse_lock(path: Path = REQUIREMENTS_LOCK) -> list[tuple[str, str]]:
    pins: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LOCK_LINE_RE.fullmatch(line)
        assert match, f"non-pinned or non-canonical lock line: {line!r}"
        pins.append((match.group(1), match.group(2)))
    return pins


def _parse_requirements(path: Path) -> list[Requirement]:
    result: list[Requirement] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            result.append(Requirement(line))
    return result


def _run_check(
    root: Path,
    extra_env: dict[str, str] | None = None,
    args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["CHECK_DEPS_ROOT"] = str(root)
    env["CHECK_DEPS_PYTHON"] = sys.executable
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(CHECK_SCRIPT), *(args or [])],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _copy_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in FIXTURE_FILES:
        src = ROOT / rel
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return root


def _lock_lines(root: Path) -> list[str]:
    return (root / "requirements.lock").read_text(encoding="utf-8").splitlines()


def _write_lock_lines(root: Path, lines: list[str]) -> None:
    (root / "requirements.lock").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _pin_indices(lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if line.strip() and not line.startswith("#")]


def _replace_pin(lines: list[str], name: str, replacement: str | None) -> list[str]:
    prefix = f"{name}=="
    result: list[str] = []
    replaced = False
    for line in lines:
        if line.startswith(prefix):
            replaced = True
            if replacement is not None:
                result.append(replacement)
            continue
        result.append(line)
    assert replaced, f"pin not found: {name}"
    return result


def test_requirements_lock_is_pinned_sorted_and_unique():
    pins = _parse_lock()
    assert len(pins) >= 30
    names = [name for name, _ in pins]
    assert len(names) == len(set(names))
    assert names == sorted(names)
    for name, version in pins:
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name), name
        assert Version(version) is not None


def test_lock_has_no_local_editable_url_or_marker_entries():
    for raw in REQUIREMENTS_LOCK.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        assert " @ " not in line
        assert ";" not in line
        assert not line.startswith(("-", "git+", "file:", "http:", "https:", ".", "/"))


def test_lock_covers_direct_dependencies_and_constraints():
    locked = dict(_parse_lock())
    runtime = _parse_requirements(REQUIREMENTS)
    dev = _parse_requirements(REQUIREMENTS_DEV)
    assert runtime, "requirements.txt must not be empty"
    assert dev, "requirements-dev.txt must not be empty"
    for req in [*runtime, *dev]:
        name = canonicalize_name(req.name)
        assert name in locked, f"direct dependency missing from requirements.lock: {name}"
        assert req.specifier.contains(Version(locked[name]), prereleases=True), (
            f"{name}=={locked[name]} violates {req.specifier}"
        )


def test_check_script_passes_on_repository_environment():
    result = _run_check(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "requirements.lock:" in result.stdout
    assert "requirements.hashes.json: hashed " in result.stdout
    assert "requirements.hashed.lock: 116 hashed pins; supported=cp312-linux-x86_64" in (
        result.stdout
    )
    assert (
        "requirements.cp312-linux-aarch64.hashed.lock: 116 hashed pins; "
        "supported=cp312-linux-aarch64" in result.stdout
    )
    assert (
        "requirements.cp312-macosx_11_0_arm64.hashed.lock: 116 hashed pins; "
        "supported=cp312-macosx_11_0_arm64" in result.stdout
    )
    assert (
        "requirements.cp312-win_amd64.hashed.lock: 117 hashed pins; "
        "supported=cp312-win_amd64" in result.stdout
    )
    assert "requirements.platform.json:" in result.stdout
    assert "requirements.markers.json:" in result.stdout
    assert re.search(
        r"supported environment: cp312-(?:linux-x86_64|linux-aarch64|"
        r"macosx_11_0_arm64|win_amd64)\b",
        result.stdout,
    )
    assert "web/package-lock.json:" in result.stdout
    assert "dependency lock check passed" in result.stdout


def test_check_script_passes_without_cache_directory(tmp_path):
    """默认检查只校验清单格式/一致性，不依赖 pip 缓存（CI 环境无缓存）。"""
    root = _copy_fixture(tmp_path)
    result = _run_check(root, {"PIP_CACHE_DIR": str(tmp_path / "missing-cache")})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "hash verification against cache" not in result.stdout
    assert "dependency lock check passed" in result.stdout


def test_check_script_works_without_packaging_fallback():
    result = _run_check(ROOT, {"CHECK_DEPS_DISABLE_PACKAGING": "1"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dependency lock check passed" in result.stdout


def test_ci_installs_from_hashed_lockfile_with_require_hashes():
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    cnb = (ROOT / ".cnb.yml").read_text(encoding="utf-8")
    hashed_install = "pip install --require-hashes -r requirements.hashed.lock"
    assert workflow.count(f"          {hashed_install}") == 4
    assert cnb.count(f"script: {hashed_install}") == 1
    assert "pip install -r requirements.lock" not in workflow
    assert "pip install -r requirements.lock" not in cnb
    assert "pip install -r requirements.txt" not in workflow
    assert "pip install -r requirements.txt" not in cnb


def test_check_script_rejects_unsorted_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    lines = _lock_lines(root)
    indices = _pin_indices(lines)
    lines[indices[0]], lines[indices[1]] = lines[indices[1]], lines[indices[0]]
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "排序" in result.stderr


def test_check_script_rejects_duplicate_lock_entry(tmp_path):
    root = _copy_fixture(tmp_path)
    lines = _lock_lines(root)
    first_pin = lines[_pin_indices(lines)[0]]
    lines.append(first_pin)
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "重复包" in result.stderr


def test_check_script_rejects_unpinned_or_noncanonical_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    lines = _replace_pin(_lock_lines(root), "fastapi", "fastapi>=0.115.0")
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "非精确锁定行" in result.stderr

    root = _copy_fixture(tmp_path / "canonical")
    lines = _replace_pin(_lock_lines(root), "pyyaml", "PyYAML==6.0.4")
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "未规范化" in result.stderr


def test_check_script_rejects_missing_direct_dependency(tmp_path):
    root = _copy_fixture(tmp_path)
    lines = _replace_pin(_lock_lines(root), "fastapi", None)
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "fastapi" in result.stderr
    assert "未锁定" in result.stderr

    root = _copy_fixture(tmp_path / "dev")
    lines = _replace_pin(_lock_lines(root), "pytest", None)
    _write_lock_lines(root, lines)
    result = _run_check(root)
    assert result.returncode != 0
    assert "pytest" in result.stderr
    assert "未锁定" in result.stderr


@pytest.mark.parametrize("disable_packaging", ["", "1"])
def test_check_script_rejects_version_outside_constraint(tmp_path, disable_packaging):
    root = _copy_fixture(tmp_path)
    lines = _replace_pin(_lock_lines(root), "fastapi", "fastapi==0.1.0")
    _write_lock_lines(root, lines)
    extra_env = {"CHECK_DEPS_DISABLE_PACKAGING": "1"} if disable_packaging else None
    result = _run_check(root, extra_env)
    assert result.returncode != 0
    assert "fastapi==0.1.0" in result.stderr
    assert "不满足约束" in result.stderr


def test_web_package_manager_uses_single_npm_lock():
    assert WEB_PACKAGE.is_file()
    assert WEB_PACKAGE_LOCK.is_file()
    for name in FORBIDDEN_WEB_LOCKS:
        assert not (WEB_DIR / name).exists(), f"unexpected duplicate lock: web/{name}"
    package = json.loads(WEB_PACKAGE.read_text(encoding="utf-8"))
    lock = json.loads(WEB_PACKAGE_LOCK.read_text(encoding="utf-8"))
    assert isinstance(lock.get("lockfileVersion"), int)
    assert lock["lockfileVersion"] in (2, 3)
    root_package = lock["packages"][""]
    for section in ("dependencies", "devDependencies"):
        assert root_package.get(section, {}) == package.get(section, {})
        for dependency in package.get(section, {}):
            assert f"node_modules/{dependency}" in lock["packages"]


def test_check_script_rejects_duplicate_pnpm_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    (root / "web" / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n", encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "pnpm-lock.yaml" in result.stderr


def test_check_script_rejects_stale_package_json_against_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    package_path = root / "web" / "package.json"
    package = json.loads(package_path.read_text(encoding="utf-8"))
    package["dependencies"]["axios"] = "^9.9.9"
    package_path.write_text(json.dumps(package, indent=2), encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "axios" in result.stderr
    assert "约束不一致" in result.stderr

    root = _copy_fixture(tmp_path / "missing")
    lock_path = root / "web" / "package-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    del lock["packages"][""]["dependencies"]["axios"]
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "axios" in result.stderr
    assert "缺少" in result.stderr


def test_check_script_rejects_invalid_lockfile_version(tmp_path):
    root = _copy_fixture(tmp_path)
    lock_path = root / "web" / "package-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["lockfileVersion"] = 1
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "lockfileVersion" in result.stderr


def _write_manifest(root: Path, filename: str, data: dict, sort_keys: bool = True) -> None:
    text = json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"
    (root / filename).write_text(text, encoding="utf-8")


def test_hashes_manifest_is_complete_sorted_and_deterministic():
    pins = dict(_parse_lock())
    text = HASHES_MANIFEST.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["schema_version"] == 2
    assert data["lockfile"] == "requirements.lock"
    assert data["primary_environment"] == "cp312-linux-x86_64"
    expected_envs = EXPECTED_ENVIRONMENTS
    assert data["supported_environments"] == expected_envs
    assert sorted(data["environments"]) == expected_envs
    assert set(data["generated_on"]) == {"implementation", "platform", "python_version"}
    artifacts = data["artifacts"]
    assert list(artifacts) == sorted(artifacts)
    assert all(re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) for entry in artifacts.values())
    assert all(entry["source"] == "pip-cache" for entry in artifacts.values())
    assert all(not entry["filename"].startswith("/") for entry in artifacts.values())
    assert data["unhashed"] == sorted(data["unhashed"])
    accounted = set(artifacts) | set(data["unhashed"])
    expected_pins = {f"{name}=={version}" for name, version in pins.items()}
    assert accounted == expected_pins
    assert not (set(artifacts) & set(data["unhashed"]))
    primary = data["environments"]["cp312-linux-x86_64"]
    assert primary["artifacts"] == artifacts
    assert primary["unhashed"] == data["unhashed"]
    assert primary["source"] == "pip-cache"
    assert primary["platform"] == "linux"
    assert primary["machine"] == "x86_64"
    assert primary["python_version"] == "3.12"
    assert primary["hashed_lock"] == "requirements.hashed.lock"
    assert primary["pins"] == pins
    assert primary["coverage"] == {
        "hashed_pins": len(pins),
        "total_pins": len(pins),
        "unhashed_pins": 0,
    }
    assert data["coverage"] == primary["coverage"]
    win_expected = {
        name: version
        for name, version in pins.items()
        if name != "uvloop"
    }
    win_expected.update(WIN_PINS)
    win_expected = dict(sorted(win_expected.items()))
    for env_id in ("cp312-linux-aarch64", "cp312-macosx_11_0_arm64", "cp312-win_amd64"):
        env = data["environments"][env_id]
        expected_env_pins = win_expected if env_id == "cp312-win_amd64" else pins
        assert env["pins"] == expected_env_pins
        assert list(env["artifacts"]) == sorted(env["artifacts"])
        assert set(env["artifacts"]) == {
            f"{name}=={version}" for name, version in expected_env_pins.items()
        }
        assert env["unhashed"] == []
        assert env["source"] == "pypi-json"
        assert env["hashed_lock"] == f"requirements.{env_id}.hashed.lock"
        assert env["coverage"] == {
            "hashed_pins": len(expected_env_pins),
            "total_pins": len(expected_env_pins),
            "unhashed_pins": 0,
        }
        assert env["platform_tags"] == sorted(set(env["platform_tags"]))
        assert all(
            entry["source"] == "pypi-json"
            and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
            and entry["filename"].endswith(".whl")
            for entry in env["artifacts"].values()
        )
    assert data["environments"]["cp312-linux-aarch64"]["platform"] == "linux"
    assert data["environments"]["cp312-linux-aarch64"]["machine"] == "aarch64"
    assert data["environments"]["cp312-macosx_11_0_arm64"]["platform"] == "darwin"
    assert data["environments"]["cp312-macosx_11_0_arm64"]["machine"] == "arm64"
    win_env = data["environments"]["cp312-win_amd64"]
    assert win_env["platform"] == "win32"
    assert win_env["machine"] == "amd64"
    assert win_env["platform_tags"] == ["win_amd64"]
    assert "uvloop" not in win_env["pins"]
    assert "uvloop==0.23.0" not in win_env["artifacts"]
    assert win_env["pins"]["colorama"] == "0.4.6"
    assert win_env["pins"]["tzdata"] == "2026.6"
    assert win_env["artifacts"]["colorama==0.4.6"]["filename"].endswith(".whl")
    assert win_env["artifacts"]["tzdata==2026.6"]["filename"].endswith(".whl")
    assert data["blocked_environments"] == {}
    assert "cp312-win_amd64" in data["supported_environments"]


def test_platform_manifest_covers_pins_and_known_environments():
    pins = dict(_parse_lock())
    text = PLATFORM_MANIFEST.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["schema_version"] == 2
    assert data["lock_platform_neutral"] is True
    expected_envs = EXPECTED_ENVIRONMENTS
    assert data["primary_environment"] == "cp312-linux-x86_64"
    assert data["supported_environments"] == expected_envs
    assert sorted(data["environments"]) == expected_envs
    assert data["python_version"] == "3.12"
    assert data["platform"] == "linux"
    assert data["machine"] == "x86_64"
    assert data["requires_python"] == ">=3.12,<3.13"
    assert set(data["environment_markers"]) == {"darwin", "linux", "win32"}
    assert data["environment_markers"]["linux"]["supported"] is True
    assert data["environment_markers"]["darwin"]["supported"] is True
    assert data["environment_markers"]["win32"]["supported"] is True
    assert data["unsupported_platforms_reason"] == {}
    assert data["required_wheelhouse_actions"] == {}
    assert data["blocked_environments"] == {}
    win_pins = {
        name: version for name, version in pins.items() if name != "uvloop"
    }
    win_pins.update(WIN_PINS)
    win_pins = dict(sorted(win_pins.items()))
    for env_id in expected_envs:
        env = data["environments"][env_id]
        assert env["hashed_lock"] == (
            "requirements.hashed.lock"
            if env_id == "cp312-linux-x86_64"
            else f"requirements.{env_id}.hashed.lock"
        )
        expected_env_pins = win_pins if env_id == "cp312-win_amd64" else pins
        assert env["pins"] == expected_env_pins
        assert list(env["packages"]) == sorted(env["packages"])
        assert set(env["packages"]) == {
            f"{name}=={version}" for name, version in expected_env_pins.items()
        }
        assert env["platform_specific_packages"] == sorted(
            key for key, entry in env["packages"].items() if not entry["pure_python"]
        )
        assert env["coverage"]["total_pins"] == len(expected_env_pins)
        assert env["coverage"]["wheel_pins"] == len(expected_env_pins)
        assert env["coverage"]["pure_python_pins"] + env["coverage"]["platform_specific_pins"] == len(
            expected_env_pins
        )
    assert data["environments"]["cp312-linux-x86_64"]["packages"] == data["packages"]
    assert data["coverage"] == data["environments"]["cp312-linux-x86_64"]["coverage"]
    win_packages = data["environments"]["cp312-win_amd64"]["packages"]
    assert "uvloop==0.23.0" not in win_packages
    assert win_packages["colorama==0.4.6"]["pure_python"] is True
    assert win_packages["tzdata==2026.6"]["pure_python"] is True
    assert win_packages["pydantic-core==2.50.5"]["environment"] == "win32"
    assert all(
        set(entry["platform_tags"]) <= {"any", "win_amd64"}
        for entry in win_packages.values()
    )
    packages = data["packages"]
    assert data["platform_specific_packages"] == sorted(
        key for key, entry in packages.items() if not entry["pure_python"]
    )
    assert len(data["platform_specific_packages"]) == 27
    assert list(packages) == sorted(packages)
    assert set(packages) == {f"{name}=={version}" for name, version in pins.items()}
    for key, entry in packages.items():
        assert entry["environment"] in {"any", "linux", "darwin", "win32", "source"}, key
        assert entry["platform_tags"] == sorted(set(entry["platform_tags"]))
        if entry["pure_python"]:
            assert entry["environment"] == "any"
            assert entry["platform_tags"] == ["any"]
        else:
            assert entry["environment"] == "linux"
            assert any(tag.startswith(("manylinux", "linux")) for tag in entry["platform_tags"])
    for name in ("uvloop", "httptools", "watchfiles", "psycopg2-binary", "ruff"):
        assert packages[f"{name}=={pins[name]}"]["pure_python"] is False
    assert packages[f"fastapi=={pins['fastapi']}"]["pure_python"] is True
    conditional_pairs = {
        (key, item["requirement"], item["marker"])
        for key, entry in packages.items()
        for item in entry["conditional_requirements"]
    }
    assert any("tzdata" in requirement and "win32" in marker for _, requirement, marker in conditional_pairs)
    assert any("colorama" in requirement and "win32" in marker for _, requirement, marker in conditional_pairs)


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda data: data.pop("unhashed"), "顶层字段非法"),
        (lambda data: data["artifacts"][next(iter(data["artifacts"]))].update(sha256="abc"), "sha256"),
    ],
)
def test_check_script_rejects_malformed_hash_manifest(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.hashes.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr


def test_check_script_rejects_missing_hash_manifest(tmp_path):
    root = _copy_fixture(tmp_path)
    (root / "requirements.hashes.json").unlink()
    result = _run_check(root)
    assert result.returncode != 0
    assert "缺少 requirements.hashes.json" in result.stderr


def test_check_script_rejects_invalid_hash_json_syntax(tmp_path):
    root = _copy_fixture(tmp_path)
    (root / "requirements.hashes.json").write_text("{not json\n", encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "JSON 解析失败" in result.stderr


def test_check_script_rejects_orphan_and_version_mismatch_hashes(tmp_path):
    root = _copy_fixture(tmp_path)
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    data["artifacts"]["not-a-package==1.0"] = {
        "filename": "not_a_package-1.0-py3-none-any.whl",
        "sha256": "0" * 64,
        "source": "pip-cache",
    }
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "孤立哈希条目" in result.stderr

    root = _copy_fixture(tmp_path / "version")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    key = "fastapi==" + dict(_parse_lock())["fastapi"]
    data["artifacts"]["fastapi==0.0.1"] = data["artifacts"].pop(key)
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "版本与 requirements.lock 不一致" in result.stderr


def test_check_script_rejects_missing_or_duplicate_hash_coverage(tmp_path):
    root = _copy_fixture(tmp_path)
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    removed_key = "fastapi==" + dict(_parse_lock())["fastapi"]
    delivery = data["artifacts"].pop(removed_key)
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "遗漏 lock pin" in result.stderr

    root = _copy_fixture(tmp_path / "orphan-unhashed")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    data["artifacts"][removed_key] = delivery
    data["unhashed"] = ["ghost==1.0"]
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "unhashed 孤立条目" in result.stderr

    root = _copy_fixture(tmp_path / "overlap")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    key = "fastapi==" + dict(_parse_lock())["fastapi"]
    data["artifacts"][key] = delivery
    data["unhashed"] = sorted([*data["unhashed"], key])
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "同时出现在 artifacts 与 unhashed" in result.stderr


def test_check_script_rejects_unsorted_artifacts_and_unhashed(tmp_path):
    root = _copy_fixture(tmp_path)
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    keys = list(data["artifacts"])
    data["artifacts"] = {
        key: data["artifacts"][key] for key in [keys[1], keys[0], *keys[2:]]
    }
    _write_manifest(root, "requirements.hashes.json", data, sort_keys=False)
    result = _run_check(root)
    assert result.returncode != 0
    assert "未按 pin 排序" in result.stderr

    root = _copy_fixture(tmp_path / "unhashed")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    key = "fastapi==" + dict(_parse_lock())["fastapi"]
    data["artifacts"].pop(key)
    data["unhashed"] = [key]
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "哈希覆盖不完整" in result.stderr
    assert "unhashed=1" in result.stderr
    assert "受支持环境要求全部 lock pin 具备 sha256 证明" in result.stderr


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda data: data["environment_markers"].update(freebsd={"notes": "x", "supported": False, "wheel_tags": ["any"]}), "平台标记非法"),
        (lambda data: data.update(lock_platform_neutral=False), "lock_platform_neutral 必须为 true"),
        (lambda data: data["packages"].pop(next(iter(data["packages"]))), "缺少 lock pin 的平台条目"),
        (
            lambda data: data["packages"][next(iter(data["packages"]))].update(
                environment="linux", pure_python=True, platform_tags=["any"]
            ),
            "纯 Python 包必须",
        ),
        (
            lambda data: data["packages"][next(iter(data["packages"]))].update(
                conditional_requirements=[
                    {"marker": "mystery_flag == 'yes'", "requirement": "tzdata"}
                ]
            ),
            "未知标记变量",
        ),
    ],
)
def test_check_script_rejects_invalid_platform_manifest(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.platform.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    _write_manifest(root, "requirements.platform.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr


def test_ci_wires_dependency_lock_check():
    assert CHECK_SCRIPT.is_file()
    assert GENERATOR_SCRIPT.is_file()
    assert HASHES_MANIFEST.is_file()
    assert PLATFORM_MANIFEST.is_file()
    assert MARKERS_MANIFEST.is_file()
    assert "scripts/ci/check-deps-lock.sh" in BACKEND_CHECKS.read_text(encoding="utf-8")
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/ci/check-deps-lock.sh" in ci_text
    assert "scripts/ci/check-deploy-manifests.sh" in ci_text
    assert "cp312-linux-x86_64" in ci_text
    assert "runs-on: ubuntu-24.04" in ci_text


def test_markers_manifest_is_deterministic_pep508_and_covers_all_pins():
    pins = dict(_parse_lock())
    text = MARKERS_MANIFEST.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["schema_version"] == 2
    assert data["lockfile"] == "requirements.lock"
    expected_envs = EXPECTED_ENVIRONMENTS
    assert data["primary_environment"] == "cp312-linux-x86_64"
    assert data["supported_environments"] == expected_envs
    assert sorted(data["environments"]) == expected_envs
    for env_id in expected_envs:
        env = data["environments"][env_id]
        assert list(env["pins"]) == sorted(env["pins"])
        assert sorted(env["packages"]) == sorted(
            f"{name}=={version}" for name, version in env["pins"].items()
        )
        if env_id != "cp312-win_amd64":
            assert sorted(env["packages"]) == sorted(data["packages"])
    assert set(data["generated_on"]) == {"implementation", "platform", "python_version"}
    packages = data["packages"]
    assert list(packages) == sorted(packages)
    assert set(packages) == {f"{name}=={version}" for name, version in pins.items()}
    pure_marker = 'python_version == "3.12"'
    platform_marker = (
        'sys_platform == "linux" and platform_machine == "x86_64" and python_version == "3.12"'
    )
    platform = json.loads(PLATFORM_MANIFEST.read_text(encoding="utf-8"))
    conditional_count = 0
    for key, entry in packages.items():
        assert set(entry) == {"conditional_requirements", "marker", "pure_python"}, key
        assert isinstance(entry["pure_python"], bool)
        assert entry["pure_python"] is platform["packages"][key]["pure_python"]
        assert entry["marker"] == (pure_marker if entry["pure_python"] else platform_marker), key
        _parse_marker_expression(entry["marker"])
        for conditional in entry["conditional_requirements"]:
            assert set(conditional) == {"marker", "requirement"}
            _parse_marker_expression(conditional["marker"])
            conditional_count += 1
        assert entry["conditional_requirements"] == platform["packages"][key][
            "conditional_requirements"
        ]
    assert conditional_count == 25


def test_check_script_supported_environment_gate_and_overrides():
    explicit = _run_check(ROOT, args=["--platform", "linux/x86_64", "--python", "3.12"])
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr
    assert "supported environment: cp312-linux-x86_64" in explicit.stdout

    unsupported_platform = _run_check(
        ROOT, args=["--platform", "darwin/arm64", "--python", "3.12"]
    )
    assert unsupported_platform.returncode != 0
    assert "不受支持的环境 cp312-darwin-arm64" in unsupported_platform.stderr
    assert (
        "supported matrix ['cp312-linux-aarch64', 'cp312-linux-x86_64', "
        "'cp312-macosx_11_0_arm64', 'cp312-win_amd64']"
        in unsupported_platform.stderr
    )
    assert "CHECK_DEPS_ALLOW_OTHER_PLATFORM=1" in unsupported_platform.stderr

    win_platform = _run_check(
        ROOT, args=["--platform", "win32/amd64", "--python", "3.12"]
    )
    assert win_platform.returncode == 0, win_platform.stdout + win_platform.stderr
    assert "supported environment: cp312-win_amd64" in win_platform.stdout

    future_python = _run_check(ROOT, args=["--platform", "linux/x86_64", "--python", "3.13"])
    assert future_python.returncode != 0
    assert "cp313-linux-x86_64" in future_python.stderr
    assert "不受支持的环境" in future_python.stderr

    override = _run_check(
        ROOT,
        extra_env={"CHECK_DEPS_ALLOW_OTHER_PLATFORM": "1"},
        args=["--platform", "darwin/arm64", "--python", "3.12"],
    )
    assert override.returncode == 0, override.stdout + override.stderr
    assert "environment gate skipped (CHECK_DEPS_ALLOW_OTHER_PLATFORM=1)" in override.stdout
    assert "dependency lock check passed" in override.stdout

    selected_linux = _run_check(ROOT, args=["--env", "cp312-linux-aarch64"])
    assert selected_linux.returncode == 0, selected_linux.stdout + selected_linux.stderr
    assert "supported environment: cp312-linux-aarch64" in selected_linux.stdout
    assert "selected via --env/--verify-env" in selected_linux.stdout

    verified_mac = _run_check(ROOT, args=["--verify-env", "cp312-macosx_11_0_arm64"])
    assert verified_mac.returncode == 0, verified_mac.stdout + verified_mac.stderr
    assert (
        "verified environment: cp312-macosx_11_0_arm64; python_version=3.12; "
        "platform=darwin; machine=arm64" in verified_mac.stdout
    )
    assert "hashed_pins=116/116" in verified_mac.stdout

    selected_win = _run_check(ROOT, args=["--env", "cp312-win_amd64"])
    assert selected_win.returncode == 0, selected_win.stdout + selected_win.stderr
    assert "supported environment: cp312-win_amd64" in selected_win.stdout
    assert "selected via --env/--verify-env" in selected_win.stdout

    verified_win = _run_check(ROOT, args=["--verify-env", "cp312-win_amd64"])
    assert verified_win.returncode == 0, verified_win.stdout + verified_win.stderr
    assert (
        "verified environment: cp312-win_amd64; python_version=3.12; "
        "platform=win32; machine=amd64; platform_tags=win_amd64" in verified_win.stdout
    )
    assert "hashed_pins=117/117" in verified_win.stdout

    for unsupported_env in ("win_amd64", "cp312-win32-amd64"):
        unsupported_selection = _run_check(ROOT, args=["--env", unsupported_env])
        assert unsupported_selection.returncode != 0
        assert "不受支持的环境" in unsupported_selection.stderr
        unsupported_verify = _run_check(ROOT, args=["--verify-env", unsupported_env])
        assert unsupported_verify.returncode != 0
        assert "不受支持的环境" in unsupported_verify.stderr
    unknown = _run_check(ROOT, args=["--env", "cp312-linux-riscv64"])
    assert unknown.returncode != 0
    assert "不受支持的环境" in unknown.stderr

    matrix = _run_check(ROOT, args=["--print-matrix"])
    assert matrix.returncode == 0, matrix.stdout + matrix.stderr
    assert (
        "supported matrix: primary_environment=cp312-linux-x86_64; "
        "supported_environments=cp312-linux-aarch64,cp312-linux-x86_64,"
        "cp312-macosx_11_0_arm64,cp312-win_amd64" in matrix.stdout
    )
    assert "python_version=3.12; platform=linux; machine=x86_64; requires_python=>=3.12,<3.13" in (
        matrix.stdout
    )
    assert "packages=116; pure_python=89; platform_specific=27" in matrix.stdout
    assert "environment: cp312-linux-aarch64;" in matrix.stdout
    assert "environment: cp312-macosx_11_0_arm64;" in matrix.stdout
    assert (
        "environment: cp312-win_amd64; python_version=3.12; platform=win32; "
        "machine=amd64; platform_tags=win_amd64; "
        "hashed_lock=requirements.cp312-win_amd64.hashed.lock; hashed_pins=117/117"
        in matrix.stdout
    )
    assert "blocked environment:" not in matrix.stdout


def test_check_script_rejects_missing_hash_pin_and_non_supported_hash_proof(tmp_path):
    root = _copy_fixture(tmp_path / "missing")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    key = "fastapi==" + dict(_parse_lock())["fastapi"]
    data["artifacts"].pop(key)
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "遗漏 lock pin" in result.stderr

    root = _copy_fixture(tmp_path / "proof")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    data["generated_on"]["platform"] = "darwin"
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "并非针对受支持平台生成" in result.stderr

    root = _copy_fixture(tmp_path / "future-python")
    data = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    data["generated_on"]["python_version"] = "3.13.1"
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert "生成环境 Python 与受支持矩阵不一致" in result.stderr


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda data: data.update(supported_environments=["cp311-linux-x86_64"]),
            "supported_environments 与 python/platform/machine 不一致",
        ),
        (
            lambda data: data.update(requires_python=">=3.12"),
            "必须限定在 3.12.x",
        ),
        (
            lambda data: data["environment_markers"]["darwin"].update(supported=False),
            "与 supported matrix 不一致",
        ),
        (
            lambda data: data["packages"]["uvloop==0.23.0"].update(
                platform_tags=["manylinux_2_28_aarch64"]
            ),
            "machine=x86_64",
        ),
        (
            lambda data: data["packages"]["uvloop==0.23.0"].update(
                requires_python=">=3.13"
            ),
            "不包含 supported matrix Python 3.12",
        ),
        (
            lambda data: data["unsupported_platforms_reason"].update(win32="stale"),
            "平台键非法",
        ),
        (
            lambda data: data["required_wheelhouse_actions"].update(win32="stale"),
            "平台键非法",
        ),
        (
            lambda data: data["platform_specific_packages"].remove("uvloop==0.23.0"),
            "platform_specific_packages 与 packages 不一致",
        ),
        (
            lambda data: data["packages"]["uvloop==0.23.0"].update(
                conditional_requirements=[
                    {"marker": 'platform_python_implementation != "PyPy"', "requirement": "cffi"}
                ]
            ),
            "未知标记变量",
        ),
        (
            lambda data: data["packages"]["fastapi==0.165.0"].update(
                conditional_requirements=[
                    {"marker": "python_version ==", "requirement": "x"}
                ]
            ),
            "语法非法",
        ),
    ],
)
def test_check_script_rejects_invalid_matrix_and_markers(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.platform.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    # Allow conditional_requirements additions to remain deterministic list ordering.
    _write_manifest(root, "requirements.platform.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda data: data["packages"]["fastapi==0.165.0"].update(
                marker='sys_platform == "win32" and python_version == "3.12"'
            ),
            "marker 与 supported matrix 不一致",
        ),
        (
            lambda data: data["packages"]["fastapi==0.165.0"].update(
                marker='mystery_flag == "yes" and python_version == "3.12"'
            ),
            "未知标记变量",
        ),
        (
            lambda data: data["packages"]["uvloop==0.23.0"].update(pure_python=True),
            "pure_python 与 requirements.platform.json 不一致",
        ),
        (
            lambda data: data.update(supported_environments=["cp311-linux-x86_64"]),
            "supported_environments 与 requirements.platform.json 不一致",
        ),
        (
            lambda data: data.update(generated_on={**data["generated_on"], "platform": "darwin"}),
            "并非针对受支持平台生成",
        ),
        (
            lambda data: data["packages"].pop("fastapi==0.165.0"),
            "缺少 lock pin 的环境 marker 条目",
        ),
    ],
)
def test_check_script_rejects_invalid_markers_manifest(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.markers.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    _write_manifest(root, "requirements.markers.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr


def _parse_hashed_lock(path: Path = HASHED_LOCK) -> list[tuple[str, str, list[str]]]:
    entries: list[tuple[str, str, list[str]]] = []
    buffer = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not buffer and (not stripped or stripped.startswith("#")):
            continue
        continued = stripped.endswith("\\")
        segment = stripped[:-1].strip() if continued else stripped
        buffer = f"{buffer} {segment}".strip()
        if continued:
            continue
        tokens = buffer.split()
        buffer = ""
        match = LOCK_LINE_RE.fullmatch(tokens[0])
        assert match, f"invalid hashed pin line: {tokens[0]!r}"
        hashes: list[str] = []
        for token in tokens[1:]:
            assert token.startswith("--hash=sha256:"), token
            value = token.split(":", 1)[1]
            assert re.fullmatch(r"[0-9a-f]{64}", value), value
            hashes.append(value)
        assert hashes, f"missing hash for {tokens[0]}"
        entries.append((match.group(1), match.group(2), hashes))
    assert not buffer
    return entries


def _hashed_blocks(root: Path) -> tuple[list[str], list[list[str]]]:
    lines = (root / "requirements.hashed.lock").read_text(encoding="utf-8").splitlines()
    header: list[str] = []
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        if line.startswith((" ", "\t")):
            assert current is not None, f"orphan continuation line: {line!r}"
            current.append(line)
        elif line.startswith("#") or not line.strip():
            if current is None:
                header.append(line)
            else:
                blocks.append(current)
                current = None
                if line.strip() == "":
                    header.append(line)
        else:
            if current is not None:
                blocks.append(current)
            current = [line]
    if current is not None:
        blocks.append(current)
    return header, blocks


def _write_hashed_blocks(root: Path, header: list[str], blocks: list[list[str]]) -> None:
    lines = [*header, *(line for block in blocks for line in block)]
    (root / "requirements.hashed.lock").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_hashed_lock_matches_lock_hashes_and_header():
    assert HASHED_LOCK.is_file()
    text = HASHED_LOCK.read_text(encoding="utf-8")
    entries = _parse_hashed_lock()
    lock_pins = _parse_lock()
    assert len(entries) == len(lock_pins) == 116
    assert [(name, version) for name, version, _ in entries] == lock_pins
    names = [name for name, _, _ in entries]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    manifest = json.loads(HASHES_MANIFEST.read_text(encoding="utf-8"))
    for name, version, hashes in entries:
        key = f"{name}=={version}"
        assert Requirement(key).name in {name, name.replace("-", "_")}
        expected = manifest["artifacts"][key]["sha256"]
        expected_list = [expected] if isinstance(expected, str) else sorted(set(expected))
        assert hashes == expected_list, key
        assert hashes == sorted(set(hashes)), key
    header = "\n".join(
        line for line in text.splitlines() if line.startswith("#")
    )
    assert "supported platform cp312-linux-x86_64" in header
    assert "pip install --require-hashes -r requirements.hashed.lock" in header
    assert "do not edit manually" in header
    assert "/root/" not in text and "/opt/" not in text
    assert not re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)


def test_check_script_prints_hashed_lock_summary_and_content():
    result = _run_check(ROOT, args=["--print-hashed"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "requirements.hashed.lock: 116 hashed pins; supported=cp312-linux-x86_64" in (
        result.stdout
    )
    assert "--- requirements.hashed.lock ---" in result.stdout
    assert "pip install --require-hashes -r requirements.hashed.lock" in result.stdout


def test_check_script_rejects_missing_hashed_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    (root / "requirements.hashed.lock").unlink()
    result = _run_check(root)
    assert result.returncode != 0
    assert "缺少 requirements.hashed.lock" in result.stderr


def test_check_script_rejects_hashed_lock_mutations(tmp_path):
    cases: list[tuple[str, object, str]] = []

    def mutate_missing(header, blocks):
        return header, blocks[1:]

    def mutate_extra(header, blocks):
        return header, [
            *blocks,
            ["zzz-extra==1.0 \\", "    --hash=sha256:" + "0" * 64],
        ]

    def mutate_wrong_hash(header, blocks):
        value = blocks[0][1].split("sha256:", 1)[1]
        replacement = "0" * 64 if value != "0" * 64 else "1" * 64
        blocks[0][1] = f"    --hash=sha256:{replacement}"
        return header, blocks

    def mutate_fake_hash(header, blocks):
        blocks[0][1] = "    --hash=sha256:not-a-real-hash"
        return header, blocks

    def mutate_duplicate(header, blocks):
        return header, [*blocks, list(blocks[0])]

    def mutate_unsorted(header, blocks):
        blocks[0], blocks[1] = blocks[1], blocks[0]
        return header, blocks

    def mutate_missing_hash(header, blocks):
        pin = blocks[0][0].rstrip("\\").strip()
        blocks[0] = [pin]
        return header, blocks

    def mutate_header(header, blocks):
        return [line.replace("cp312-linux-x86_64", "cp999-other") for line in header], blocks

    cases = [
        ("missing-pin", mutate_missing, "缺少 lock pin"),
        ("extra-pin", mutate_extra, "孤立 pin"),
        ("wrong-hash", mutate_wrong_hash, "哈希与 requirements.hashes.json 不一致"),
        ("fake-hash", mutate_fake_hash, "非法哈希/选项"),
        ("duplicate", mutate_duplicate, "重复包"),
        ("unsorted", mutate_unsorted, "未按规范包名排序"),
        ("missing-hash", mutate_missing_hash, "缺少 --hash"),
        ("header", mutate_header, "头部缺少受支持环境声明"),
    ]
    for name, mutate, expected in cases:
        root = _copy_fixture(tmp_path / name)
        header, blocks = _hashed_blocks(root)
        header, blocks = mutate(header, blocks)
        _write_hashed_blocks(root, header, blocks)
        result = _run_check(root)
        assert result.returncode != 0, name
        assert expected in result.stderr, (name, result.stderr)

    root = _copy_fixture(tmp_path / "extra-comment")
    text = (root / "requirements.hashed.lock").read_text(encoding="utf-8")
    (root / "requirements.hashed.lock").write_text(text + "# tampered extra comment\n", encoding="utf-8")
    result = _run_check(root)
    assert result.returncode != 0
    assert "与生成器确定性输出不一致" in result.stderr


def test_environment_hashed_locks_match_env_hashes_and_format():
    manifest = json.loads(HASHES_MANIFEST.read_text(encoding="utf-8"))
    for env_id, env in manifest["environments"].items():
        relpath = env["hashed_lock"]
        path = ROOT / relpath
        assert path.is_file(), relpath
        text = path.read_text(encoding="utf-8")
        entries = _parse_hashed_lock(path)
        expected_pins = sorted(
            (name, version) for name, version in env["pins"].items()
        )
        assert [(name, version) for name, version, _ in entries] == expected_pins
        names = [name for name, _, _ in entries]
        assert names == sorted(names)
        assert len(names) == len(set(names))
        for name, version, hashes in entries:
            key = f"{name}=={version}"
            expected = env["artifacts"][key]["sha256"]
            expected_list = [expected] if isinstance(expected, str) else sorted(set(expected))
            assert hashes == expected_list, (env_id, key)
            assert hashes == sorted(set(hashes)), (env_id, key)
        header = "\n".join(line for line in text.splitlines() if line.startswith("#"))
        assert f"supported platform {env_id}" in header
        assert f"pip install --require-hashes -r {relpath}" in header
        assert "do not edit manually" in header
        assert "/root/" not in text and "/opt/" not in text
        assert not re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)
    win_text = (ROOT / "requirements.cp312-win_amd64.hashed.lock").read_text(encoding="utf-8")
    assert "uvloop==" not in win_text
    assert "colorama==0.4.6" in win_text
    assert "tzdata==2026.6" in win_text
    assert "# Environment pin set differs from requirements.lock: +colorama,tzdata -uvloop" in win_text


def test_environment_hashes_and_platform_manifests_are_consistent():
    hashes = json.loads(HASHES_MANIFEST.read_text(encoding="utf-8"))
    platform_data = json.loads(PLATFORM_MANIFEST.read_text(encoding="utf-8"))
    markers_data = json.loads(MARKERS_MANIFEST.read_text(encoding="utf-8"))
    assert set(hashes["environments"]) == set(platform_data["environments"])
    assert set(markers_data["environments"]) == set(hashes["environments"])
    for env_id, h_env in hashes["environments"].items():
        p_env = platform_data["environments"][env_id]
        m_env = markers_data["environments"][env_id]
        for field in (
            "hashed_lock",
            "implementation",
            "machine",
            "pins",
            "platform",
            "platform_tags",
            "python_version",
            "requires_python",
        ):
            assert h_env[field] == p_env[field], (env_id, field)
        assert h_env["pins"] == m_env["pins"]
        expected_keys = {
            f"{name}=={version}" for name, version in h_env["pins"].items()
        }
        assert set(h_env["artifacts"]) == set(p_env["packages"]) == expected_keys
        assert set(m_env["packages"]) == expected_keys
        cov = h_env["coverage"]
        expected_total = 117 if env_id == "cp312-win_amd64" else 116
        assert len(h_env["pins"]) == expected_total
        assert cov["total_pins"] == p_env["coverage"]["total_pins"] == expected_total
        assert cov["hashed_pins"] == p_env["coverage"]["wheel_pins"] == expected_total
        assert cov["unhashed_pins"] == 0
        if env_id != hashes["primary_environment"]:
            for key, artifact in h_env["artifacts"].items():
                package = p_env["packages"][key]
                filename = artifact["filename"]
                abi_tags = filename[:-4].split("-")[-2].split(".")
                platform_tags = filename[:-4].split("-")[-1].split(".")
                pure = all(tag == "none" for tag in abi_tags) and all(
                    tag == "any" for tag in platform_tags
                )
                assert package["pure_python"] is pure, (env_id, key)
                expected_tags = (
                    ["any"]
                    if pure
                    else sorted({tag for tag in platform_tags if tag != "any"})
                )
                assert package["platform_tags"] == expected_tags, (env_id, key)


def test_check_script_rejects_missing_environment_hashed_lock(tmp_path):
    root = _copy_fixture(tmp_path)
    (root / "requirements.cp312-macosx_11_0_arm64.hashed.lock").unlink()
    result = _run_check(root)
    assert result.returncode != 0
    assert "缺少 requirements.cp312-macosx_11_0_arm64.hashed.lock" in result.stderr


def test_check_script_rejects_environment_hashed_lock_mutations(tmp_path):
    relpath = "requirements.cp312-linux-aarch64.hashed.lock"

    def mutate_wrong_hash(root: Path) -> None:
        path = root / relpath
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "--hash=sha256:" in line:
                value = line.split("sha256:", 1)[1]
                replacement = "0" * 64 if value != "0" * 64 else "1" * 64
                lines[index] = line.replace(value, replacement)
                break
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def mutate_extra(root: Path) -> None:
        path = root / relpath
        path.write_text(
            path.read_text(encoding="utf-8")
            + "zzz-extra==1.0 \\\n    --hash=sha256:"
            + "0" * 64
            + "\n",
            encoding="utf-8",
        )

    def mutate_header(root: Path) -> None:
        path = root / relpath
        text = path.read_text(encoding="utf-8").replace(
            "cp312-linux-aarch64", "cp999-other"
        )
        path.write_text(text, encoding="utf-8")

    def mutate_unsorted(root: Path) -> None:
        path = root / relpath
        lines = path.read_text(encoding="utf-8").splitlines()
        starts = [
            index
            for index, line in enumerate(lines)
            if line.strip()
            and not line.startswith("#")
            and not line.startswith((" ", "\t"))
        ]
        assert len(starts) > 2
        first, second = starts[0], starts[1]
        third = starts[2]
        lines[first:third] = lines[second:third] + lines[first:second]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cases = [
        ("wrong-hash", mutate_wrong_hash, "哈希与 requirements.hashes.json 不一致"),
        ("extra-pin", mutate_extra, "孤立 pin"),
        ("header", mutate_header, "头部缺少受支持环境声明"),
        ("unsorted", mutate_unsorted, "未按规范包名排序"),
    ]
    for name, mutate, expected in cases:
        root = _copy_fixture(tmp_path / f"env-lock-{name}")
        mutate(root)
        result = _run_check(root)
        assert result.returncode != 0, name
        assert expected in result.stderr, (name, result.stderr)


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda data: data["blocked_environments"].update(win_amd64={}),
            "blocked_environments.win_amd64 字段非法",
        ),
        (
            lambda data: data["environments"]["cp312-win_amd64"].update(pins={}),
            "pins 必须为非空对象",
        ),
        (
            lambda data: data["environments"]["cp312-win_amd64"]["pins"].update(
                colorama="0.4.5"
            ),
            "哈希条目版本与 requirements.lock 不一致",
        ),
        (
            lambda data: data["environments"]["cp312-linux-aarch64"]["coverage"].update(
                hashed_pins=115
            ),
            "coverage 与实际 pin/哈希覆盖不一致",
        ),
        (
            lambda data: data["environments"]["cp312-macosx_11_0_arm64"].update(
                hashed_lock="requirements.wrong.hashed.lock"
            ),
            "hashed_lock 非法",
        ),
        (
            lambda data: data["environments"]["cp312-linux-aarch64"]["artifacts"][
                next(iter(data["environments"]["cp312-linux-aarch64"]["artifacts"]))
            ].update(sha256="abc"),
            "sha256",
        ),
    ],
)
def test_check_script_rejects_invalid_multi_env_hash_manifest(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.hashes.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    _write_manifest(root, "requirements.hashes.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda data: data["environments"]["cp312-linux-aarch64"]["packages"][
                "uvloop==0.23.0"
            ].update(platform_tags=["manylinux_2_28_x86_64"]),
            "machine=aarch64",
        ),
        (
            lambda data: data["environments"]["cp312-macosx_11_0_arm64"]["packages"][
                "playwright==1.61.0"
            ].update(pure_python=True, environment="any", platform_tags=["any"]),
            "pure_python 与 wheel 文件名不一致",
        ),
        (
            lambda data: data["environments"]["cp312-linux-aarch64"].update(
                platform_tags=["linux_aarch64"]
            ),
            "requirements.hashes.json environments.cp312-linux-aarch64.platform_tags 与 requirements.platform.json 不一致",
        ),
        (
            lambda data: data["environments"].pop("cp312-macosx_11_0_arm64"),
            "environments 键与 supported_environments 不一致",
        ),
        (
            lambda data: data["blocked_environments"].update(
                win_amd64={
                    "blockers": ["x"],
                    "environment": "cp312-linux-x86_64",
                    "implementation": "cpython",
                    "machine": "amd64",
                    "missing_conditional_pins": ["x"],
                    "platform": "win32",
                    "python_version": "3.12",
                    "reason": "x",
                    "wheelhouse_action": "x",
                }
            ),
            "不得出现在 supported_environments",
        ),
    ],
)
def test_check_script_rejects_invalid_multi_env_platform_manifest(tmp_path, mutate, expected):
    root = _copy_fixture(tmp_path)
    path = root / "requirements.platform.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if "environments" in data and "cp312-macosx_11_0_arm64" not in data["environments"]:
        # The env-removal mutation must also drop it from supported_environments to
        # reach the environments key consistency check rather than the matrix check.
        pass
    mutate(data)
    _write_manifest(root, "requirements.platform.json", data)
    result = _run_check(root)
    assert result.returncode != 0
    assert expected in result.stderr
