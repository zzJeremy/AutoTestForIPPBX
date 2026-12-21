#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Probe PyPI wheel availability for cross-platform wheelhouse planning (stdlib only).

The project lock (requirements.lock) is platform-neutral; requirements.platform.json may
declare per-environment marker-aware pin sets (schema v2, e.g. cp312-win_amd64 excludes
uvloop and includes colorama/tzdata).  For each target matching a manifest environment this
script probes that environment's pins (falling back to requirements.lock otherwise) and
checks, without downloading wheel payloads, whether every pinned package publishes a
wheel compatible with the target platform / CPython version.

Data source:
- PyPI JSON API: https://pypi.org/pypi/<normalized-name>/<version>/json
- Optional raw-response cache: <cache-dir>/pypi/<name>/<version>.json
- --offline makes it a pure cache analysis (missing cache entry is a fail-closed error).

Exit codes:
- 0: every requested target has a compatible wheel for every lock pin
- 1: at least one target has blockers (fail-closed; details in report)
- 2: network/cache/config runtime error (API unreachable, bad cache, offline cache miss)
- 3: invalid input (bad arguments, unreadable/invalid lock, unknown target)

The JSON report is deterministic (sorted keys, no timestamps/paths) so it can be committed
as evidence or compared between runs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol

SCHEMA_VERSION = 1
DEFAULT_TARGETS = "win_amd64,macosx_11_0_arm64,linux_aarch64"
USER_AGENT = "AutoTestForIPPBX-platform-wheel-probe/1.0"
LOCK_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)$")
PYTHON_VERSION_RE = re.compile(r"^(\d+)\.(\d+)$")
WHEEL_TAG_RE = re.compile(r"^[a-z0-9_]+$")
META_VERSION_RE = re.compile(r"^\d+!")


class ProbeError(Exception):
    """Runtime/config/network error (exit code 2)."""


class InvalidInputError(Exception):
    """Invalid CLI input or lock file (exit code 3)."""


class MetadataNotFound(Exception):
    """The exact pinned release is absent from the index (a fail-closed blocker)."""


class InputParser(argparse.ArgumentParser):
    """ArgumentParser that reports bad input via InvalidInputError (exit code 3)."""

    def error(self, message: str) -> None:  # pragma: no cover - exercised through CLI tests
        raise InvalidInputError(message)


class Fetcher(Protocol):
    def __call__(self, name: str, version: str) -> dict[str, Any] | None:
        """Return PyPI JSON for name==version, None if missing, or raise ProbeError."""


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def parse_lock(path: Path) -> dict[str, str]:
    """Parse canonical name==version lock lines (comments/blank lines allowed)."""
    if not path.is_file():
        raise InvalidInputError(f"lock file not found: {path}")
    pins: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InvalidInputError(f"cannot read lock file {path}: {exc}") from exc
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-", "git+", "file:", "http:", "https:")) or " @ " in line:
            raise InvalidInputError(f"{path}:{lineno}: non-lock entry: {line}")
        match = LOCK_PIN_RE.fullmatch(line)
        if not match:
            raise InvalidInputError(f"{path}:{lineno}: expected exact name==version pin: {line}")
        name = normalize_name(match.group(1))
        if match.group(1) != name:
            raise InvalidInputError(f"{path}:{lineno}: package name is not canonical: {match.group(1)}")
        if name in pins:
            raise InvalidInputError(f"{path}:{lineno}: duplicate pin: {name}")
        pins[name] = match.group(2)
    if not pins:
        raise InvalidInputError(f"{path}: lock contains no pins")
    return pins


# ---------------------------------------------------------------------------
# Wheel tag compatibility (PEP 425 / PEP 600 / PEP 599 subset, stdlib only)
# ---------------------------------------------------------------------------


def _split_version(version: str) -> tuple[int, ...]:
    match = re.match(r"^(\d+(?:\.\d+)*)", version.strip())
    if not match:
        raise ValueError(f"cannot parse version: {version!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def _compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    if padded_left < padded_right:
        return -1
    if padded_left > padded_right:
        return 1
    return 0


def python_satisfies(version: str, specifier: str | None) -> bool:
    """Check a MAJOR.MINOR target against the common Requires-Python subset."""
    if not specifier or not specifier.strip():
        return True
    target = _split_version(version)
    for raw_clause in specifier.split(","):
        clause = raw_clause.strip()
        if not clause:
            continue
        match = re.fullmatch(r"(===|==|!=|<=|>=|<|>|~=)\s*([0-9][0-9A-Za-z.*+!_-]*)", clause)
        if not match:
            return False
        op, raw_value = match.groups()
        if raw_value.endswith(".*"):
            if op not in {"==", "!="}:
                return False
            prefix = _split_version(raw_value[:-2])
            width = len(prefix)
            padded_target = target + (0,) * max(0, width - len(target))
            matches = padded_target[:width] == prefix
            if (op == "==" and not matches) or (op == "!=" and matches):
                return False
            continue
        try:
            value = _split_version(raw_value)
        except ValueError:
            return False
        cmp = _compare_versions(target, value)
        if op == "==" and cmp != 0:
            return False
        if op == "!=" and cmp == 0:
            return False
        if op == ">=" and cmp < 0:
            return False
        if op == "<=" and cmp > 0:
            return False
        if op == ">" and cmp <= 0:
            return False
        if op == "<" and cmp >= 0:
            return False
        if op == "===" and raw_value != version:
            return False
        if op == "~=":
            if cmp < 0:
                return False
            # ~=X.Y means >=X.Y and ==X.* (same major; for >=3 components upper = all but last).
            if len(value) <= 1:
                return False
            upper = value[:-1]
            width = len(upper)
            padded_target = target + (0,) * max(0, width - len(target))
            if padded_target[:width] != upper:
                return False
    return True


def _platform_token_compatible(token: str, target: str) -> bool:
    """Return True when one wheel platform tag token is compatible with target."""
    if token == "any":
        return True
    if target.startswith("win"):
        return token == target
    if target.startswith("macosx_"):
        match = re.fullmatch(r"macosx_(\d+)_(\d+)_([a-z0-9_]+)", target)
        token_match = re.fullmatch(r"macosx_(\d+)_(\d+)_([a-z0-9_]+)", token)
        if not match or not token_match:
            return False
        target_version = (int(match.group(1)), int(match.group(2)))
        token_version = (int(token_match.group(1)), int(token_match.group(2)))
        if token_version > target_version:
            return False
        target_arch = match.group(3)
        token_arch = token_match.group(3)
        if token_arch == target_arch:
            return True
        if token_arch == "universal2":
            return target_arch in {"arm64", "x86_64"}
        if target_arch == "x86_64" and token_arch in {"intel", "universal"}:
            return True
        return False

    # Linux family: linux_<arch>, manylinux_<glibc>, manylinux2014/2010/1, musllinux.
    target_arch = target.rsplit("_", 1)[-1]
    legacy = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}

    def parse_linux_token(
        value: str,
    ) -> tuple[str, tuple[int, int] | None, str] | None:
        if value.startswith("linux_"):
            return "linux", None, value[len("linux_") :]
        legacy_match = re.fullmatch(r"(manylinux1|manylinux2010|manylinux2014)_([a-z0-9_]+)", value)
        if legacy_match:
            return "manylinux", legacy[legacy_match.group(1)], legacy_match.group(2)
        glibc_match = re.fullmatch(r"manylinux_(\d+)_(\d+)_([a-z0-9_]+)", value)
        if glibc_match:
            return "manylinux", (int(glibc_match.group(1)), int(glibc_match.group(2))), glibc_match.group(3)
        musl_match = re.fullmatch(r"musllinux_(\d+)_(\d+)_([a-z0-9_]+)", value)
        if musl_match:
            return "musllinux", (int(musl_match.group(1)), int(musl_match.group(2))), musl_match.group(3)
        return None

    parsed_target = parse_linux_token(target)
    if parsed_target is None:
        return token == target
    parsed_token = parse_linux_token(token)
    if parsed_token is None:
        return False
    target_family, target_version, parsed_target_arch = parsed_target
    token_family, token_version, token_arch = parsed_token
    if token_arch != parsed_target_arch or parsed_target_arch != target_arch:
        return False
    if target_family == "linux":
        # Generic linux_<arch> target: accept native linux_<arch> and manylinux_<arch>
        # (glibc Linux assumption); musllinux is not accepted implicitly.
        return token_family in {"linux", "manylinux"}
    if target_family == "manylinux":
        if token_family == "linux":
            return True
        if token_family != "manylinux" or target_version is None or token_version is None:
            return False
        return token_version <= target_version
    if target_family == "musllinux":
        if token_family != "musllinux" or target_version is None or token_version is None:
            return False
        return token_version <= target_version
    return False


def validate_target(target: str) -> None:
    if not target or not WHEEL_TAG_RE.fullmatch(target):
        raise InvalidInputError(f"invalid target platform tag: {target!r}")
    if target in {"win32", "win_amd64", "win_arm64"}:
        return
    if target.startswith("macosx_") and re.fullmatch(r"macosx_\d+_\d+_[a-z0-9_]+", target):
        return
    if (
        re.fullmatch(r"linux_[a-z0-9_]+", target)
        or re.fullmatch(r"manylinux(?:_\d+_\d+|\d{4}|1)_[a-z0-9_]+", target)
        or re.fullmatch(r"musllinux_\d+_\d+_[a-z0-9_]+", target)
    ):
        return
    raise InvalidInputError(f"unsupported target platform tag: {target!r}")


def parse_wheel_filename(filename: str) -> tuple[list[str], list[str], list[str]] | None:
    if not filename.endswith(".whl"):
        return None
    stem = filename[:-4]
    parts = stem.split("-")
    if len(parts) < 5:
        return None
    python_tags = parts[-3].split(".")
    abi_tags = parts[-2].split(".")
    platform_tags = parts[-1].split(".")
    if not all(python_tags) or not all(abi_tags) or not all(platform_tags):
        return None
    return python_tags, abi_tags, platform_tags


def python_abi_compatible(python_tag: str, abi_tag: str, python_version: str) -> bool:
    major_text, minor_text = python_version.split(".")
    major, minor = int(major_text), int(minor_text)
    compact = f"{major}{minor}"
    cp_current = f"cp{compact}"
    if abi_tag == "none":
        return python_tag in {f"py{major}", f"py{compact}", cp_current}
    if abi_tag == "abi3":
        match = re.fullmatch(r"cp(\d)(\d+)", python_tag)
        if not match:
            return False
        tag_major, tag_minor = int(match.group(1)), int(match.group(2))
        return tag_major == major and tag_minor <= minor
    if abi_tag == cp_current:
        return python_tag == cp_current
    return False


def wheel_is_compatible(filename: str, target: str, python_version: str) -> bool:
    parsed = parse_wheel_filename(filename)
    if parsed is None:
        return False
    python_tags, abi_tags, platform_tags = parsed
    for python_tag in python_tags:
        for abi_tag in abi_tags:
            if not python_abi_compatible(python_tag, abi_tag, python_version):
                continue
            if any(_platform_token_compatible(platform, target) for platform in platform_tags):
                return True
    return False


def wheel_is_pure_python(filename: str, target: str, python_version: str) -> bool:
    parsed = parse_wheel_filename(filename)
    if parsed is None:
        return False
    _python_tags, abi_tags, platform_tags = parsed
    return "none" in abi_tags and "any" in platform_tags and wheel_is_compatible(
        filename, target, python_version
    )


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------


def _extract_release_files(payload: dict[str, Any], version: str) -> list[dict[str, Any]]:
    files = payload.get("urls")
    if isinstance(files, list) and files:
        return [item for item in files if isinstance(item, dict)]
    releases = payload.get("releases")
    if isinstance(releases, dict):
        release_files = releases.get(version)
        if isinstance(release_files, list):
            return [item for item in release_files if isinstance(item, dict)]
    return []


def _filename(item: dict[str, Any]) -> str:
    value = item.get("filename")
    return value if isinstance(value, str) else ""


def _platform_tags_from_wheels(filenames: list[str]) -> list[str]:
    tags: set[str] = set()
    for filename in filenames:
        parsed = parse_wheel_filename(filename)
        if parsed is None:
            continue
        tags.update(parsed[2])
    return sorted(tags)


def _wheel_platform_tokens_from_wheels(filenames: list[str]) -> list[str]:
    tokens: set[str] = set()
    for filename in filenames:
        parsed = parse_wheel_filename(filename)
        if parsed is None:
            continue
        for platform_tag in parsed[2]:
            tokens.add(platform_tag)
    return sorted(tokens)


def analyze_package(
    pin: str,
    payload: dict[str, Any] | None,
    target: str,
    python_version: str,
    platform_specific_pins: set[str],
) -> dict[str, Any]:
    """Analyze one pin/payload against one target. Deterministic mapping."""
    name, _version = pin.split("==", 1)
    declared_platform_specific = pin in platform_specific_pins
    if payload is None:
        return {
            "status": "blocked",
            "reason": "metadata_missing",
            "platform_specific": declared_platform_specific,
            "sdist_available": False,
            "requires_python": None,
            "compatible_wheels": [],
            "available_wheel_platforms": [],
            "available_wheel_count": 0,
            "detail": f"no PyPI metadata for {pin}",
        }
    info = payload.get("info")
    info = info if isinstance(info, dict) else {}
    requires_python = info.get("requires_python")
    if not isinstance(requires_python, str) or not requires_python.strip():
        requires_python = None
    expected_name = info.get("name")
    if isinstance(expected_name, str) and normalize_name(expected_name) != name:
        raise ProbeError(
            f"metadata name mismatch for {pin}: expected {name}, got {expected_name!r}"
        )
    expected_version = info.get("version")
    if isinstance(expected_version, str) and expected_version.strip() and expected_version != _version:
        raise ProbeError(
            f"metadata version mismatch for {pin}: expected {_version}, got {expected_version!r}"
        )

    files = _extract_release_files(payload, _version)
    wheels = sorted(filename for filename in (_filename(item) for item in files) if filename.endswith(".whl"))
    sdists = sorted(
        filename
        for filename in (_filename(item) for item in files)
        if filename.endswith((".tar.gz", ".zip", ".tar.bz2", ".tgz"))
    )
    sdist_available = bool(sdists)

    if not python_satisfies(python_version, requires_python):
        reason = "requires_python_mismatch"
        compatible: list[str] = []
    else:
        compatible = [
            filename
            for filename in wheels
            if wheel_is_compatible(filename, target, python_version)
        ]
        if compatible:
            pure = any(
                wheel_is_pure_python(filename, target, python_version) for filename in compatible
            )
            return {
                "status": "wheel",
                "pure_python": pure,
                "platform_specific": declared_platform_specific,
                "compatible_wheels": compatible,
                "requires_python": requires_python,
                "sdist_available": sdist_available,
            }
        if not wheels:
            reason = "only_sdist" if sdist_available else "no_files"
        else:
            reason = "no_compatible_wheel"

    return {
        "status": "blocked",
        "reason": reason,
        "platform_specific": declared_platform_specific,
        "sdist_available": sdist_available,
        "requires_python": requires_python,
        "compatible_wheels": [],
        "available_wheel_platforms": _wheel_platform_tokens_from_wheels(wheels),
        "available_wheel_count": len(wheels),
        "detail": (
            f"{pin} has no wheel compatible with {target} (cp{python_version.replace('.', '')})"
            if reason == "no_compatible_wheel"
            else {
                "requires_python_mismatch": (
                    f"{pin} Requires-Python {requires_python!r} excludes Python {python_version}"
                ),
                "only_sdist": f"{pin} publishes only source distributions",
                "no_files": f"{pin} publishes no wheel or sdist files",
                "metadata_missing": f"{pin} metadata is unavailable",
            }.get(reason, f"{pin} is not installable from a wheel for {target}")
        ),
    }


def probe_target(
    pins: dict[str, str],
    payloads: dict[str, dict[str, Any] | None],
    target: str,
    python_version: str,
    platform_specific_pins: set[str],
) -> dict[str, Any]:
    """Probe all pins supplied for one target (pins already marker/closure-resolved)."""
    packages: dict[str, dict[str, Any]] = {}
    blockers: list[dict[str, Any]] = []
    missing: list[str] = []
    platform_specific_missing: list[str] = []
    pure_python_count = 0
    platform_specific_count = 0

    for name in sorted(pins):
        pin = f"{name}=={pins[name]}"
        result = analyze_package(
            pin,
            payloads.get(pin),
            target,
            python_version,
            platform_specific_pins,
        )
        packages[pin] = result
        if result["status"] == "wheel":
            if result.get("pure_python"):
                pure_python_count += 1
            if result.get("platform_specific"):
                platform_specific_count += 1
        else:
            missing.append(pin)
            detail = {"pin": pin, **result}
            blockers.append(detail)
            if result.get("platform_specific"):
                platform_specific_missing.append(pin)

    total = len(pins)
    wheel_available = total - len(missing)
    supported = wheel_available == total
    compact_python = python_version.replace(".", "")
    if supported:
        if target.startswith(("linux_", "manylinux", "musllinux")):
            download_hint = (
                "on a target CPython "
                f"{python_version} host run `pip download --only-binary=:all: --no-deps "
                "-r <lock> -d <wheelhouse>` (for cross-download add --platform flags for "
                "each concrete tag, e.g. manylinux_2_28_aarch64 + manylinux_2_17_aarch64 + "
                "manylinux2014_aarch64)"
            )
        else:
            download_hint = (
                "download wheels with `pip download --only-binary=:all: --no-deps "
                f"--platform {target} --python-version {python_version} "
                f"--implementation cp --abi cp{compact_python} -r <lock> -d <wheelhouse>`"
            )
        recommended_action = (
            f"wheelhouse achievable: {download_hint}; then generate platform hashes/manifest "
            f"on a {target} CPython {python_version} host and extend supported_environments "
            "(current requirements.hashes.json/platform schema is single-platform; see "
            "docs/design/multi-platform-build.md)"
        )
    else:
        names = ", ".join(missing[:8])
        if len(missing) > 8:
            names += f", ... (+{len(missing) - 8} more)"
        recommended_action = (
            f"fail closed: {len(missing)} of {total} pins lack a compatible {target} wheel "
            f"({names}); replace/exclude platform-unsupported pins or build them from source "
            f"with a native {target} toolchain before creating a {target} wheelhouse and "
            f"extending supported_environments"
        )

    return {
        "target": target,
        "supported": supported,
        "total_pins": total,
        "wheel_available": wheel_available,
        "missing": missing,
        "pure_python_count": pure_python_count,
        "platform_specific_count": platform_specific_count,
        "platform_specific_missing": platform_specific_missing,
        "blockers": blockers,
        "recommended_action": recommended_action,
        "packages": packages,
    }


# ---------------------------------------------------------------------------
# PyPI JSON fetch + cache
# ---------------------------------------------------------------------------


def _cache_path(cache_dir: Path, name: str, version: str) -> Path:
    safe_version = re.sub(r"[^A-Za-z0-9._+-]", "_", version)
    return cache_dir / "pypi" / name / f"{safe_version}.json"


def fetch_pypi_json(
    name: str,
    version: str,
    timeout: float,
    cache_dir: Path | None = None,
    offline: bool = False,
    refresh: bool = False,
) -> dict[str, Any] | None:
    cache_file = _cache_path(cache_dir, name, version) if cache_dir is not None else None
    if cache_file is not None and cache_file.is_file() and not refresh:
        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProbeError(f"invalid cached PyPI metadata {cache_file}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ProbeError(f"invalid cached PyPI metadata {cache_file}: top-level must be object")
        if payload.get("__probe_status__") == "not_found":
            return None
        return payload
    if offline:
        raise ProbeError(f"offline cache miss for {name}=={version} (expected {cache_file})")

    url = f"https://pypi.org/pypi/{name}/{version}/json"
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    last_error: Exception | None = None
    attempts = 3
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                raw = response.read()
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ProbeError(f"PyPI metadata for {name}=={version} is not a JSON object")
            if cache_file is not None:
                try:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(raw.decode("utf-8"), encoding="utf-8")
                except OSError as exc:
                    raise ProbeError(f"cannot write metadata cache {cache_file}: {exc}") from exc
            return payload
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                if cache_file is not None:
                    try:
                        cache_file.parent.mkdir(parents=True, exist_ok=True)
                        cache_file.write_text(
                            json.dumps({"__probe_status__": "not_found"}) + "\n",
                            encoding="utf-8",
                        )
                    except OSError:
                        pass
                return None
            if exc.code == 429 or 500 <= exc.code < 600:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(0.5 * (attempt + 1))
                    continue
            raise ProbeError(f"PyPI API HTTP {exc.code} for {name}=={version}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise ProbeError(f"PyPI API network error for {name}=={version}: {exc}") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProbeError(f"invalid PyPI JSON for {name}=={version}: {exc}") from exc
    raise ProbeError(f"PyPI API failed for {name}=={version}: {last_error}")


def load_platform_manifest(
    lock_path: Path, manifest_path: str | None
) -> tuple[set[str], str | None, dict[str, Any]]:
    path = Path(manifest_path) if manifest_path else lock_path.parent / "requirements.platform.json"
    if not path.is_file():
        if manifest_path:
            raise InvalidInputError(f"platform manifest not found: {path}")
        return set(), None, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InvalidInputError(f"cannot parse platform manifest {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InvalidInputError(f"platform manifest top-level must be an object: {path}")
    value = data.get("platform_specific_packages", [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidInputError(f"platform manifest platform_specific_packages must be string list: {path}")
    environments = data.get("environments")
    if not isinstance(environments, dict):
        environments = {}
    return set(value), path.name, environments


def load_platform_specific_pins(
    lock_path: Path, manifest_path: str | None
) -> tuple[set[str], str | None]:
    specific, source, _environments = load_platform_manifest(lock_path, manifest_path)
    return specific, source


def _match_environment(
    environments: dict[str, Any], target: str, python_version: str
) -> tuple[str, dict[str, Any]] | None:
    for env_id in sorted(environments):
        entry = environments[env_id]
        if not isinstance(entry, dict):
            continue
        if entry.get("python_version") != python_version:
            continue
        platform_name = entry.get("platform")
        machine = str(entry.get("machine", "")).lower()
        if target.startswith("win"):
            if platform_name == "win32" and target == f"win_{machine}":
                return env_id, entry
            continue
        if target.startswith("macosx_"):
            match = re.fullmatch(r"macosx_\d+_\d+_([a-z0-9_]+)", target)
            if match and platform_name == "darwin" and machine == match.group(1):
                return env_id, entry
            continue
        if target.startswith(("linux_", "manylinux", "musllinux")):
            if platform_name == "linux" and machine == target.rsplit("_", 1)[-1]:
                return env_id, entry
    return None


def _validated_env_pins(entry: dict[str, Any], env_id: str) -> dict[str, str] | None:
    raw = entry.get("pins")
    if not isinstance(raw, dict) or not raw:
        return None
    pins: dict[str, str] = {}
    for raw_name, raw_version in raw.items():
        if not isinstance(raw_name, str) or not isinstance(raw_version, str):
            raise InvalidInputError(f"platform manifest environments.{env_id}.pins must be string map")
        name = normalize_name(raw_name)
        if raw_name != name:
            raise InvalidInputError(
                f"platform manifest environments.{env_id}.pins name not canonical: {raw_name}"
            )
        if not raw_version or any(ch.isspace() for ch in raw_version):
            raise InvalidInputError(
                f"platform manifest environments.{env_id}.pins invalid version: {raw_version!r}"
            )
        pins[name] = raw_version
    return dict(sorted(pins.items()))


def build_report(
    pins: dict[str, str],
    targets: list[str],
    python_version: str,
    lock_path: Path,
    fetcher: Fetcher | None = None,
    platform_manifest: str | None = None,
) -> dict[str, Any]:
    platform_specific_pins, manifest_source, environments = load_platform_manifest(
        lock_path, platform_manifest
    )
    if fetcher is None:
        raise ProbeError("no metadata fetcher configured")
    target_specs: list[tuple[str, dict[str, str], set[str], str | None, str]] = []
    all_pins: dict[str, str] = {}
    for target in targets:
        target_pins = pins
        target_specific = platform_specific_pins
        env_id = None
        pin_source = "lockfile"
        matched = _match_environment(environments, target, python_version)
        if matched is not None:
            candidate_env_id, candidate_entry = matched
            env_pins = _validated_env_pins(candidate_entry, candidate_env_id)
            if env_pins is not None:
                target_pins = env_pins
                env_id = candidate_env_id
                pin_source = f"requirements.platform.json:environments.{candidate_env_id}"
                env_specific = candidate_entry.get("platform_specific_packages")
                if isinstance(env_specific, list) and all(
                    isinstance(item, str) for item in env_specific
                ):
                    target_specific = set(env_specific)
        all_pins.update(target_pins)
        target_specs.append(
            (target, target_pins, target_specific, env_id, pin_source)
        )
    payloads: dict[str, dict[str, Any] | None] = {}
    for name in sorted(all_pins):
        pin = f"{name}=={all_pins[name]}"
        try:
            payloads[pin] = fetcher(name, all_pins[name])
        except MetadataNotFound:
            payloads[pin] = None
    target_reports = []
    for target, target_pins, target_specific, env_id, pin_source in target_specs:
        report = probe_target(
            target_pins, payloads, target, python_version, target_specific
        )
        report["environment"] = env_id
        report["pin_source"] = pin_source
        target_reports.append(report)
    return {
        "schema_version": SCHEMA_VERSION,
        "lockfile": lock_path.name,
        "python_version": python_version,
        "targets": target_reports,
        "all_supported": all(report["supported"] for report in target_reports),
        "platform_specific_source": manifest_source,
    }


def render_human(report: dict[str, Any]) -> str:
    lines = [
        f"lockfile: {report['lockfile']} (python {report['python_version']})",
    ]
    for target in report["targets"]:
        lines.append(f"target: {target['target']}")
        lines.append(
            "  supported: "
            f"{'yes' if target['supported'] else 'no'}; "
            f"wheels={target['wheel_available']}/{target['total_pins']}; "
            f"pure_python={target['pure_python_count']}; "
            f"platform_specific_missing={len(target['platform_specific_missing'])}; "
            f"environment={target.get('environment') or '-'}; "
            f"pin_source={target.get('pin_source', 'lockfile')}"
        )
        if target["blockers"]:
            lines.append("  blockers:")
            for blocker in target["blockers"]:
                tags = ", ".join(blocker.get("available_wheel_platforms", [])) or "-"
                lines.append(
                    f"    - {blocker['pin']}: {blocker['reason']} "
                    f"(sdist={blocker.get('sdist_available')}, platforms={tags}, "
                    f"requires_python={blocker.get('requires_python')})"
                )
        lines.append(f"  recommended_action: {target['recommended_action']}")
    return "\n".join(lines) + "\n"


def build_parser() -> InputParser:
    parser = InputParser(
        description=(
            "Probe PyPI wheel availability for all requirements.lock pins on target platforms "
            "(no wheel downloads; deterministic JSON with --json)."
        )
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="probe PyPI JSON metadata (default mode; kept explicit for future modes)",
    )
    parser.add_argument(
        "--targets",
        default=DEFAULT_TARGETS,
        help=f"comma-separated target wheel platform tags (default: {DEFAULT_TARGETS})",
    )
    parser.add_argument("--python-version", default="3.12", help="target CPython MAJOR.MINOR (default: 3.12)")
    parser.add_argument("--lock", default="requirements.lock", help="path to requirements.lock")
    parser.add_argument(
        "--platform-manifest",
        default=None,
        help="path to requirements.platform.json (default: sibling of --lock, if present)",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="optional raw PyPI metadata cache dir (<dir>/pypi/<name>/<version>.json)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="use only cached metadata; missing cache entries fail closed (exit 2)",
    )
    parser.add_argument("--refresh", action="store_true", help="ignore existing metadata cache and refetch")
    parser.add_argument("--timeout", type=float, default=20.0, help="per-request timeout seconds (default: 20)")
    parser.add_argument("--json", action="store_true", help="emit deterministic JSON report")
    return parser


def parse_targets(raw: str) -> list[str]:
    targets: list[str] = []
    for item in raw.split(","):
        target = item.strip()
        if not target:
            continue
        validate_target(target)
        if target not in targets:
            targets.append(target)
    if not targets:
        raise InvalidInputError("--targets must contain at least one platform tag")
    return targets


def main(
    argv: list[str] | None = None,
    fetcher: Fetcher | None = None,
) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except InvalidInputError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 3

    try:
        try:
            python_match = PYTHON_VERSION_RE.fullmatch(args.python_version)
            if not python_match:
                raise InvalidInputError(f"invalid --python-version: {args.python_version!r} (expected MAJOR.MINOR)")
            major, minor = int(python_match.group(1)), int(python_match.group(2))
            if major != 3 or minor < 0:
                raise InvalidInputError(f"unsupported --python-version: {args.python_version!r}")
            args.python_version = f"{major}.{minor}"
            targets = parse_targets(args.targets)
            if args.timeout <= 0 or args.timeout != args.timeout:
                raise InvalidInputError("--timeout must be a positive number")
            if args.offline and args.refresh:
                raise InvalidInputError("--offline and --refresh are mutually exclusive")
            if args.offline and not args.cache_dir:
                raise InvalidInputError("--offline requires --cache-dir")
            lock_path = Path(args.lock)
            pins = parse_lock(lock_path)
        except InvalidInputError as exc:
            print(f"invalid input: {exc}", file=sys.stderr)
            return 3

        cache_dir = Path(args.cache_dir) if args.cache_dir else None
        if fetcher is None:
            def fetcher(name: str, version: str) -> dict[str, Any] | None:
                return fetch_pypi_json(
                    name,
                    version,
                    timeout=args.timeout,
                    cache_dir=cache_dir,
                    offline=args.offline,
                    refresh=args.refresh,
                )

        report = build_report(
            pins,
            targets,
            args.python_version,
            lock_path,
            fetcher=fetcher,
            platform_manifest=args.platform_manifest,
        )
    except ProbeError as exc:
        print(f"probe error: {exc}", file=sys.stderr)
        return 2
    except InvalidInputError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 3

    if args.json:
        sys.stdout.write(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        )
    else:
        sys.stdout.write(render_human(report))
    if report["all_supported"]:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
