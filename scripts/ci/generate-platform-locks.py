#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate per-environment hashed locks and multi-environment manifests from PyPI JSON.

The platform-neutral ``requirements.lock`` keeps exact ``name==version`` pins.  This
script extends ``requirements.hashes.json`` / ``requirements.platform.json`` /
``requirements.markers.json`` (schema_version 2) with per-environment proofs for the
feasible supported environments and writes deterministic hashed lock files:

- ``requirements.hashed.lock`` (primary ``cp312-linux-x86_64``, existing pip-cache proof)
- ``requirements.cp312-linux-aarch64.hashed.lock``
- ``requirements.cp312-macosx_11_0_arm64.hashed.lock``
- ``requirements.cp312-win_amd64.hashed.lock`` (Windows x64 marker-aware pin set:
  ``uvloop`` excluded, ``colorama``/``tzdata`` included)

Each environment entry records its own ``pins`` mapping; Windows pins differ from
``requirements.lock`` because pip evaluates ``sys_platform``/``platform_system``/
``platform_machine`` markers per target platform.  ``--env-pins-file`` can supply
per-environment pins explicitly; otherwise ``ENVIRONMENT_PIN_RULES`` derives the
Windows closure from ``requirements.lock``.

Hashes come from PyPI JSON API file metadata only (no wheel payload downloads).  A
deterministic wheel-selection rule is applied:

1. Python/ABI compatibility for CPython 3.12: exact ``cp312-cp312`` beats ``cp3X-abi3``
   (prefer highest compatible X), which beats ``py3/py312-none`` wheels.
2. Platform compatibility and preference:
   - Linux (glibc): ``manylinux_2_X_<arch>`` with glibc <= target (highest compatible
     glibc preferred), then ``manylinux2014/manylinux2010/manylinux1``, then
     ``linux_<arch>``. ``musllinux`` and wrong architectures are rejected.
   - macOS arm64 (``macosx_11_0_arm64`` target): native ``arm64`` wheels preferred over
     ``universal2``; deployment version must be <= 11.0 (highest compatible preferred).
   - Windows x64 (``win_amd64`` target): ``win_amd64`` wheels only; ``win32``/``win_arm64``
     and other architectures are rejected.
3. Filename lexicographic order is the final deterministic tie-breaker.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
GENERATOR_PATH = SCRIPT_DIR / "generate-requirements-hashes.py"
USER_AGENT = "AutoTestForIPPBX-platform-lock-generator/1.0"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MUSLLINUX_RE = re.compile(r"^musllinux_")
MANYLINUX_LEGACY = {
    "manylinux1": (2, 5),
    "manylinux2010": (2, 12),
    "manylinux2014": (2, 17),
}


def _load_generator_module():
    spec = importlib.util.spec_from_file_location(
        "generate_requirements_hashes_platform", GENERATOR_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load generator: {GENERATOR_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GENERATOR = _load_generator_module()

PRIMARY_ENVIRONMENT = "cp312-linux-x86_64"
ENVIRONMENTS: dict[str, dict[str, Any]] = {
    "cp312-linux-x86_64": {
        "glibc": (2, 34),
        "hashed_lock": "requirements.hashed.lock",
        "implementation": "cpython",
        "kind": "linux",
        "machine": "x86_64",
        "platform": "linux",
        "platform_tags": list(
            GENERATOR.ENVIRONMENT_PLATFORM_TAGS["cp312-linux-x86_64"]
        ),
        "python_version": "3.12",
        "requires_python": ">=3.12,<3.13",
    },
    "cp312-linux-aarch64": {
        "glibc": (2, 28),
        "hashed_lock": "requirements.cp312-linux-aarch64.hashed.lock",
        "implementation": "cpython",
        "kind": "linux",
        "machine": "aarch64",
        "platform": "linux",
        "platform_tags": list(
            GENERATOR.ENVIRONMENT_PLATFORM_TAGS["cp312-linux-aarch64"]
        ),
        "python_version": "3.12",
        "requires_python": ">=3.12,<3.13",
    },
    "cp312-macosx_11_0_arm64": {
        "hashed_lock": "requirements.cp312-macosx_11_0_arm64.hashed.lock",
        "implementation": "cpython",
        "kind": "macos",
        "macos_version": (11, 0),
        "machine": "arm64",
        "platform": "darwin",
        "platform_tags": list(
            GENERATOR.ENVIRONMENT_PLATFORM_TAGS["cp312-macosx_11_0_arm64"]
        ),
        "python_version": "3.12",
        "requires_python": ">=3.12,<3.13",
    },
    "cp312-win_amd64": {
        "hashed_lock": "requirements.cp312-win_amd64.hashed.lock",
        "implementation": "cpython",
        "kind": "windows",
        "machine": "amd64",
        "platform": "win32",
        "platform_tags": list(
            GENERATOR.ENVIRONMENT_PLATFORM_TAGS["cp312-win_amd64"]
        ),
        "python_version": "3.12",
        "requires_python": ">=3.12,<3.13",
    },
}
TARGET_ENVIRONMENTS = (
    "cp312-linux-aarch64",
    "cp312-macosx_11_0_arm64",
    "cp312-win_amd64",
)
# Platform marker-aware pin adjustments relative to requirements.lock.
# Derivation (2026-12-16, pip 26.3 dry-run with Windows marker environment):
# uvicorn[standard] excludes uvloop on sys_platform == "win32"; pytest requires
# colorama; kombu/psycopg/tzlocal require tzdata on Windows.
ENVIRONMENT_PIN_RULES: dict[str, dict[str, Any]] = {
    "cp312-win_amd64": {
        "exclude": ("uvloop",),
        "include": {"colorama": "0.4.6", "tzdata": "2026.6"},
    },
}
BLOCKED_ENVIRONMENTS = GENERATOR.default_blocked_environments()


class PlatformLockError(Exception):
    """Runtime/network/invalid-input failure (fail-closed)."""


def parse_wheel_filename(filename: str) -> tuple[list[str], list[str], list[str]] | None:
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return None
    python_tags = parts[-3].split(".")
    abi_tags = parts[-2].split(".")
    platform_tags = parts[-1].split(".")
    if not all(python_tags) or not all(abi_tags) or not all(platform_tags):
        return None
    return python_tags, abi_tags, platform_tags


def python_abi_rank(python_tag: str, abi_tag: str, environment_id: str) -> tuple[int, int] | None:
    env = ENVIRONMENTS[environment_id]
    major_text, minor_text = env["python_version"].split(".")
    major, minor = int(major_text), int(minor_text)
    current = f"cp{major}{minor}"
    if abi_tag == current:
        return (0, 0) if python_tag == current else None
    if abi_tag == "abi3":
        match = re.fullmatch(r"cp(\d)(\d+)", python_tag)
        if not match:
            return None
        tag_major, tag_minor = int(match.group(1)), int(match.group(2))
        if tag_major != major or tag_minor > minor:
            return None
        return (1, -tag_minor)
    if abi_tag == "none":
        if python_tag == current:
            return (2, 0)
        if python_tag == f"py{major}{minor}":
            return (2, 1)
        if python_tag == f"py{major}":
            return (2, 2)
        return None
    return None


def platform_token_rank(token: str, environment_id: str) -> tuple[int, int, int, int] | None:
    env = ENVIRONMENTS[environment_id]
    if token == "any":
        return (9, 0, 0, 0)
    if env["kind"] == "linux":
        target_arch = env["machine"]
        target_glibc = env["glibc"]
        if MUSLLINUX_RE.match(token):
            return None
        legacy = re.fullmatch(r"(manylinux1|manylinux2010|manylinux2014)_([a-z0-9_]+)", token)
        if legacy:
            if legacy.group(2) != target_arch:
                return None
            glibc = MANYLINUX_LEGACY[legacy.group(1)]
            if glibc > target_glibc:
                return None
            return (0, -glibc[0], -glibc[1], 0)
        modern = re.fullmatch(r"manylinux_(\d+)_(\d+)_([a-z0-9_]+)", token)
        if modern:
            if modern.group(3) != target_arch:
                return None
            glibc = (int(modern.group(1)), int(modern.group(2)))
            if glibc > target_glibc:
                return None
            return (0, -glibc[0], -glibc[1], 0)
        generic = re.fullmatch(r"linux_([a-z0-9_]+)", token)
        if generic:
            if generic.group(1) != target_arch:
                return None
            return (1, 0, 0, 0)
        return None
    if env["kind"] == "macos":
        target_arch = env["machine"]
        target_version = env["macos_version"]
        match = re.fullmatch(r"macosx_(\d+)_(\d+)_([a-z0-9_]+)", token)
        if not match:
            return None
        version = (int(match.group(1)), int(match.group(2)))
        arch = match.group(3)
        if version > target_version:
            return None
        if target_arch == "arm64":
            if arch == "arm64":
                arch_rank = 0
            elif arch == "universal2":
                arch_rank = 1
            else:
                return None
        elif target_arch == "x86_64":
            if arch == "x86_64":
                arch_rank = 0
            elif arch in {"universal2", "intel", "universal"}:
                arch_rank = 1
            else:
                return None
        elif arch != target_arch:
            return None
        else:
            arch_rank = 0
        return (0, arch_rank, -version[0], -version[1])
    if env["kind"] == "windows":
        if token == f"win_{env['machine']}":
            return (0, 0, 0, 0)
        return None
    return None


def wheel_rank(filename: str, environment_id: str) -> tuple[int, int, int, int, int, int] | None:
    parsed = parse_wheel_filename(filename)
    if parsed is None:
        return None
    python_tags, abi_tags, platform_tags = parsed
    best: tuple[int, int, int, int, int, int] | None = None
    for python_tag in python_tags:
        for abi_tag in abi_tags:
            abi_rank = python_abi_rank(python_tag, abi_tag, environment_id)
            if abi_rank is None:
                continue
            for platform_token in platform_tags:
                platform_rank = platform_token_rank(platform_token, environment_id)
                if platform_rank is None:
                    continue
                if platform_token == "any" and abi_tag != "none":
                    continue
                candidate = (*abi_rank, *platform_rank)
                if best is None or candidate < best:
                    best = candidate
    return best


def _artifact_sha256(entry: dict[str, Any]) -> str | None:
    digests = entry.get("digests")
    sha = None
    if isinstance(digests, dict):
        sha = digests.get("sha256")
    if not isinstance(sha, str):
        sha = entry.get("sha256")
    if isinstance(sha, str) and SHA256_RE.fullmatch(sha):
        return sha
    return None


def select_wheel(files: list[dict[str, Any]], environment_id: str) -> dict[str, str] | None:
    """Select the deterministic best compatible wheel artifact for an environment."""
    if environment_id in BLOCKED_ENVIRONMENTS:
        detail = BLOCKED_ENVIRONMENTS[environment_id].get("reason", "blocked")
        raise PlatformLockError(f"blocked environment {environment_id}: {detail}")
    if environment_id not in ENVIRONMENTS:
        raise PlatformLockError(f"unknown environment: {environment_id}")
    candidates: list[tuple[tuple[int, int, int, int, int, int], str, str]] = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        packagetype = entry.get("packagetype")
        if packagetype is not None and packagetype != "bdist_wheel":
            continue
        if entry.get("yanked"):
            continue
        filename = entry.get("filename")
        if not isinstance(filename, str) or not filename.endswith(".whl"):
            continue
        sha256 = _artifact_sha256(entry)
        if sha256 is None:
            continue
        rank = wheel_rank(filename, environment_id)
        if rank is None:
            continue
        candidates.append((rank, filename, sha256))
    if not candidates:
        return None
    _rank, filename, sha256 = min(candidates)
    return {"filename": filename, "sha256": sha256, "source": "pypi-json"}


def _cache_path(cache_dir: Path, name: str, version: str) -> Path:
    return cache_dir / "pypi" / name / f"{version}.json"


def fetch_pypi_json(
    name: str,
    version: str,
    cache_dir: Path | None,
    offline: bool,
    timeout: float,
) -> dict[str, Any]:
    if cache_dir is not None:
        cache_path = _cache_path(cache_dir, name, version)
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise PlatformLockError(f"invalid cache JSON {cache_path}: {exc}") from exc
            if not isinstance(data, dict):
                raise PlatformLockError(f"invalid cache JSON {cache_path}: top-level must be object")
            return data
    if offline:
        raise PlatformLockError(
            f"offline cache miss for {name}=={version}"
            + (f" ({cache_dir})" if cache_dir is not None else "")
        )
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PlatformLockError(f"network error fetching {url}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PlatformLockError(f"invalid JSON from {url}: {exc}") from exc
    if not isinstance(data, dict):
        raise PlatformLockError(f"invalid JSON from {url}: top-level must be object")
    if cache_dir is not None:
        cache_path = _cache_path(cache_dir, name, version)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return data


def build_environment_artifacts(
    pins: dict[str, str],
    environment_id: str,
    fetcher: Callable[[str, str], dict[str, Any]],
    payloads_out: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    artifacts: dict[str, dict[str, str]] = {}
    blockers: list[str] = []
    for name in sorted(pins):
        version = pins[name]
        data = fetcher(name, version)
        if payloads_out is not None and isinstance(data, dict):
            payloads_out[f"{name}=={version}"] = data
        urls = data.get("urls") if isinstance(data, dict) else None
        if not isinstance(urls, list):
            blockers.append(f"{name}=={version} (missing urls)")
            continue
        artifact = select_wheel(urls, environment_id)
        if artifact is None:
            blockers.append(f"{name}=={version}")
            continue
        artifacts[f"{name}=={version}"] = artifact
    return dict(sorted(artifacts.items())), blockers


def _wheel_platform_tags(filename: str) -> tuple[list[str], bool]:
    parsed = parse_wheel_filename(filename)
    if parsed is None:
        raise PlatformLockError(f"invalid wheel filename: {filename}")
    _python_tags, abi_tags, platform_tags = parsed
    pure = all(tag == "none" for tag in abi_tags) and all(
        tag == "any" for tag in platform_tags
    )
    if pure:
        return ["any"], True
    non_any = sorted({tag for tag in platform_tags if tag != "any"})
    return non_any, False


def resolve_environment_pins(
    lock_pins: dict[str, str],
    environment_id: str,
    overrides: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    """Return the marker-aware pin set for an environment (sorted canonical names)."""
    if overrides is not None and environment_id in overrides:
        raw = overrides[environment_id]
        if not isinstance(raw, dict) or not raw:
            raise PlatformLockError(f"invalid env pins override for {environment_id}")
        result: dict[str, str] = {}
        for name, version in raw.items():
            if not isinstance(name, str) or not isinstance(version, str):
                raise PlatformLockError(f"invalid env pins override for {environment_id}")
            canonical = re.sub(r"[-_.]+", "-", name).lower()
            result[canonical] = version
        return dict(sorted(result.items()))
    rule = ENVIRONMENT_PIN_RULES.get(environment_id)
    if rule is None:
        return dict(sorted(lock_pins.items()))
    adjusted = dict(lock_pins)
    for name in rule.get("exclude", ()):
        adjusted.pop(name, None)
    for name, version in rule.get("include", {}).items():
        adjusted[re.sub(r"[-_.]+", "-", name).lower()] = version
    return dict(sorted(adjusted.items()))


def _env_details(environment_id: str) -> dict[str, Any]:
    env = ENVIRONMENTS[environment_id]
    return {
        "hashed_lock": env["hashed_lock"],
        "implementation": env["implementation"],
        "machine": env["machine"],
        "platform": env["platform"],
        "platform_tags": list(env["platform_tags"]),
        "python_version": env["python_version"],
        "requires_python": env["requires_python"],
    }


def _pins_object(pins: dict[str, str]) -> dict[str, str]:
    return {name: pins[name] for name in sorted(pins)}


def _derived_package_metadata(info: dict[str, Any]) -> dict[str, Any]:
    """Derive platform-manifest package metadata from PyPI JSON info for extra pins."""
    raw_requires = info.get("requires_dist")
    conditionals: set[tuple[str, str]] = set()
    if isinstance(raw_requires, list):
        for item in raw_requires:
            if not isinstance(item, str) or ";" not in item:
                continue
            requirement, marker = item.split(";", 1)
            requirement = requirement.strip()
            marker = marker.strip()
            if not requirement or not marker:
                continue
            if re.search(r"\bextra\b", marker):
                continue
            conditionals.add(
                (requirement, GENERATOR.normalize_environment_marker(marker))
            )
    requires_python = info.get("requires_python")
    if not isinstance(requires_python, str) or not requires_python.strip():
        requires_python = None
    return {
        "conditional_requirements": [
            {"marker": marker, "requirement": requirement}
            for requirement, marker in sorted(conditionals)
        ],
        "requires_python": requires_python,
    }


def build_hashes_environment_entry(
    pins: dict[str, str],
    environment_id: str,
    artifacts: dict[str, dict[str, str]],
) -> dict[str, Any]:
    entry = _env_details(environment_id)
    entry.update(
        {
            "artifacts": artifacts,
            "coverage": GENERATOR.hash_coverage(len(pins), len(artifacts), 0),
            "pins": _pins_object(pins),
            "source": "pypi-json",
            "unhashed": [],
        }
    )
    return entry


def _normalize_existing_environment_pins(
    environments: dict[str, Any], lock_pins: dict[str, str]
) -> None:
    for entry in environments.values():
        if isinstance(entry, dict) and not isinstance(entry.get("pins"), dict):
            entry["pins"] = _pins_object(lock_pins)


def ensure_hashes_primary(
    hashes: dict[str, Any], pins: dict[str, str]
) -> dict[str, Any]:
    artifacts = hashes.get("artifacts")
    unhashed = hashes.get("unhashed", [])
    if not isinstance(artifacts, dict) or not isinstance(unhashed, list):
        raise PlatformLockError("requirements.hashes.json lacks primary artifacts/unhashed")
    environments = hashes.get("environments")
    if not isinstance(environments, dict):
        environments = {}
    _normalize_existing_environment_pins(environments, pins)
    primary_entry = _env_details(PRIMARY_ENVIRONMENT)
    primary_entry.update(
        {
            "artifacts": artifacts,
            "coverage": GENERATOR.hash_coverage(len(pins), len(artifacts), len(unhashed)),
            "pins": _pins_object(pins),
            "source": "pip-cache",
            "unhashed": unhashed,
        }
    )
    environments = dict(sorted(environments.items()))
    environments[PRIMARY_ENVIRONMENT] = primary_entry
    environments = dict(sorted(environments.items()))
    hashes["environments"] = environments
    hashes["schema_version"] = 2
    hashes["lockfile"] = "requirements.lock"
    hashes["primary_environment"] = PRIMARY_ENVIRONMENT
    hashes["supported_environments"] = list(environments)
    hashes["coverage"] = primary_entry["coverage"]
    blocked = GENERATOR._merged_blocked_environments(hashes)
    hashes["blocked_environments"] = blocked
    return hashes


def build_platform_environment_entry(
    pins: dict[str, str],
    environment_id: str,
    artifacts: dict[str, dict[str, str]],
    primary_packages: dict[str, Any],
    payloads: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    env = ENVIRONMENTS[environment_id]
    packages: dict[str, Any] = {}
    for name in sorted(pins):
        key = f"{name}=={pins[name]}"
        if key not in artifacts:
            raise PlatformLockError(f"missing artifact for {environment_id}: {key}")
        wheel_tags, pure_python = _wheel_platform_tags(artifacts[key]["filename"])
        if key in primary_packages:
            source_entry = primary_packages[key]
            conditional_requirements = source_entry.get("conditional_requirements", [])
            requires_python = source_entry.get("requires_python")
        else:
            if payloads is None or key not in payloads:
                raise PlatformLockError(
                    f"requirements.platform.json missing package metadata for extra pin: {key}"
                )
            info = payloads[key].get("info")
            info = info if isinstance(info, dict) else {}
            derived = _derived_package_metadata(info)
            conditional_requirements = derived["conditional_requirements"]
            requires_python = derived["requires_python"]
        packages[key] = {
            "conditional_requirements": conditional_requirements,
            "environment": "any" if pure_python else env["platform"],
            "platform_tags": wheel_tags,
            "pure_python": pure_python,
            "requires_python": requires_python,
        }
    pure_count = sum(1 for entry in packages.values() if entry["pure_python"])
    platform_specific = sorted(
        key for key, entry in packages.items() if not entry["pure_python"]
    )
    env_entry = _env_details(environment_id)
    env_entry.update(
        {
            "coverage": {
                "platform_specific_pins": len(platform_specific),
                "pure_python_pins": pure_count,
                "total_pins": len(packages),
                "wheel_pins": len(packages),
            },
            "packages": dict(sorted(packages.items())),
            "pins": _pins_object(pins),
            "platform_specific_packages": platform_specific,
        }
    )
    return env_entry


def ensure_platform_primary(
    platform_data: dict[str, Any], pins: dict[str, str]
) -> dict[str, Any]:
    packages = platform_data.get("packages")
    if not isinstance(packages, dict):
        raise PlatformLockError("requirements.platform.json lacks primary packages")
    environments = platform_data.get("environments")
    if not isinstance(environments, dict):
        environments = {}
    _normalize_existing_environment_pins(environments, pins)
    primary_entry = {
        "coverage": GENERATOR._package_coverage(packages),
        "hashed_lock": "requirements.hashed.lock",
        "implementation": "cpython",
        "machine": platform_data.get("machine", "x86_64"),
        "packages": packages,
        "pins": _pins_object(pins),
        "platform": platform_data.get("platform", "linux"),
        "platform_specific_packages": sorted(
            key for key, entry in packages.items() if not entry.get("pure_python")
        ),
        "platform_tags": list(GENERATOR.ENVIRONMENT_PLATFORM_TAGS[PRIMARY_ENVIRONMENT]),
        "python_version": platform_data.get("python_version", "3.12"),
        "requires_python": platform_data.get("requires_python", ">=3.12,<3.13"),
    }
    environments = dict(environments)
    environments[PRIMARY_ENVIRONMENT] = primary_entry
    platform_data["environments"] = dict(sorted(environments.items()))
    platform_data["schema_version"] = 2
    platform_data["lockfile"] = "requirements.lock"
    platform_data["primary_environment"] = PRIMARY_ENVIRONMENT
    platform_data["coverage"] = primary_entry["coverage"]
    platform_data["blocked_environments"] = GENERATOR._merged_blocked_environments(
        platform_data
    )
    _refresh_platform_supported(platform_data)
    return platform_data


def _refresh_platform_supported(platform_data: dict[str, Any]) -> None:
    environments = platform_data.get("environments")
    if not isinstance(environments, dict):
        environments = {}
        platform_data["environments"] = environments
    supported = list(sorted(environments))
    platform_data["supported_environments"] = supported
    platforms = {
        entry.get("platform")
        for entry in environments.values()
        if isinstance(entry, dict) and isinstance(entry.get("platform"), str)
    }
    markers = platform_data.get("environment_markers")
    if isinstance(markers, dict):
        notes = {
            "darwin": (
                "pure-Python pins are portable; platform-specific pins need macOS "
                "wheels/hashes (macosx_11_0_arm64 supported via cp312-macosx_11_0_arm64)"
            ),
            "linux": (
                "hashed artifacts in requirements.hashes.json target this platform; "
                "platform-specific pins need Linux wheels matching their platform tags"
            ),
            "win32": (
                "Windows x64 supported via cp312-win_amd64 with its own marker-aware "
                "pin set: uvloop is excluded (upstream marker sys_platform != win32) "
                "and Windows conditional dependencies colorama/tzdata are pinned; "
                "binary pins use win_amd64 wheels"
            ),
        }
        for env_name, marker_entry in markers.items():
            if isinstance(marker_entry, dict):
                marker_entry["supported"] = env_name in platforms
                if env_name in notes:
                    marker_entry["notes"] = notes[env_name]
    known = ("darwin", "linux", "win32")
    unsupported = {
        env_name: (
            f"{env_name} is not represented in the supported dependency matrix "
            f"({', '.join(supported)}); it has no wheel/hash proof "
            f"in requirements.hashes.json"
        )
        for env_name in known
        if env_name not in platforms
    }
    actions = {
        env_name: (
            f"provide a {env_name} wheelhouse covering all platform_specific_packages, "
            f"regenerate requirements.hashes.json / requirements.platform.json / "
            f"requirements.markers.json on {env_name} CPython "
            f"{platform_data.get('python_version', '3.12')}, "
            f"and add the resulting environment id to supported_environments"
        )
        for env_name in known
        if env_name not in platforms
    }
    platform_data["unsupported_platforms_reason"] = unsupported
    platform_data["required_wheelhouse_actions"] = actions


def _drop_supported_blocked_entries(
    hashes: dict[str, Any],
    platform_data: dict[str, Any],
    supported: list[str],
) -> None:
    supported_platforms = {
        entry.get("platform")
        for entry in platform_data.get("environments", {}).values()
        if isinstance(entry, dict) and isinstance(entry.get("platform"), str)
    }
    for container in (hashes, platform_data):
        blocked = container.get("blocked_environments")
        if not isinstance(blocked, dict):
            continue
        filtered = {
            key: entry
            for key, entry in blocked.items()
            if key not in supported
            and not (
                isinstance(entry, dict)
                and entry.get("environment") in supported
            )
            and not (
                isinstance(entry, dict)
                and entry.get("platform") in supported_platforms
            )
        }
        container["blocked_environments"] = dict(sorted(filtered.items()))


def generate_platform_locks(
    root: Path,
    lock_path: Path,
    hashes_path: Path,
    platform_path: Path,
    markers_path: Path,
    target_environments: list[str],
    cache_dir: Path | None,
    offline: bool,
    timeout: float,
    fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    environment_pins: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    pins = GENERATOR.parse_lock(lock_path)
    for env_id in target_environments:
        if env_id in BLOCKED_ENVIRONMENTS or env_id not in ENVIRONMENTS:
            raise PlatformLockError(f"cannot select unsupported/blocked environment: {env_id}")
        if env_id == PRIMARY_ENVIRONMENT:
            raise PlatformLockError(f"primary environment is not fetched from PyPI: {env_id}")
    try:
        hashes = json.loads(hashes_path.read_text(encoding="utf-8"))
        platform_data = json.loads(platform_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlatformLockError(f"failed to load manifests: {exc}") from exc
    if not isinstance(hashes, dict) or not isinstance(platform_data, dict):
        raise PlatformLockError("manifest JSON top-level must be objects")
    ensure_hashes_primary(hashes, pins)
    ensure_platform_primary(platform_data, pins)
    if fetcher is None:
        def _fetch(name: str, version: str) -> dict[str, Any]:
            return fetch_pypi_json(
                name=name,
                version=version,
                cache_dir=cache_dir,
                offline=offline,
                timeout=timeout,
            )

        fetcher = _fetch
    for env_id in sorted(set(target_environments)):
        env_pins = resolve_environment_pins(pins, env_id, environment_pins)
        payloads: dict[str, dict[str, Any]] = {}
        artifacts, blockers = build_environment_artifacts(
            env_pins, env_id, fetcher, payloads_out=payloads
        )
        if blockers:
            raise PlatformLockError(
                f"{env_id} has no compatible wheel for {len(blockers)} pin(s): "
                + ", ".join(blockers)
            )
        hashes["environments"][env_id] = build_hashes_environment_entry(
            env_pins, env_id, artifacts
        )
        platform_data["environments"][env_id] = build_platform_environment_entry(
            env_pins, env_id, artifacts, platform_data["packages"], payloads=payloads
        )
    hashes["environments"] = dict(sorted(hashes["environments"].items()))
    hashes["supported_environments"] = list(hashes["environments"])
    platform_data["environments"] = dict(sorted(platform_data["environments"].items()))
    supported = list(hashes["supported_environments"])
    _drop_supported_blocked_entries(hashes, platform_data, supported)
    _refresh_platform_supported(platform_data)
    markers = GENERATOR.build_markers_manifest(platform_data)

    hashes_path.write_text(GENERATOR.deterministic_json(hashes), encoding="utf-8")
    platform_path.write_text(GENERATOR.deterministic_json(platform_data), encoding="utf-8")
    markers_path.write_text(GENERATOR.deterministic_json(markers), encoding="utf-8")

    written: list[str] = []
    for env_id in supported:
        filename = GENERATOR.hashed_lock_filename(env_id, PRIMARY_ENVIRONMENT)
        text = GENERATOR.build_hashed_lock(
            pins,
            hashes,
            supported,
            environment=env_id,
            lock_filename=filename,
        )
        output = root / filename
        output.write_text(text, encoding="utf-8")
        written.append(filename)
    return {
        "environments": supported,
        "hashed_locks": written,
        "pins": len(pins),
        "updated": sorted(set(target_environments)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Generate multi-environment per-platform hashed locks from PyPI JSON metadata "
            "(stdlib only, no wheel downloads)"
        )
    )
    parser.add_argument("--root", default=str(REPO_ROOT), help="repository root")
    parser.add_argument("--lock", default=None, help="requirements.lock path")
    parser.add_argument("--hashes", default=None, help="requirements.hashes.json path")
    parser.add_argument("--platform", default=None, help="requirements.platform.json path")
    parser.add_argument("--markers", default=None, help="requirements.markers.json path")
    parser.add_argument(
        "--environments",
        default=",".join(TARGET_ENVIRONMENTS),
        help=(
            "comma-separated environments to generate (default: "
            + ",".join(TARGET_ENVIRONMENTS)
            + ")"
        ),
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="optional PyPI JSON cache directory (<dir>/pypi/<name>/<version>.json)",
    )
    parser.add_argument(
        "--env-pins-file",
        default=None,
        help=(
            "optional JSON file mapping environment id -> {package: version} overriding "
            "derived environment pin sets"
        ),
    )
    parser.add_argument(
        "--offline", action="store_true", help="only read --cache-dir, never access network"
    )
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout seconds")
    args = parser.parse_args(argv)

    root = Path(args.root)
    lock_path = Path(args.lock) if args.lock else root / "requirements.lock"
    hashes_path = Path(args.hashes) if args.hashes else root / "requirements.hashes.json"
    platform_path = Path(args.platform) if args.platform else root / "requirements.platform.json"
    markers_path = Path(args.markers) if args.markers else root / "requirements.markers.json"
    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    environments = [item.strip() for item in args.environments.split(",") if item.strip()]
    if not environments:
        print("::error::no environments selected", file=sys.stderr)
        return 2
    env_pins_override: dict[str, dict[str, str]] | None = None
    if args.env_pins_file:
        try:
            loaded_pins = json.loads(Path(args.env_pins_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"::error::invalid --env-pins-file: {exc}", file=sys.stderr)
            return 2
        if not isinstance(loaded_pins, dict):
            print("::error::--env-pins-file top-level must be an object", file=sys.stderr)
            return 2
        env_pins_override = loaded_pins
    try:
        result = generate_platform_locks(
            root=root,
            lock_path=lock_path,
            hashes_path=hashes_path,
            platform_path=platform_path,
            markers_path=markers_path,
            target_environments=environments,
            cache_dir=cache_dir,
            offline=args.offline,
            timeout=args.timeout,
            environment_pins=env_pins_override,
        )
    except PlatformLockError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1 if "no compatible wheel" in str(exc) else 2
    print(
        "generated platform locks: "
        f"pins={result['pins']}; environments={','.join(result['environments'])}; "
        f"updated={','.join(result['updated'])}"
    )
    for filename in result["hashed_locks"]:
        print(f"wrote {root / filename}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
