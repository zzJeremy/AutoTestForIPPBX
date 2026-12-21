# -*- coding: utf-8 -*-
"""Offline tests for scripts/ci/probe-platform-wheelhouse.py.

No network access: tag compatibility and report logic are tested directly with fake
metadata/fetchers, and CLI tests use --offline with temporary metadata cache fixtures.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PROBE_SCRIPT = ROOT / "scripts" / "ci" / "probe-platform-wheelhouse.py"


def _load_probe():
    spec = importlib.util.spec_from_file_location("probe_platform_wheelhouse_test", PROBE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load_probe()


def _wheel(name: str, version: str, tags: str) -> str:
    return f"{name}-{version}-{tags}.whl"


def _payload(
    name: str,
    version: str,
    files: list[str],
    requires_python: str | None = ">=3.10",
) -> dict:
    return {
        "info": {
            "name": name,
            "version": version,
            "requires_python": requires_python,
        },
        "urls": [
            {
                "filename": filename,
                "packagetype": "bdist_wheel" if filename.endswith(".whl") else "sdist",
            }
            for filename in files
        ],
    }


def _write_lock(path: Path, pins: list[str]) -> None:
    path.write_text("\n".join(pins) + "\n", encoding="utf-8")


def _write_platform_manifest(path: Path, platform_specific: list[str]) -> None:
    path.write_text(
        json.dumps({"platform_specific_packages": platform_specific}, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_env_platform_manifest(
    path: Path,
    platform_specific: list[str],
    environments: dict,
) -> None:
    path.write_text(
        json.dumps(
            {
                "environments": environments,
                "platform_specific_packages": platform_specific,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_cache(cache: Path, name: str, version: str, payload: dict | None) -> None:
    target = cache / "pypi" / name / f"{version}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    if payload is None:
        target.write_text(json.dumps({"__probe_status__": "not_found"}) + "\n", encoding="utf-8")
    else:
        target.write_text(json.dumps(payload) + "\n", encoding="utf-8")


# --- tag compatibility -----------------------------------------------------


@pytest.mark.parametrize(
    ("python_tag", "abi_tag", "expected"),
    [
        ("cp312", "cp312", True),
        ("cp312", "none", True),
        ("py3", "none", True),
        ("py312", "none", True),
        ("py2", "none", False),
        ("cp311", "abi3", True),
        ("cp38", "abi3", True),
        ("cp313", "abi3", False),
        ("cp313", "cp313", False),
        ("cp311", "cp311", False),
        ("pp312", "pypy312_pp80", False),
    ],
)
def test_python_abi_compatibility_for_cp312(python_tag, abi_tag, expected):
    for tag in python_tag.split("."):
        assert probe.python_abi_compatible(tag, abi_tag, "3.12") is expected


def test_wheel_compatibility_windows_and_pure_python():
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-win_amd64"), "win_amd64", "3.12"
    )
    assert not probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-win_arm64"), "win_amd64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp39-abi3-win_amd64"), "win_amd64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "py3-none-any"), "win_amd64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "py2.py3-none-any"), "macosx_11_0_arm64", "3.12"
    )
    assert probe.wheel_is_pure_python(
        _wheel("pkg", "1.0", "py3-none-any"), "macosx_11_0_arm64", "3.12"
    )
    assert not probe.wheel_is_pure_python(
        _wheel("pkg", "1.0", "py3-none-win_amd64"), "win_amd64", "3.12"
    )
    assert probe.wheel_is_pure_python(
        _wheel("pkg", "1.0", "py3-none-any"), "macosx_11_0_arm64", "3.13"
    )


def test_wheel_compatibility_macos_universal2_and_deployment_target():
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_11_0_arm64"), "macosx_11_0_arm64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_10_13_universal2"), "macosx_11_0_arm64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "py3-none-macosx_10_9_universal2"), "macosx_11_0_arm64", "3.12"
    )
    assert not probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_12_0_arm64"), "macosx_11_0_arm64", "3.12"
    )
    assert not probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_11_0_arm64"), "macosx_10_15_arm64", "3.12"
    )
    assert not probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_11_0_arm64"), "macosx_10_15_x86_64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_10_13_universal2"), "macosx_10_15_x86_64", "3.12"
    )
    assert probe.wheel_is_compatible(
        _wheel("pkg", "1.0", "cp312-cp312-macosx_10_13_x86_64"), "macosx_10_15_x86_64", "3.12"
    )


def test_wheel_compatibility_linux_manylinux_glibc_and_arch():
    manylinux_28 = _wheel(
        "pkg", "1.0", "cp312-cp312-manylinux_2_28_aarch64.manylinux2014_aarch64"
    )
    assert probe.wheel_is_compatible(manylinux_28, "linux_aarch64", "3.12")
    assert probe.wheel_is_compatible(manylinux_28, "manylinux_2_28_aarch64", "3.12")
    assert probe.wheel_is_compatible(manylinux_28, "manylinux_2_31_aarch64", "3.12")
    assert probe.wheel_is_compatible(manylinux_28, "manylinux_2_17_aarch64", "3.12")
    assert not probe.wheel_is_compatible(manylinux_28, "linux_x86_64", "3.12")
    assert not probe.wheel_is_compatible(manylinux_28, "win_amd64", "3.12")

    newer = _wheel("pkg", "1.0", "cp312-cp312-manylinux_2_34_aarch64")
    assert not probe.wheel_is_compatible(newer, "manylinux_2_28_aarch64", "3.12")
    assert probe.wheel_is_compatible(newer, "manylinux_2_34_aarch64", "3.12")
    assert probe.wheel_is_compatible(newer, "linux_aarch64", "3.12")

    legacy = _wheel("pkg", "1.0", "cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64")
    assert probe.wheel_is_compatible(legacy, "manylinux_2_28_aarch64", "3.12")
    assert probe.wheel_is_compatible(legacy, "linux_aarch64", "3.12")

    musl = _wheel("pkg", "1.0", "cp312-cp312-musllinux_1_2_aarch64")
    assert not probe.wheel_is_compatible(musl, "manylinux_2_28_aarch64", "3.12")
    assert probe.wheel_is_compatible(musl, "musllinux_1_2_aarch64", "3.12")
    assert not probe.wheel_is_compatible(musl, "musllinux_1_1_aarch64", "3.12")


@pytest.mark.parametrize(
    ("specifier", "expected"),
    [
        (None, True),
        ("", True),
        (">=3.10", True),
        (">= 3.10", True),
        (">=3.13", False),
        (">=3.9,<3.13", True),
        (">=3.12,<3.13", True),
        (">=3.12,<3.12", False),
        ("~=3.10", True),
        ("~=3.13", False),
        ("==3.12.*", True),
        ("==3.11.*", False),
        ("!=3.12.*", False),
        ("!=3.11.*", True),
        ("not-a-specifier", False),
    ],
)
def test_python_satisfies(specifier, expected):
    assert probe.python_satisfies("3.12", specifier) is expected


@pytest.mark.parametrize(
    "target",
    [
        "win_amd64",
        "win32",
        "win_arm64",
        "macosx_11_0_arm64",
        "macosx_10_15_x86_64",
        "linux_aarch64",
        "linux_x86_64",
        "manylinux_2_28_aarch64",
        "manylinux2014_x86_64",
        "musllinux_1_2_aarch64",
    ],
)
def test_validate_target_accepts_known_tags(target):
    probe.validate_target(target)


@pytest.mark.parametrize("target", ["", "bogus", "win_x86", "linux_", "macosx_11_0"])
def test_validate_target_rejects_unknown_tags(target):
    with pytest.raises(probe.InvalidInputError):
        probe.validate_target(target)


# --- per-package analysis and reports --------------------------------------


def test_analyze_package_reports_compatible_wheels_and_pure_count():
    payload = _payload(
        "demo",
        "1.0",
        [
            _wheel("demo", "1.0", "cp312-cp312-win_amd64"),
            _wheel("demo", "1.0", "py3-none-any"),
            "demo-1.0.tar.gz",
        ],
    )
    result = probe.analyze_package("demo==1.0", payload, "win_amd64", "3.12", set())
    assert result["status"] == "wheel"
    assert result["pure_python"] is True
    assert result["compatible_wheels"] == [
        _wheel("demo", "1.0", "cp312-cp312-win_amd64"),
        _wheel("demo", "1.0", "py3-none-any"),
    ]
    assert result["sdist_available"] is True


def test_analyze_package_blockers_are_explicit_and_fail_closed():
    no_win_payload = _payload(
        "native",
        "2.0",
        [
            _wheel("native", "2.0", "cp312-cp312-manylinux_2_28_aarch64"),
            _wheel("native", "2.0", "cp312-cp312-macosx_11_0_arm64"),
            "native-2.0.tar.gz",
        ],
    )
    result = probe.analyze_package("native==2.0", no_win_payload, "win_amd64", "3.12", {"native==2.0"})
    assert result["status"] == "blocked"
    assert result["reason"] == "no_compatible_wheel"
    assert result["sdist_available"] is True
    assert result["platform_specific"] is True
    assert result["available_wheel_platforms"] == [
        "macosx_11_0_arm64",
        "manylinux_2_28_aarch64",
    ]

    sdist_only = _payload("native", "2.0", ["native-2.0.tar.gz"])
    result = probe.analyze_package("native==2.0", sdist_only, "win_amd64", "3.12", set())
    assert result["status"] == "blocked"
    assert result["reason"] == "only_sdist"
    assert result["sdist_available"] is True

    no_files = _payload("native", "2.0", [])
    assert probe.analyze_package("native==2.0", no_files, "win_amd64", "3.12", set())["reason"] == "no_files"

    future = _payload(
        "future", "3.0", [_wheel("future", "3.0", "cp312-cp312-win_amd64")], requires_python=">=3.13"
    )
    result = probe.analyze_package("future==3.0", future, "win_amd64", "3.12", set())
    assert result["status"] == "blocked"
    assert result["reason"] == "requires_python_mismatch"

    missing = probe.analyze_package("ghost==1.0", None, "win_amd64", "3.12", set())
    assert missing["status"] == "blocked"
    assert missing["reason"] == "metadata_missing"


def test_build_report_with_injected_fetcher_and_platform_specific_missing(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0", "native-pkg==2.0"])
    _write_platform_manifest(tmp_path / "requirements.platform.json", ["native-pkg==2.0"])
    payloads = {
        ("pure-pkg", "1.0"): _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")]),
        ("native-pkg", "2.0"): _payload(
            "native-pkg",
            "2.0",
            [_wheel("native_pkg", "2.0", "cp312-cp312-manylinux_2_28_aarch64")],
        ),
    }

    def fetcher(name: str, version: str):
        return payloads.get((name, version))

    report = probe.build_report(
        probe.parse_lock(lock),
        ["win_amd64", "macosx_11_0_arm64"],
        "3.12",
        lock,
        fetcher=fetcher,
    )
    assert report["all_supported"] is False
    assert report["platform_specific_source"] == "requirements.platform.json"
    win, mac = report["targets"]
    assert win["target"] == "win_amd64"
    assert win["supported"] is False
    assert win["wheel_available"] == 1
    assert win["missing"] == ["native-pkg==2.0"]
    assert win["platform_specific_missing"] == ["native-pkg==2.0"]
    assert win["pure_python_count"] == 1
    assert win["blockers"][0]["reason"] == "no_compatible_wheel"
    assert "fail closed" in win["recommended_action"]
    assert mac["supported"] is False
    assert mac["missing"] == ["native-pkg==2.0"]
    assert mac["blockers"][0]["reason"] == "no_compatible_wheel"


def test_build_report_uses_color_environment_pins_for_target_closure(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0", "uvloop==0.23.0"])
    _write_env_platform_manifest(
        tmp_path / "requirements.platform.json",
        ["uvloop==0.23.0"],
        {
            "cp312-win_amd64": {
                "machine": "amd64",
                "packages": {
                    "colorama==0.4.6": {},
                    "pure-pkg==1.0": {},
                },
                "pins": {"colorama": "0.4.6", "pure-pkg": "1.0"},
                "platform": "win32",
                "platform_specific_packages": [],
                "python_version": "3.12",
            }
        },
    )
    requested: list[tuple[str, str]] = []

    def fetcher(name: str, version: str):
        requested.append((name, version))
        if (name, version) == ("pure-pkg", "1.0"):
            return _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")])
        if (name, version) == ("colorama", "0.4.6"):
            return _payload("colorama", "0.4.6", [_wheel("colorama", "0.4.6", "py3-none-any")])
        if (name, version) == ("uvloop", "0.23.0"):
            return _payload(
                "uvloop",
                "0.23.0",
                [_wheel("uvloop", "0.23.0", "cp312-cp312-manylinux_2_17_x86_64")],
            )
        raise AssertionError(f"unexpected fetch: {name}=={version}")

    report = probe.build_report(
        probe.parse_lock(lock),
        ["win_amd64", "macosx_11_0_arm64"],
        "3.12",
        lock,
        fetcher=fetcher,
    )
    win, mac = report["targets"]
    assert requested == [
        ("colorama", "0.4.6"),
        ("pure-pkg", "1.0"),
        ("uvloop", "0.23.0"),
    ]
    assert win["supported"] is True
    assert win["total_pins"] == 2
    assert win["environment"] == "cp312-win_amd64"
    assert win["pin_source"] == "requirements.platform.json:environments.cp312-win_amd64"
    assert sorted(win["packages"]) == ["colorama==0.4.6", "pure-pkg==1.0"]
    assert "uvloop==0.23.0" not in win["packages"]
    assert mac["supported"] is False
    assert mac["environment"] is None
    assert mac["pin_source"] == "lockfile"
    assert mac["missing"] == ["uvloop==0.23.0"]
    assert report["all_supported"] is False


def test_build_report_missing_metadata_is_blocker_and_supported_true_for_pure(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0", "ghost-pkg==2.0"])

    def fetcher(name: str, version: str):
        if name == "pure-pkg":
            return _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")])
        raise probe.MetadataNotFound(name)

    report = probe.build_report(probe.parse_lock(lock), ["win_amd64"], "3.12", lock, fetcher=fetcher)
    target = report["targets"][0]
    assert target["supported"] is False
    assert target["blockers"][0]["reason"] == "metadata_missing"
    assert target["platform_specific_missing"] == []

    only_pure = probe.build_report(
        probe.parse_lock(lock),
        ["win_amd64"],
        "3.12",
        lock,
        fetcher=lambda name, version: _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")])
        if name == "pure-pkg"
        else _payload("ghost-pkg", "2.0", [_wheel("ghost_pkg", "2.0", "py3-none-any")]),
    )
    assert only_pure["all_supported"] is True
    assert "wheelhouse achievable" in only_pure["targets"][0]["recommended_action"]


# --- CLI / offline cache ----------------------------------------------------


def _run_probe(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PROBE_SCRIPT), *(str(arg) for arg in args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_offline_json_is_deterministic_and_exit_codes(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0", "native-pkg==2.0"])
    cache = tmp_path / "cache"
    _write_cache(
        cache,
        "pure-pkg",
        "1.0",
        _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")]),
    )
    _write_cache(
        cache,
        "native-pkg",
        "2.0",
        _payload(
            "native-pkg",
            "2.0",
            [
                _wheel("native_pkg", "2.0", "cp312-cp312-win_amd64"),
                _wheel("native_pkg", "2.0", "cp312-cp312-macosx_11_0_arm64"),
            ],
        ),
    )
    args = [
        "--probe",
        "--offline",
        "--lock",
        lock,
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64,macosx_11_0_arm64",
        "--python-version",
        "3.12",
        "--json",
    ]
    first = _run_probe(*args)
    second = _run_probe(*args)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout
    assert str(tmp_path) not in first.stdout
    report = json.loads(first.stdout)
    assert first.stdout == json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert report["all_supported"] is True
    assert [target["wheel_available"] for target in report["targets"]] == [2, 2]

    # human output still returns 0 on supported targets
    human = _run_probe(
        "--probe",
        "--offline",
        "--lock",
        lock,
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64",
    )
    assert human.returncode == 0, human.stderr
    assert "supported: yes" in human.stdout
    assert "target: win_amd64" in human.stdout


def test_cli_blockers_exit_1_and_missing_metadata_exit_1(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0", "native-pkg==2.0", "ghost-pkg==3.0"])
    cache = tmp_path / "cache"
    _write_cache(
        cache,
        "pure-pkg",
        "1.0",
        _payload("pure-pkg", "1.0", [_wheel("pure_pkg", "1.0", "py3-none-any")]),
    )
    _write_cache(
        cache,
        "native-pkg",
        "2.0",
        _payload("native-pkg", "2.0", [_wheel("native_pkg", "2.0", "cp312-cp312-manylinux_2_28_aarch64")]),
    )
    _write_cache(cache, "ghost-pkg", "3.0", None)
    result = _run_probe(
        "--probe",
        "--offline",
        "--lock",
        lock,
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64",
        "--json",
    )
    assert result.returncode == 1
    report = json.loads(result.stdout)
    target = report["targets"][0]
    assert target["missing"] == ["ghost-pkg==3.0", "native-pkg==2.0"]
    reasons = {blocker["pin"]: blocker["reason"] for blocker in target["blockers"]}
    assert reasons == {
        "ghost-pkg==3.0": "metadata_missing",
        "native-pkg==2.0": "no_compatible_wheel",
    }


def test_cli_count_errors_exit_2_and_invalid_input_exit_3(tmp_path):
    lock = tmp_path / "requirements.lock"
    _write_lock(lock, ["pure-pkg==1.0"])
    cache = tmp_path / "empty-cache"
    cache.mkdir()

    missing_cache = _run_probe(
        "--probe",
        "--offline",
        "--lock",
        lock,
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64",
    )
    assert missing_cache.returncode == 2
    assert "offline cache miss" in missing_cache.stderr

    corrupt = tmp_path / "corrupt-cache"
    bad = corrupt / "pypi" / "pure-pkg" / "1.0.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{not json\n", encoding="utf-8")
    corrupt_result = _run_probe(
        "--offline", "--lock", lock, "--cache-dir", corrupt, "--targets", "win_amd64"
    )
    assert corrupt_result.returncode == 2
    assert "invalid cached PyPI metadata" in corrupt_result.stderr

    missing_lock = _run_probe(
        "--offline",
        "--lock",
        tmp_path / "missing.lock",
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64",
    )
    assert missing_lock.returncode == 3
    assert "lock file not found" in missing_lock.stderr

    bad_target = _run_probe(
        "--offline", "--lock", lock, "--cache-dir", cache, "--targets", "not_a_platform"
    )
    assert bad_target.returncode == 3
    assert "unsupported target platform tag" in bad_target.stderr

    bad_python = _run_probe(
        "--offline",
        "--lock",
        lock,
        "--cache-dir",
        cache,
        "--targets",
        "win_amd64",
        "--python-version",
        "three",
    )
    assert bad_python.returncode == 3
    assert "invalid --python-version" in bad_python.stderr

    offline_without_cache = _run_probe(
        "--offline", "--lock", lock, "--targets", "win_amd64"
    )
    assert offline_without_cache.returncode == 3
    assert "--offline requires --cache-dir" in offline_without_cache.stderr

    unknown_arg = _run_probe("--does-not-exist")
    assert unknown_arg.returncode == 3

    bad_lock = tmp_path / "bad.lock"
    bad_lock.write_text("pure-pkg>=1.0\n", encoding="utf-8")
    bad_lock_result = _run_probe(
        "--offline", "--lock", bad_lock, "--cache-dir", cache, "--targets", "win_amd64"
    )
    assert bad_lock_result.returncode == 3
    assert "expected exact name==version pin" in bad_lock_result.stderr


def test_cli_help_exits_0():
    result = _run_probe("--help")
    assert result.returncode == 0
    assert "--targets" in result.stdout
    assert "--offline" in result.stdout


def test_fetch_offline_cache_never_calls_network(monkeypatch, tmp_path):
    def fail_urlopen(*args, **kwargs):
        raise AssertionError("offline mode must not touch the network")

    monkeypatch.setattr(probe.urllib.request, "urlopen", fail_urlopen)
    cache = tmp_path / "cache"
    payload = _payload("demo", "1.0", [_wheel("demo", "1.0", "py3-none-any")])
    _write_cache(cache, "demo", "1.0", payload)
    loaded = probe.fetch_pypi_json("demo", "1.0", timeout=1.0, cache_dir=cache, offline=True)
    assert loaded == payload

    _write_cache(cache, "ghost", "2.0", None)
    assert probe.fetch_pypi_json("ghost", "2.0", timeout=1.0, cache_dir=cache, offline=True) is None

    with pytest.raises(probe.ProbeError):
        probe.fetch_pypi_json("missing", "3.0", timeout=1.0, cache_dir=cache, offline=True)
