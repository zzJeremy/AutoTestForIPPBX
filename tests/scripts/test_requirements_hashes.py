# -*- coding: utf-8 -*-
"""R-10 follow-up：离线制品哈希生成器与平台标记清单守卫。

使用临时 fixture wheel / 缓存 / site-packages，验证：
- wheel 元数据解析与确定性 JSON 输出（无时间戳/无缓存绝对路径）；
- sha256 与缓存二进制文件实际哈希一致；
- 平台清单从 dist-info WHEEL/METADATA 推导平台标签/条件依赖标记；
- check-deps-lock.sh --write-hashes / --verify-hashes 离线闭环与哈希不匹配失败。
不执行网络访问、pip install/upgrade/download。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

try:
    from packaging.markers import Marker
except ImportError:  # pragma: no cover
    Marker = None

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
GENERATOR_SCRIPT = ROOT / "scripts" / "ci" / "generate-requirements-hashes.py"
CHECK_SCRIPT = ROOT / "scripts" / "ci" / "check-deps-lock.sh"
HASHES_MANIFEST = ROOT / "requirements.hashes.json"
PLATFORM_MANIFEST = ROOT / "requirements.platform.json"
MARKERS_MANIFEST = ROOT / "requirements.markers.json"


def _dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name.strip()).lower()


def _build_wheel(
    path: Path,
    name: str,
    version: str,
    tag: str = "py3-none-any",
    metadata_extra: str = "",
    payload: bytes | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    dist = _dist_name(name)
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{metadata_extra}"
    pure = tag.endswith("-none-any")
    wheel = (
        "Wheel-Version: 1.0\n"
        "Generator: fixture\n"
        f"Root-Is-Purelib: {'true' if pure else 'false'}\n"
        f"Tag: {tag}\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(f"{dist}-{version}.dist-info/METADATA", metadata)
        archive.writestr(f"{dist}-{version}.dist-info/WHEEL", wheel)
        archive.writestr(f"{dist}-{version}.dist-info/RECORD", "")
        if payload is not None:
            archive.writestr("payload.txt", payload)
    return path


def _run_generator(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GENERATOR_SCRIPT), *(str(arg) for arg in args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _load_generator_module():
    spec = importlib.util.spec_from_file_location("generate_requirements_hashes_test", GENERATOR_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_site_package(
    site: Path,
    name: str,
    version: str,
    tag: str,
    requires_dist: list[str] | None = None,
    requires_python: str | None = ">=3.9",
) -> None:
    dist_info = site / f"{_dist_name(name)}-{version}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
    ]
    if requires_python:
        lines.append(f"Requires-Python: {requires_python}")
    lines.extend(f"Requires-Dist: {requirement}" for requirement in requires_dist or [])
    (dist_info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    pure = tag.endswith("-none-any")
    wheel = (
        "Wheel-Version: 1.0\n"
        "Generator: fixture\n"
        f"Root-Is-Purelib: {'true' if pure else 'false'}\n"
        f"Tag: {tag}\n"
    )
    (dist_info / "WHEEL").write_text(wheel, encoding="utf-8")


def test_generator_output_is_deterministic_and_hash_matches_cache_artifact(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("fixture-pkg==1.0\nother-pkg==2.0\n", encoding="utf-8")
    cache = tmp_path / "cache"
    body = _build_wheel(
        cache / "http-v2" / "a" / "b" / "fixture.body",
        "Fixture.Pkg",
        "1.0",
        tag="py3-none-any",
    )
    # 相同二进制重复缓存条目应去重；无关版本与损坏 body 应被忽略。
    duplicate = cache / "http-v2" / "c" / "d" / "duplicate.body"
    duplicate.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(body, duplicate)
    _build_wheel(cache / "http-v2" / "e" / "wrong-version.body", "Fixture.Pkg", "9.9")
    (cache / "http-v2" / "e" / "garbage.body").write_bytes(b"not a wheel")
    (cache / "http-v2" / "e" / "notes.txt").write_text("ignored suffix\n", encoding="utf-8")

    out_one = tmp_path / "hashes-1.json"
    out_two = tmp_path / "hashes-2.json"
    first = _run_generator("--lock", lock, "--cache-dir", cache, "--output", out_one)
    assert first.returncode == 0, first.stdout + first.stderr
    second = _run_generator("--lock", lock, "--cache-dir", cache, "--output", out_two)
    assert second.returncode == 0, second.stdout + second.stderr

    assert out_one.read_bytes() == out_two.read_bytes()
    text = out_one.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    expected_sha256 = hashlib.sha256(body.read_bytes()).hexdigest()
    assert data["schema_version"] == 2
    assert data["lockfile"] == "requirements.lock"
    assert set(data["generated_on"]) == {"implementation", "platform", "python_version"}
    assert list(data["artifacts"]) == ["fixture-pkg==1.0"]
    assert data["artifacts"]["fixture-pkg==1.0"] == {
        "filename": "fixture_pkg-1.0-py3-none-any.whl",
        "sha256": expected_sha256,
        "source": "pip-cache",
    }
    assert data["unhashed"] == ["other-pkg==2.0"]
    primary_env = data["primary_environment"]
    assert data["supported_environments"] == [primary_env]
    assert set(data["environments"]) == {primary_env}
    assert data["environments"][primary_env]["artifacts"] == data["artifacts"]
    assert data["environments"][primary_env]["unhashed"] == ["other-pkg==2.0"]
    assert data["coverage"] == {
        "hashed_pins": 1,
        "total_pins": 2,
        "unhashed_pins": 1,
    }
    assert data["blocked_environments"] == {}
    assert data["environments"][primary_env]["pins"] == {
        "fixture-pkg": "1.0",
        "other-pkg": "2.0",
    }
    assert str(cache) not in text
    assert "wrote" in first.stdout and "hashed 1/2" in first.stdout


def test_generator_parses_wheel_metadata_and_rejects_non_wheels(tmp_path):
    module = _load_generator_module()
    wheel = _build_wheel(
        tmp_path / "fixture.whl",
        "Fixture.Pkg",
        "2.5.0",
        tag="cp312-cp312-manylinux_2_17_x86_64",
    )
    parsed = module._parse_wheel_metadata(wheel)
    assert parsed == (
        "fixture-pkg",
        "2.5.0",
        ["cp312-cp312-manylinux_2_17_x86_64"],
        "fixture_pkg-2.5.0-cp312-cp312-manylinux_2_17_x86_64.whl",
    )
    broken = tmp_path / "broken.body"
    broken.write_bytes(b"not a zip")
    assert module._parse_wheel_metadata(broken) is None
    empty_zip = tmp_path / "empty.whl"
    with zipfile.ZipFile(empty_zip, "w") as archive:
        archive.writestr("hello.txt", "world")
    assert module._parse_wheel_metadata(empty_zip) is None


def test_platform_manifest_generation_is_deterministic_and_marks_conditions(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("fixture-pkg==1.0\npure-pkg==2.0\n", encoding="utf-8")
    site = tmp_path / "site-packages"
    _write_site_package(
        site,
        "Fixture.Pkg",
        "1.0",
        "cp312-cp312-manylinux_2_17_x86_64",
        requires_dist=[
            'tomli; python_version < "3.11"',
            'tzdata; sys_platform == "win32"',
            'extra-dep; extra == "dev"',
        ],
        requires_python=">=3.9",
    )
    _write_site_package(
        site,
        "pure-pkg",
        "2.0",
        "py3-none-any",
        requires_dist=['colorama; sys_platform == "win32"'],
        requires_python=">=3.10",
    )
    out_one = tmp_path / "platform-1.json"
    out_two = tmp_path / "platform-2.json"
    for output in (out_one, out_two):
        result = _run_generator(
            "--lock", lock, "--platform-output", output, "--site-packages", site
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert out_one.read_bytes() == out_two.read_bytes()
    text = out_one.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["lockfile"] == "requirements.lock"
    assert data["lock_platform_neutral"] is True
    assert set(data["environment_markers"]) == {"darwin", "linux", "win32"}
    assert data["environment_markers"]["linux"]["supported"] is (sys.platform == "linux")
    packages = data["packages"]
    assert list(packages) == ["fixture-pkg==1.0", "pure-pkg==2.0"]
    native = packages["fixture-pkg==1.0"]
    assert native["environment"] == "linux"
    assert native["pure_python"] is False
    assert native["platform_tags"] == ["manylinux_2_17_x86_64"]
    assert native["requires_python"] == ">=3.9"
    assert native["conditional_requirements"] == [
        {"marker": 'python_version < "3.11"', "requirement": "tomli"},
        {"marker": 'sys_platform == "win32"', "requirement": "tzdata"},
    ]
    requirements = [item["requirement"] for item in native["conditional_requirements"]]
    assert "extra-dep" not in requirements
    assert "tzdata" in requirements and "tomli" in requirements
    pure = packages["pure-pkg==2.0"]
    assert pure["environment"] == "any"
    assert pure["pure_python"] is True
    assert pure["platform_tags"] == ["any"]
    assert pure["conditional_requirements"] == [
        {"marker": 'sys_platform == "win32"', "requirement": "colorama"}
    ]
    assert str(site) not in text


def test_platform_manifest_generation_fails_when_pin_metadata_missing(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("missing-pkg==1.0\n", encoding="utf-8")
    site = tmp_path / "site-packages"
    site.mkdir()
    result = _run_generator(
        "--lock", lock, "--platform-output", tmp_path / "platform.json", "--site-packages", site
    )
    assert result.returncode != 0
    assert "site-packages 缺少已锁定包元数据" in result.stderr


def _copy_check_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in (
        "requirements.txt",
        "requirements-dev.txt",
        "requirements.lock",
        "web/package.json",
        "web/package-lock.json",
    ):
        src = ROOT / rel
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return root


def _run_check(root: Path, args: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["CHECK_DEPS_ROOT"] = str(root)
    env["CHECK_DEPS_PYTHON"] = sys.executable
    return subprocess.run(
        ["bash", str(CHECK_SCRIPT), *(args or [])],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_script_write_hashes_and_verify_hashes_roundtrip(tmp_path):
    root = _copy_check_fixture(tmp_path)
    pin_lines = [
        line.strip()
        for line in (root / "requirements.lock").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    total = len(pin_lines)
    cache = tmp_path / "cache"
    first_pin = pin_lines[0]
    first_name, first_version = first_pin.split("==", 1)
    first_artifact = _build_wheel(
        cache / "http-v2" / "a" / "b" / "fixture-0.body",
        first_name,
        first_version,
        tag="py3-none-any",
    )
    for index, lock_pin in enumerate(pin_lines[1:], 1):
        pin_name, pin_version = lock_pin.split("==", 1)
        _build_wheel(
            cache / "http-v2" / "a" / "b" / f"fixture-{index}.body",
            pin_name,
            pin_version,
            tag="py3-none-any",
        )
    generated = _run_check(root, ["--write-hashes", str(cache)])
    assert generated.returncode == 0, generated.stdout + generated.stderr
    assert f"hashed {total}/{total}" in generated.stdout
    assert (root / "requirements.platform.json").is_file()
    assert (root / "requirements.markers.json").is_file()

    check_only = _run_check(root)
    assert check_only.returncode == 0, check_only.stdout + check_only.stderr
    assert (
        f"requirements.hashes.json: hashed {total}/{total} pinned packages; unhashed=0"
        in check_only.stdout
    )
    assert f"requirements.markers.json: {total} package markers; coverage {total}/{total} pins" in (
        check_only.stdout
    )

    verified = _run_check(root, ["--verify-hashes", str(cache)])
    assert verified.returncode == 0, verified.stdout + verified.stderr
    assert "hash verification against cache passed" in verified.stdout

    # 缓存中出现同 pin 的跨平台额外 wheel 不应破坏 primary 清单的 --verify-hashes。
    _build_wheel(
        cache / "http-v2" / "a" / "b" / "cross-platform.body",
        first_name,
        first_version,
        tag="cp312-cp312-macosx_11_0_arm64",
    )
    verified_with_cross = _run_check(root, ["--verify-hashes", str(cache)])
    assert verified_with_cross.returncode == 0, (
        verified_with_cross.stdout + verified_with_cross.stderr
    )
    assert "hash verification against cache passed" in verified_with_cross.stdout

    # 同包同版本但二进制内容变化 -> sha256 变化，verify 必须失败。
    _build_wheel(first_artifact, first_name, first_version, tag="py3-none-any", payload=b"changed")
    mismatch = _run_check(root, ["--verify-hashes", str(cache)])
    assert mismatch.returncode != 0
    assert "哈希与缓存制品不匹配" in mismatch.stderr


def test_generator_emits_deterministic_markers_and_normalizes_aliases(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("native-pkg==1.0\npure-pkg==2.0\n", encoding="utf-8")
    site = tmp_path / "site-packages"
    _write_site_package(
        site,
        "native-pkg",
        "1.0",
        "cp312-cp312-manylinux_2_17_x86_64",
        requires_dist=['cffi; platform_python_implementation != "PyPy"'],
    )
    _write_site_package(
        site,
        "pure-pkg",
        "2.0",
        "py3-none-any",
        requires_dist=['colorama; sys_platform == "win32"'],
    )
    platform_out = tmp_path / "platform.json"
    markers_one = tmp_path / "markers-1.json"
    markers_two = tmp_path / "markers-2.json"
    for markers_out in (markers_one, markers_two):
        result = _run_generator(
            "--lock",
            lock,
            "--platform-output",
            platform_out,
            "--markers-output",
            markers_out,
            "--site-packages",
            site,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert markers_one.read_bytes() == markers_two.read_bytes()
    text = markers_one.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    platform_data = json.loads(platform_out.read_text(encoding="utf-8"))
    assert platform_data["supported_environments"] == [
        f"cp{sys.version_info.major}{sys.version_info.minor}-{sys.platform}-{platform.machine()}"
    ]
    assert platform_data["platform_specific_packages"] == ["native-pkg==1.0"]
    assert set(platform_data["unsupported_platforms_reason"]) == {
        env for env in ("darwin", "linux", "win32") if env != sys.platform
    }
    packages = data["packages"]
    python_version = f"{sys.version_info.major}.{sys.version_info.minor}"
    pure_marker = f'python_version == "{python_version}"'
    platform_marker = (
        f'sys_platform == "{sys.platform}" and platform_machine == "{platform.machine()}" '
        f'and python_version == "{python_version}"'
    )
    assert packages["native-pkg==1.0"]["marker"] == platform_marker
    assert packages["pure-pkg==2.0"]["marker"] == pure_marker
    assert packages["native-pkg==1.0"]["conditional_requirements"] == [
        {
            "marker": 'implementation_name != "pypy"',
            "requirement": "cffi",
        }
    ]
    module = _load_generator_module()
    assert module.normalize_environment_marker("platform_python_implementation != 'PyPy'") == (
        "implementation_name != 'pypy'"
    )
    for expression in (pure_marker, platform_marker, 'implementation_name != "pypy"'):
        if Marker is not None:
            Marker(expression)
        else:
            assert expression


def test_committed_platform_and_markers_are_idempotent_with_generator(tmp_path):
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sys.version_info[:2] != (3, 12)
    ):
        pytest.skip("supported matrix artifacts are generated on cp312-linux-x86_64")
    findings = []
    for index in (1, 2):
        platform_out = tmp_path / f"platform-{index}.json"
        markers_out = tmp_path / f"markers-{index}.json"
        result = _run_generator(
            "--lock",
            ROOT / "requirements.lock",
            "--platform-output",
            platform_out,
            "--markers-output",
            markers_out,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        findings.append((platform_out.read_bytes(), markers_out.read_bytes()))
    assert findings[0] == findings[1], "generator output must be deterministic/idempotent"
    assert findings[0][0] == PLATFORM_MANIFEST.read_bytes()
    assert findings[0][1] == MARKERS_MANIFEST.read_bytes()


def test_committed_manifests_contain_no_secrets_or_absolute_cache_paths():
    for path in (HASHES_MANIFEST, PLATFORM_MANIFEST, MARKERS_MANIFEST):
        text = path.read_text(encoding="utf-8").lower()
        for forbidden in ("http://", "https://", "/root/", "/opt/", "password", "secret", "token="):
            assert forbidden not in text, f"{path.name} contains forbidden string {forbidden!r}"


HASHED_LOCK = ROOT / "requirements.hashed.lock"


def test_generator_emits_hashed_lock_and_supports_multi_hash_deterministically(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("fixture-pkg==1.0\nother-pkg==2.0\n", encoding="utf-8")
    cache = tmp_path / "cache"
    first_body = _build_wheel(
        cache / "http-v2" / "a" / "b" / "fixture.body", "Fixture.Pkg", "1.0"
    )
    other_body = _build_wheel(
        cache / "http-v2" / "a" / "b" / "other.body", "Other.Pkg", "2.0"
    )
    hash_one = hashlib.sha256(first_body.read_bytes()).hexdigest()
    hash_two = hashlib.sha256(other_body.read_bytes()).hexdigest()
    hashed_one = tmp_path / "hashed-1.lock"
    hashed_two = tmp_path / "hashed-2.lock"
    hashes_one = tmp_path / "hashes-1.json"
    hashes_two = tmp_path / "hashes-2.json"
    for hashes_out, hashed_out in ((hashes_one, hashed_one), (hashes_two, hashed_two)):
        result = _run_generator(
            "--lock",
            lock,
            "--cache-dir",
            cache,
            "--output",
            hashes_out,
            "--hashed-output",
            hashed_out,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "wrote" in result.stdout and "2 hashed pins" in result.stdout
    assert hashed_one.read_bytes() == hashed_two.read_bytes()
    text = hashed_one.read_text(encoding="utf-8")
    assert "supported platform cp" in text
    assert "pip install --require-hashes -r requirements.hashed.lock" in text
    assert "fixture-pkg==1.0 \\\n    --hash=sha256:" + hash_one in text
    assert "other-pkg==2.0 \\\n    --hash=sha256:" + hash_two in text
    assert str(cache) not in text

    # 多哈希列表（向后兼容字符串，同时支持未来多制品哈希）：排序唯一且逐字节确定性。
    a_hash = "a" * 64
    b_hash = "b" * 64
    multi_hashes = tmp_path / "multi-hashes.json"
    multi_hashes.write_text(
        json.dumps(
            {
                "artifacts": {
                    "fixture-pkg==1.0": {
                        "filename": "fixture_pkg-1.0-py3-none-any.whl",
                        "sha256": [b_hash, a_hash, b_hash],
                        "source": "pip-cache",
                    },
                    "other-pkg==2.0": {
                        "filename": "other_pkg-2.0-py3-none-any.whl",
                        "sha256": hash_two,
                        "source": "pip-cache",
                    },
                },
                "generated_on": {
                    "implementation": "CPython",
                    "platform": sys.platform,
                    "python_version": platform.python_version(),
                },
                "lockfile": "requirements.lock",
                "schema_version": 1,
                "unhashed": [],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    multi_one = tmp_path / "multi-1.lock"
    multi_two = tmp_path / "multi-2.lock"
    for output in (multi_one, multi_two):
        result = _run_generator(
            "--lock",
            lock,
            "--hashes-input",
            multi_hashes,
            "--hashed-output",
            output,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert multi_one.read_bytes() == multi_two.read_bytes()
    multi_text = multi_one.read_text(encoding="utf-8")
    expected_block = (
        "fixture-pkg==1.0 \\\n"
        f"    --hash=sha256:{a_hash} \\\n"
        f"    --hash=sha256:{b_hash}\n"
    )
    assert expected_block in multi_text
    assert multi_text.index(a_hash) < multi_text.index(b_hash)


def test_committed_hashed_lock_is_idempotent_with_generator_without_cache(tmp_path):
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sys.version_info[:2] != (3, 12)
    ):
        pytest.skip("supported matrix artifacts are generated on cp312-linux-x86_64")
    outputs = [tmp_path / f"hashed-{index}.lock" for index in (1, 2)]
    for output in outputs:
        result = _run_generator(
            "--lock",
            ROOT / "requirements.lock",
            "--hashes-input",
            HASHES_MANIFEST,
            "--hashed-output",
            output,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    assert outputs[0].read_bytes() == HASHED_LOCK.read_bytes()


def test_generator_rejects_hashed_lock_when_pin_unhashed(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("fixture-pkg==1.0\nother-pkg==2.0\n", encoding="utf-8")
    hashes = tmp_path / "hashes.json"
    hashes.write_text(
        json.dumps(
            {
                "artifacts": {
                    "fixture-pkg==1.0": {
                        "filename": "fixture_pkg-1.0-py3-none-any.whl",
                        "sha256": "a" * 64,
                        "source": "pip-cache",
                    }
                },
                "generated_on": {
                    "implementation": "CPython",
                    "platform": sys.platform,
                    "python_version": platform.python_version(),
                },
                "lockfile": "requirements.lock",
                "schema_version": 1,
                "unhashed": ["other-pkg==2.0"],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    output = tmp_path / "requirements.hashed.lock"
    result = _run_generator(
        "--lock", lock, "--hashes-input", hashes, "--hashed-output", output
    )
    assert result.returncode != 0
    assert "unhashed" in result.stderr
    assert not output.exists()


PLATFORM_GENERATOR_SCRIPT = ROOT / "scripts" / "ci" / "generate-platform-locks.py"


def _load_platform_generator_module():
    spec = importlib.util.spec_from_file_location(
        "generate_platform_locks_test", PLATFORM_GENERATOR_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pypi_file(filename: str, sha: str, packagetype: str = "bdist_wheel", yanked: bool = False):
    return {
        "filename": filename,
        "packagetype": packagetype,
        "yanked": yanked,
        "digests": {"sha256": sha},
    }


def test_platform_lock_wheel_selection_is_deterministic_and_prefers_compatible_tags():
    module = _load_platform_generator_module()
    a = "a" * 64
    b = "b" * 64
    c = "c" * 64
    d = "d" * 64
    e = "e" * 64
    linux_files = [
        _pypi_file("pkg-1.0-cp312-cp312-musllinux_1_2_aarch64.whl", a),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux_2_34_aarch64.whl", a),
        _pypi_file("pkg-1.0-cp312-cp312-linux_x86_64.whl", a),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux_2_17_aarch64.whl", b),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux2014_aarch64.whl", c),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux_2_28_aarch64.whl", d),
        _pypi_file("pkg-1.0-py3-none-any.whl", e),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux_2_28_aarch64.whl", a, yanked=True),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux_2_28_aarch64.tar.gz", a, packagetype="sdist"),
    ]
    selected = module.select_wheel(linux_files, "cp312-linux-aarch64")
    assert selected == {
        "filename": "pkg-1.0-cp312-cp312-manylinux_2_28_aarch64.whl",
        "sha256": d,
        "source": "pypi-json",
    }
    assert module.select_wheel(list(reversed(linux_files)), "cp312-linux-aarch64") == selected

    abi3_vs_pure = [
        _pypi_file("pkg-1.0-py3-none-any.whl", a),
        _pypi_file("pkg-1.0-cp311-abi3-manylinux_2_17_aarch64.whl", b),
    ]
    assert module.select_wheel(abi3_vs_pure, "cp312-linux-aarch64")["filename"] == (
        "pkg-1.0-cp311-abi3-manylinux_2_17_aarch64.whl"
    )
    exact_vs_abi3 = [
        _pypi_file("pkg-1.0-cp311-abi3-manylinux_2_17_aarch64.whl", b),
        _pypi_file("pkg-1.0-cp312-cp312-manylinux2014_aarch64.whl", c),
    ]
    assert module.select_wheel(exact_vs_abi3, "cp312-linux-aarch64")["filename"] == (
        "pkg-1.0-cp312-cp312-manylinux2014_aarch64.whl"
    )
    # Wrong ABI/arch/no compatible wheel fail closed.
    assert (
        module.select_wheel(
            [
                _pypi_file("pkg-1.0-cp311-cp311-manylinux_2_28_aarch64.whl", a),
                _pypi_file("pkg-1.0-cp312-cp312-musllinux_1_2_aarch64.whl", b),
            ],
            "cp312-linux-aarch64",
        )
        is None
    )

    mac_files = [
        _pypi_file("pkg-1.0-cp312-cp312-macosx_11_0_universal2.whl", a),
        _pypi_file("pkg-1.0-cp312-cp312-macosx_10_9_arm64.whl", b),
        _pypi_file("pkg-1.0-cp312-cp312-macosx_12_0_arm64.whl", c),
        _pypi_file("pkg-1.0-cp312-cp312-macosx_11_0_x86_64.whl", d),
        _pypi_file("pkg-1.0-cp311-abi3-macosx_11_0_arm64.whl", e),
    ]
    assert module.select_wheel(mac_files, "cp312-macosx_11_0_arm64")["filename"] == (
        "pkg-1.0-cp312-cp312-macosx_10_9_arm64.whl"
    )
    universal_only = [
        _pypi_file("pkg-1.0-cp312-cp312-macosx_11_0_universal2.whl", a),
        _pypi_file("pkg-1.0-cp312-cp312-macosx_11_0_x86_64.whl", b),
    ]
    assert module.select_wheel(universal_only, "cp312-macosx_11_0_arm64")["filename"] == (
        "pkg-1.0-cp312-cp312-macosx_11_0_universal2.whl"
    )
    win_files = [
        _pypi_file("pkg-1.0-cp312-cp312-win_amd64.whl", a),
        _pypi_file("pkg-1.0-cp311-abi3-win_amd64.whl", b),
        _pypi_file("pkg-1.0-py3-none-any.whl", c),
        _pypi_file("pkg-1.0-cp312-cp312-win_arm64.whl", d),
        _pypi_file("pkg-1.0-cp312-cp312-win32.whl", e),
    ]
    assert module.select_wheel(win_files, "cp312-win_amd64")["filename"] == (
        "pkg-1.0-cp312-cp312-win_amd64.whl"
    )
    assert module.select_wheel(
        [_pypi_file("pkg-1.0-cp311-abi3-win_amd64.whl", b)],
        "cp312-win_amd64",
    )["filename"] == "pkg-1.0-cp311-abi3-win_amd64.whl"
    assert (
        module.select_wheel(
            [
                _pypi_file("pkg-1.0-cp312-cp312-win_arm64.whl", d),
                _pypi_file("pkg-1.0-cp312-cp312-win32.whl", e),
            ],
            "cp312-win_amd64",
        )
        is None
    )
    try:
        module.select_wheel(mac_files, "win_amd64")
    except Exception as exc:  # noqa: BLE001 - assert fail-closed error type/message
        assert "unknown environment" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("bare target tag must not be selectable as environment")
    try:
        module.select_wheel(mac_files, "cp312-linux-riscv64")
    except Exception as exc:  # noqa: BLE001
        assert "unknown environment" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unknown environment must not be selectable")


def test_platform_lock_generator_offline_end_to_end_is_deterministic(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    lock = root / "requirements.lock"
    lock.write_text("alpha-pkg==1.0\nbeta-pkg==2.0\n", encoding="utf-8")
    site = tmp_path / "site-packages"
    _write_site_package(site, "alpha-pkg", "1.0", "py3-none-any", requires_python=">=3.9")
    _write_site_package(site, "beta-pkg", "2.0", "py3-none-any", requires_python=">=3.9")
    pip_cache = tmp_path / "pip-cache"
    _build_wheel(pip_cache / "a.body", "alpha-pkg", "1.0")
    _build_wheel(pip_cache / "b.body", "beta-pkg", "2.0")
    init_hashes = _run_generator(
        "--lock", lock, "--cache-dir", pip_cache, "--output", root / "requirements.hashes.json"
    )
    assert init_hashes.returncode == 0, init_hashes.stdout + init_hashes.stderr
    init_platform = _run_generator(
        "--lock",
        lock,
        "--platform-output",
        root / "requirements.platform.json",
        "--markers-output",
        root / "requirements.markers.json",
        "--site-packages",
        site,
    )
    assert init_platform.returncode == 0, init_platform.stdout + init_platform.stderr

    pypi_cache = tmp_path / "pypi-cache"
    alpha_path = pypi_cache / "pypi" / "alpha-pkg" / "1.0.json"
    beta_path = pypi_cache / "pypi" / "beta-pkg" / "2.0.json"
    alpha_path.parent.mkdir(parents=True, exist_ok=True)
    beta_path.parent.mkdir(parents=True, exist_ok=True)
    alpha_sha_arm = "1" * 64
    alpha_sha_mac = "2" * 64
    beta_sha = "3" * 64
    alpha_path.write_text(
        json.dumps(
            {
                "urls": [
                    _pypi_file("alpha_pkg-1.0-cp312-cp312-manylinux_2_28_aarch64.whl", alpha_sha_arm),
                    _pypi_file("alpha_pkg-1.0-cp312-cp312-macosx_11_0_arm64.whl", alpha_sha_mac),
                    _pypi_file("alpha_pkg-1.0-cp312-cp312-macosx_11_0_universal2.whl", "4" * 64),
                ]
            }
        ),
        encoding="utf-8",
    )
    beta_path.write_text(
        json.dumps({"urls": [_pypi_file("beta_pkg-2.0-py3-none-any.whl", beta_sha)]}),
        encoding="utf-8",
    )
    env_args = [
        sys.executable,
        str(PLATFORM_GENERATOR_SCRIPT),
        "--root",
        str(root),
        "--environments",
        "cp312-linux-aarch64,cp312-macosx_11_0_arm64",
        "--cache-dir",
        str(pypi_cache),
        "--offline",
    ]
    first = subprocess.run(env_args, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "environments=cp312-linux-aarch64,cp312-linux-x86_64,cp312-macosx_11_0_arm64" in first.stdout
    snapshots = {
        rel: (root / rel).read_bytes()
        for rel in (
            "requirements.hashes.json",
            "requirements.platform.json",
            "requirements.markers.json",
            "requirements.hashed.lock",
            "requirements.cp312-linux-aarch64.hashed.lock",
            "requirements.cp312-macosx_11_0_arm64.hashed.lock",
        )
    }
    second = subprocess.run(env_args, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    for rel, content in snapshots.items():
        assert (root / rel).read_bytes() == content, rel
    hashes = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    platform_data = json.loads((root / "requirements.platform.json").read_text(encoding="utf-8"))
    assert hashes["supported_environments"] == [
        "cp312-linux-aarch64",
        "cp312-linux-x86_64",
        "cp312-macosx_11_0_arm64",
    ]
    assert hashes["blocked_environments"] == {}
    assert hashes["environments"]["cp312-linux-aarch64"]["artifacts"]["alpha-pkg==1.0"]["sha256"] == alpha_sha_arm
    assert hashes["environments"]["cp312-macosx_11_0_arm64"]["artifacts"]["alpha-pkg==1.0"]["sha256"] == alpha_sha_mac
    assert hashes["environments"]["cp312-linux-aarch64"]["artifacts"]["beta-pkg==2.0"]["filename"] == "beta_pkg-2.0-py3-none-any.whl"
    assert platform_data["environments"]["cp312-linux-aarch64"]["packages"]["alpha-pkg==1.0"]["pure_python"] is False
    assert platform_data["environments"]["cp312-linux-aarch64"]["packages"]["beta-pkg==2.0"]["pure_python"] is True
    arm_lock = (root / "requirements.cp312-linux-aarch64.hashed.lock").read_text(encoding="utf-8")
    assert f"alpha-pkg==1.0 \\\n    --hash=sha256:{alpha_sha_arm}" in arm_lock
    assert f"beta-pkg==2.0 \\\n    --hash=sha256:{beta_sha}" in arm_lock
    mac_lock = (root / "requirements.cp312-macosx_11_0_arm64.hashed.lock").read_text(encoding="utf-8")
    assert f"alpha-pkg==1.0 \\\n    --hash=sha256:{alpha_sha_mac}" in mac_lock


def test_platform_lock_generator_fails_closed_offline_and_on_blockers(tmp_path):
    module = _load_platform_generator_module()
    lock = tmp_path / "requirements.lock"
    lock.write_text("alpha-pkg==1.0\n", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "requirements.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
    site = tmp_path / "site-packages"
    _write_site_package(site, "alpha-pkg", "1.0", "py3-none-any")
    pip_cache = tmp_path / "pip-cache"
    _build_wheel(pip_cache / "a.body", "alpha-pkg", "1.0")
    assert _run_generator(
        "--lock", root / "requirements.lock", "--cache-dir", pip_cache,
        "--output", root / "requirements.hashes.json"
    ).returncode == 0
    assert _run_generator(
        "--lock", root / "requirements.lock", "--platform-output",
        root / "requirements.platform.json", "--markers-output",
        root / "requirements.markers.json", "--site-packages", site
    ).returncode == 0

    missing_cache = subprocess.run(
        [
            sys.executable,
            str(PLATFORM_GENERATOR_SCRIPT),
            "--root",
            str(root),
            "--environments",
            "cp312-linux-aarch64",
            "--cache-dir",
            str(tmp_path / "empty-cache"),
            "--offline",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_cache.returncode == 2
    assert "offline cache miss" in missing_cache.stderr

    hashes_before = (root / "requirements.hashes.json").read_bytes()
    pypi_cache = tmp_path / "pypi-cache"
    alpha_path = pypi_cache / "pypi" / "alpha-pkg" / "1.0.json"
    alpha_path.parent.mkdir(parents=True, exist_ok=True)
    alpha_path.write_text(
        json.dumps(
            {"urls": [_pypi_file("alpha_pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl", "a" * 64)]}
        ),
        encoding="utf-8",
    )
    blocked = subprocess.run(
        [
            sys.executable,
            str(PLATFORM_GENERATOR_SCRIPT),
            "--root",
            str(root),
            "--environments",
            "cp312-linux-aarch64",
            "--cache-dir",
            str(pypi_cache),
            "--offline",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert blocked.returncode == 1
    assert "no compatible wheel" in blocked.stderr
    assert "alpha-pkg==1.0" in blocked.stderr
    assert (root / "requirements.hashes.json").read_bytes() == hashes_before
    assert not (root / "requirements.cp312-linux-aarch64.hashed.lock").exists()

    selected_blocked = subprocess.run(
        [
            sys.executable,
            str(PLATFORM_GENERATOR_SCRIPT),
            "--root",
            str(root),
            "--environments",
            "win_amd64",
            "--offline",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert selected_blocked.returncode == 2
    assert "unsupported/blocked environment" in selected_blocked.stderr
    assert module.PRIMARY_ENVIRONMENT == "cp312-linux-x86_64"


def test_platform_lock_generator_supports_windows_marker_pin_set_and_overrides(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    lock = root / "requirements.lock"
    lock.write_text("alpha-pkg==1.0\nuvloop==0.23.0\n", encoding="utf-8")
    site = tmp_path / "site-packages"
    _write_site_package(site, "alpha-pkg", "1.0", "py3-none-any", requires_python=">=3.9")
    _write_site_package(
        site,
        "uvloop",
        "0.23.0",
        "cp312-cp312-manylinux_2_17_x86_64",
        requires_python=">=3.8.1",
    )
    pip_cache = tmp_path / "pip-cache"
    _build_wheel(pip_cache / "alpha.body", "alpha-pkg", "1.0")
    _build_wheel(pip_cache / "uvloop.body", "uvloop", "0.23.0", tag="cp312-cp312-manylinux_2_17_x86_64")
    assert _run_generator(
        "--lock",
        lock,
        "--cache-dir",
        pip_cache,
        "--output",
        root / "requirements.hashes.json",
    ).returncode == 0
    assert _run_generator(
        "--lock",
        lock,
        "--platform-output",
        root / "requirements.platform.json",
        "--markers-output",
        root / "requirements.markers.json",
        "--site-packages",
        site,
    ).returncode == 0
    pypi_cache = tmp_path / "pypi-cache"
    alpha_json = pypi_cache / "pypi" / "alpha-pkg" / "1.0.json"
    colorama_json = pypi_cache / "pypi" / "colorama" / "0.4.6.json"
    tzdata_json = pypi_cache / "pypi" / "tzdata" / "2026.6.json"
    for path in (alpha_json, colorama_json, tzdata_json):
        path.parent.mkdir(parents=True, exist_ok=True)
    alpha_sha = "a" * 64
    colorama_sha = "b" * 64
    tzdata_sha = "c" * 64
    alpha_json.write_text(
        json.dumps(
            {
                "info": {"name": "alpha-pkg", "version": "1.0", "requires_python": ">=3.9"},
                "urls": [
                    _pypi_file(
                        "alpha_pkg-1.0-cp312-cp312-win_amd64.whl", alpha_sha
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    colorama_json.write_text(
        json.dumps(
            {
                "info": {
                    "name": "colorama",
                    "version": "0.4.6",
                    "requires_python": ">=2.7",
                    "requires_dist": None,
                },
                "urls": [_pypi_file("colorama-0.4.6-py2.py3-none-any.whl", colorama_sha)],
            }
        ),
        encoding="utf-8",
    )
    tzdata_json.write_text(
        json.dumps(
            {
                "info": {
                    "name": "tzdata",
                    "version": "2026.6",
                    "requires_python": ">=2",
                    "requires_dist": None,
                },
                "urls": [_pypi_file("tzdata-2026.6-py2.py3-none-any.whl", tzdata_sha)],
            }
        ),
        encoding="utf-8",
    )
    args = [
        sys.executable,
        str(PLATFORM_GENERATOR_SCRIPT),
        "--root",
        str(root),
        "--environments",
        "cp312-win_amd64",
        "--cache-dir",
        str(pypi_cache),
        "--offline",
    ]
    first = subprocess.run(args, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "environments=cp312-linux-x86_64,cp312-win_amd64" in first.stdout
    snapshot = {
        rel: (root / rel).read_bytes()
        for rel in (
            "requirements.hashes.json",
            "requirements.platform.json",
            "requirements.markers.json",
            "requirements.hashed.lock",
            "requirements.cp312-win_amd64.hashed.lock",
        )
    }
    second = subprocess.run(args, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    for rel, content in snapshot.items():
        assert (root / rel).read_bytes() == content, rel
    hashes = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    platform_data = json.loads((root / "requirements.platform.json").read_text(encoding="utf-8"))
    markers = json.loads((root / "requirements.markers.json").read_text(encoding="utf-8"))
    win_hashes = hashes["environments"]["cp312-win_amd64"]
    assert win_hashes["pins"] == {
        "alpha-pkg": "1.0",
        "colorama": "0.4.6",
        "tzdata": "2026.6",
    }
    assert "uvloop" not in win_hashes["pins"]
    assert win_hashes["artifacts"]["alpha-pkg==1.0"] == {
        "filename": "alpha_pkg-1.0-cp312-cp312-win_amd64.whl",
        "sha256": alpha_sha,
        "source": "pypi-json",
    }
    assert win_hashes["coverage"] == {
        "hashed_pins": 3,
        "total_pins": 3,
        "unhashed_pins": 0,
    }
    win_platform = platform_data["environments"]["cp312-win_amd64"]
    assert win_platform["pins"] == win_hashes["pins"]
    assert win_platform["platform"] == "win32"
    assert win_platform["platform_specific_packages"] == ["alpha-pkg==1.0"]
    assert platform_data["environment_markers"]["win32"]["supported"] is True
    assert platform_data["blocked_environments"] == {}
    assert markers["environments"]["cp312-win_amd64"]["pins"] == win_hashes["pins"]
    win_lock = (root / "requirements.cp312-win_amd64.hashed.lock").read_text(encoding="utf-8")
    assert "uvloop==" not in win_lock
    assert "alpha-pkg==1.0" in win_lock
    assert "colorama==0.4.6" in win_lock
    assert "tzdata==2026.6" in win_lock
    assert "# Environment pin set differs from requirements.lock: +colorama,tzdata -uvloop" in win_lock

    # Explicit --env-pins-file overrides derived per-env pins (no colorama/tzdata needed).
    override = tmp_path / "env-pins.json"
    override.write_text(
        json.dumps({"cp312-win_amd64": {"alpha-pkg": "1.0"}}),
        encoding="utf-8",
    )
    overridden = subprocess.run(
        [*args, "--env-pins-file", str(override)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert overridden.returncode == 0, overridden.stdout + overridden.stderr
    hashes = json.loads((root / "requirements.hashes.json").read_text(encoding="utf-8"))
    assert hashes["environments"]["cp312-win_amd64"]["pins"] == {"alpha-pkg": "1.0"}
    assert set(hashes["environments"]["cp312-win_amd64"]["artifacts"]) == {"alpha-pkg==1.0"}
    overridden_lock = (root / "requirements.cp312-win_amd64.hashed.lock").read_text(
        encoding="utf-8"
    )
    assert "colorama==" not in overridden_lock
    assert "tzdata==" not in overridden_lock
