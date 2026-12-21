#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线生成 requirements.lock 的制品哈希与平台标记清单（仅标准库，不访问网络）。

输入：
- --lock：requirements.lock（规范名 name==version 精确 pin）
- --cache-dir：pip HTTP 缓存目录（http-v2/**/*.body）或 wheelhouse（*.whl / sdist）
- --site-packages：已安装 site-packages（读取 *.dist-info/METADATA 与 WHEEL）

输出（确定性 JSON：sort_keys + 2 空格缩进 + 末尾换行，无时间戳）：
- --output：requirements.hashes.json，记录缓存中匹配 pin 的制品 sha256 / 文件名 / 来源，
  unhashed pin 列表，以及每环境 pins 映射（schema v2 支持每环境不同 pin 集）。
- --platform-output：requirements.platform.json，记录受支持环境矩阵（supported_environments/
  python_version/platform/machine/requires_python）、各 pin 的 wheel 平台标签、是否纯 Python、
  Requires-Python、平台特定包清单、非支持平台原因/wheelhouse 动作与非 extra 条件环境依赖标记；
  schema v2 每环境条目含 pins/packages，Windows x64 为受支持环境（marker-aware pin 集）。
- --markers-output：requirements.markers.json，从平台清单派生确定性 PEP 508 环境 marker 视图，
  覆盖全部环境 pins（纯 Python 与平台特定包分别给出 marker，并附带条件依赖 marker）。
- --hashed-output：requirements.hashed.lock（默认 requirements.hashes.json 同目录的
  requirements.hashed.lock），pip `--require-hashes` 可安装的确定性 hashed lock；每个 pin
  至少一个 `--hash=sha256:<64hex>`（artifacts.sha256 支持字符串或字符串列表），仅声明
  受支持平台（默认从 requirements.platform.json 读取，缺失时按当前解释器推导）；v2 环境
  条目声明 pins 时按该环境 pin 集生成（如 cp312-win_amd64 排除 uvloop、加入 colorama/tzdata）。
  也可用 `--hashes-input` 在不访问 pip 缓存的情况下仅从现有 hashes JSON 重生成。

本脚本只读取缓存与已安装元数据，不修改/删除任何缓存文件，不执行 pip install/upgrade/download。
"""

from __future__ import annotations

import argparse
import copy
import email
import hashlib
import json
import os
import platform
import re
import sys
import sysconfig
import tarfile
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (1, 2)
LOCK_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)$")
META_NAME_RE = re.compile(r"^[-_.A-Za-z0-9]+$")
KNOWN_ENVIRONMENTS = ("darwin", "linux", "win32")
PRIMARY_HASHED_LOCK = "requirements.hashed.lock"

# Accepted target platform tags per supported environment (sorted, deterministic).
ENVIRONMENT_PLATFORM_TAGS: dict[str, list[str]] = {
    "cp312-linux-x86_64": [
        "linux_x86_64",
        "manylinux2014_x86_64",
        "manylinux_2_17_x86_64",
        "manylinux_2_28_x86_64",
        "manylinux_2_34_x86_64",
    ],
    "cp312-linux-aarch64": [
        "linux_aarch64",
        "manylinux2014_aarch64",
        "manylinux_2_17_aarch64",
        "manylinux_2_28_aarch64",
    ],
    "cp312-macosx_11_0_arm64": [
        "macosx_11_0_arm64",
        "macosx_11_0_universal2",
    ],
    "cp312-win_amd64": [
        "win_amd64",
    ],
}
# Windows x64 is a supported environment with its own marker-aware pin set
# (uvloop is excluded by upstream markers on Windows; colorama/tzdata are
# Windows-only conditional dependencies required by pytest/kombu/psycopg/tzlocal).
DEFAULT_BLOCKED_ENVIRONMENTS: dict[str, dict[str, Any]] = {}


def hashed_lock_filename(environment_id: str, primary_environment: str | None = None) -> str:
    if primary_environment is None or environment_id == primary_environment:
        return PRIMARY_HASHED_LOCK
    return f"requirements.{environment_id}.hashed.lock"


def environment_platform_tags(environment_id: str, platform_name: str, machine: str) -> list[str]:
    if environment_id in ENVIRONMENT_PLATFORM_TAGS:
        return list(ENVIRONMENT_PLATFORM_TAGS[environment_id])
    if platform_name == "linux":
        return sorted(
            [f"linux_{machine}", f"manylinux2014_{machine}", f"manylinux_2_17_{machine}"]
        )
    if platform_name == "darwin":
        return sorted([f"macosx_11_0_{machine}", "macosx_11_0_universal2"])
    if platform_name == "win32":
        return [f"win_{machine}"]
    return ["any"]


def default_blocked_environments() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_BLOCKED_ENVIRONMENTS)


def hash_coverage(total_pins: int, hashed_pins: int, unhashed_pins: int) -> dict[str, int]:
    return {
        "hashed_pins": hashed_pins,
        "total_pins": total_pins,
        "unhashed_pins": unhashed_pins,
    }


def normalize_environment_marker(marker: str) -> str:
    """把元数据 marker 规范到允许的环境变量集合（仅替换等价别名）。"""
    normalized = re.sub(r"\bplatform_python_implementation\b", "implementation_name", marker)
    if normalized != marker:
        normalized = re.sub(
            r"(?P<quote>['\"])PyPy(?P=quote)",
            lambda match: f"{match.group('quote')}pypy{match.group('quote')}",
            normalized,
        )
        normalized = re.sub(
            r"(?P<quote>['\"])CPython(?P=quote)",
            lambda match: f"{match.group('quote')}cpython{match.group('quote')}",
            normalized,
        )
    return normalized


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def parse_lock(path: Path) -> dict[str, str]:
    """解析 requirements.lock 为 {规范名: 版本}；拒绝非精确/带 marker/本地条目。"""
    if not path.is_file():
        raise SystemExit(f"缺少 lock 文件：{path}")
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-", "git+", "file:", "http:", "https:")) or " @ " in line:
            raise SystemExit(f"{path}:{lineno} 含本地/可编辑/URL 条目：{line}")
        match = LOCK_PIN_RE.fullmatch(line)
        if not match:
            raise SystemExit(f"{path}:{lineno} 非精确锁定行（需 name==version，无 marker）：{line}")
        name = normalize_name(match.group(1))
        if match.group(1) != name:
            raise SystemExit(f"{path}:{lineno} 包名未规范化：{match.group(1)}")
        if name in pins:
            raise SystemExit(f"{path}:{lineno} 重复包：{name}")
        pins[name] = match.group(2)
    if not pins:
        raise SystemExit(f"{path} 不含任何锁定包")
    return pins


def generated_on() -> dict[str, str]:
    return {
        "implementation": platform.python_implementation(),
        "platform": sys.platform,
        "python_version": platform.python_version(),
    }


def deterministic_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _metadata_headers(text: str) -> email.message.Message:
    return email.message_from_string(text)


def _parse_wheel_metadata(path: Path) -> tuple[str, str, list[str], str] | None:
    """返回 (规范包名, 版本, WHEEL tag 列表, 推导文件名)；不是 wheel 则 None。"""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            metadata_names = [n for n in names if n.endswith(".dist-info/METADATA")]
            if not metadata_names:
                return None
            metadata = archive.read(sorted(metadata_names)[0]).decode("utf-8", "replace")
            msg = _metadata_headers(metadata)
            raw_name = (msg.get("Name") or "").strip()
            version = (msg.get("Version") or "").strip()
            if not raw_name or not version or not META_NAME_RE.fullmatch(raw_name):
                return None
            name = normalize_name(raw_name)
            tags: list[str] = []
            wheel_names = [n for n in names if n.endswith(".dist-info/WHEEL")]
            if wheel_names:
                wheel_text = archive.read(sorted(wheel_names)[0]).decode("utf-8", "replace")
                for line in wheel_text.splitlines():
                    if line.lower().startswith("tag:"):
                        tag = line.split(":", 1)[1].strip()
                        if tag:
                            tags.append(tag)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        return None
    filename = _derived_wheel_filename(name, version, tags)
    return name, version, tags, filename


def _parse_sdist_metadata(path: Path) -> tuple[str, str, str] | None:
    """返回 (规范包名, 版本, 推导文件名)；不是可识别 sdist 则 None。"""
    try:
        with tarfile.open(path, "r:*") as archive:
            members = archive.getmembers()
            candidates = [
                member
                for member in members
                if member.isfile()
                and (
                    member.name == "PKG-INFO"
                    or member.name.endswith("/PKG-INFO")
                    or member.name.endswith(".egg-info/PKG-INFO")
                )
            ]
            if not candidates:
                return None
            member = min(candidates, key=lambda item: item.name.count("/"))
            extracted = archive.extractfile(member)
            if extracted is None:
                return None
            metadata = extracted.read().decode("utf-8", "replace")
            msg = _metadata_headers(metadata)
            raw_name = (msg.get("Name") or "").strip()
            version = (msg.get("Version") or "").strip()
            if not raw_name or not version or not META_NAME_RE.fullmatch(raw_name):
                return None
            name = normalize_name(raw_name)
            top = member.name.split("/", 1)[0] if "/" in member.name else f"{name}-{version}"
            filename = f"{top}.tar.gz"
    except (OSError, tarfile.TarError, KeyError, ValueError):
        return None
    return name, version, filename


def _derived_wheel_filename(name: str, version: str, tags: list[str]) -> str:
    """由 dist-info 元数据确定性重建 wheel 文件名（不依赖缓存随机路径）。"""
    triples = [tag.split("-") for tag in tags if len(tag.split("-")) == 3]
    if triples:
        python_tags = list(dict.fromkeys(item[0] for item in triples))
        abi_tags = list(dict.fromkeys(item[1] for item in triples))
        platform_tags = list(dict.fromkeys(item[2] for item in triples))
        tag_part = (
            ".".join(python_tags) + "-" + ".".join(abi_tags) + "-" + ".".join(platform_tags)
        )
    else:
        tag_part = "py3-none-any"
    dist = name.replace("-", "_")
    return f"{dist}-{version}-{tag_part}.whl"


def _candidate_files(cache_dir: Path) -> list[Path]:
    """确定性枚举缓存目录下的候选制品文件（只读）。"""
    suffixes = (".body", ".whl", ".zip", ".tar.gz", ".tgz")
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(cache_dir):
        dirnames.sort()
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if not path.is_file() or path.is_symlink():
                continue
            if filename.endswith(suffixes):
                result.append(path)
    result.sort(key=lambda item: item.as_posix())
    return result


def scan_cache_artifacts_all(
    cache_dir: Path, pins: dict[str, str]
) -> tuple[dict[str, list[dict[str, str]]], list[str]]:
    """扫描缓存/wheelhouse，返回每个 pin 的全部缓存制品（按确定性规则排序）。

    同名同版本若存在多个不同制品，按 (wheel 优先, 文件名, sha256) 排序；
    相同 sha256 的重复缓存条目去重。键为规范 `name==version`，输出已排序。
    """
    if not cache_dir.is_dir():
        raise SystemExit(f"缓存/wheelhouse 目录不存在：{cache_dir}")
    candidates: dict[str, set[tuple[int, str, str]]] = {}
    seen: set[tuple[str, str, str]] = set()
    for path in _candidate_files(cache_dir):
        parsed_wheel = _parse_wheel_metadata(path)
        if parsed_wheel is not None:
            name, version, _tags, filename = parsed_wheel
            kind_rank = 0
            source_key = f"wheel|{name}|{version}|{filename}"
        else:
            parsed_sdist = _parse_sdist_metadata(path)
            if parsed_sdist is None:
                continue
            name, version, filename = parsed_sdist
            kind_rank = 1
            source_key = f"sdist|{name}|{version}|{filename}"
        locked_version = pins.get(name)
        if locked_version is None or locked_version != version:
            continue
        sha256 = _sha256_file(path)
        dedupe = (source_key, sha256, name)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        key = f"{name}=={version}"
        candidates.setdefault(key, set()).add((kind_rank, filename, sha256))

    artifacts: dict[str, list[dict[str, str]]] = {}
    unhashed: list[str] = []
    for name in sorted(pins):
        key = f"{name}=={pins[name]}"
        options = sorted(candidates.get(key, set()))
        if not options:
            unhashed.append(key)
            continue
        artifacts[key] = [
            {"filename": filename, "sha256": sha256, "source": "pip-cache"}
            for _rank, filename, sha256 in options
        ]
    return dict(sorted(artifacts.items())), sorted(unhashed)


def scan_cache_artifacts(cache_dir: Path, pins: dict[str, str]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """扫描缓存/wheelhouse，返回 (artifacts, unhashed)。

    同名同版本若存在多个不同制品，按 (wheel 优先, 文件名, sha256) 确定性择一；
    相同 sha256 的重复缓存条目去重。键为规范 `name==version`，输出已排序。
    """
    all_artifacts, unhashed = scan_cache_artifacts_all(cache_dir, pins)
    artifacts = {
        key: options[0]
        for key, options in all_artifacts.items()
        if options
    }
    return dict(sorted(artifacts.items())), unhashed


def _parse_installed_package(
    dist_info: Path,
) -> tuple[str, str, list[str], str | None, list[dict[str, str]]] | None:
    metadata_path = dist_info / "METADATA"
    if not metadata_path.is_file():
        return None
    msg = _metadata_headers(metadata_path.read_text(encoding="utf-8", errors="replace"))
    raw_name = (msg.get("Name") or "").strip()
    version = (msg.get("Version") or "").strip()
    if not raw_name or not version or not META_NAME_RE.fullmatch(raw_name):
        return None
    name = normalize_name(raw_name)

    tags: list[str] = []
    wheel_path = dist_info / "WHEEL"
    if wheel_path.is_file():
        for line in wheel_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("tag:"):
                tag = line.split(":", 1)[1].strip()
                if tag:
                    tags.append(tag)

    requires_python = (msg.get("Requires-Python") or "").strip() or None
    conditionals: set[tuple[str, str]] = set()
    for raw_req in msg.get_all("Requires-Dist") or []:
        if ";" not in raw_req:
            continue
        requirement, marker = raw_req.split(";", 1)
        requirement = requirement.strip()
        marker = marker.strip()
        if not requirement or not marker:
            continue
        if re.search(r"\bextra\b", marker):
            continue
        conditionals.add((requirement, normalize_environment_marker(marker)))
    sorted_conditionals = [
        {"marker": marker, "requirement": requirement}
        for requirement, marker in sorted(conditionals)
    ]
    return name, version, tags, requires_python, sorted_conditionals


def _platform_tags_from_wheel_tags(tags: list[str]) -> tuple[list[str], bool]:
    triples = [tuple(tag.split("-")) for tag in tags if len(tag.split("-")) == 3]
    if not triples:
        return ["any"], True
    platform_tags = sorted({parts[2] for parts in triples})
    pure_python = all(parts[1] == "none" and parts[2] == "any" for parts in triples)
    if pure_python:
        return ["any"], True
    non_any = [tag for tag in platform_tags if tag != "any"]
    return sorted(non_any or platform_tags), False


def _environment_for_platform_tags(platform_tags: list[str], pure_python: bool) -> str:
    if pure_python:
        return "any"
    joined = " ".join(platform_tags)
    if any(
        token in joined for token in ("manylinux", "musllinux", "linux_")
    ) or any(tag.startswith("linux") for tag in platform_tags):
        return "linux"
    if any(tag.startswith("macosx") for tag in platform_tags):
        return "darwin"
    if any(tag.startswith("win") for tag in platform_tags):
        return "win32"
    return "source"


def detect_supported_matrix() -> dict[str, Any]:
    """从当前解释器派生显式受支持环境矩阵（CPython 3.12 / Linux x86_64）。"""
    implementation = platform.python_implementation().lower()
    prefix = "cp" if implementation == "cpython" else implementation
    major, minor = sys.version_info[:2]
    python_version = f"{major}.{minor}"
    sys_platform = sys.platform
    machine = platform.machine()
    compact = f"{major}{minor}"
    environment_id = f"{prefix}{compact}-{sys_platform}-{machine}"
    return {
        "machine": machine,
        "platform": sys_platform,
        "python_version": python_version,
        "requires_python": f">={python_version},<{major}.{minor + 1}",
        "supported_environments": [environment_id],
    }


def _load_existing_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"{path} JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path} 顶层必须为对象")
    return data


def _merged_blocked_environments(existing: dict[str, Any] | None) -> dict[str, Any]:
    blocked = default_blocked_environments()
    if isinstance(existing, dict) and isinstance(existing.get("blocked_environments"), dict):
        for env_name, entry in existing["blocked_environments"].items():
            if isinstance(env_name, str) and isinstance(entry, dict):
                blocked[env_name] = entry
    return dict(sorted(blocked.items()))


def _package_coverage(packages: dict[str, Any]) -> dict[str, int]:
    pure = sum(
        1 for entry in packages.values() if isinstance(entry, dict) and entry.get("pure_python") is True
    )
    return {
        "platform_specific_pins": len(packages) - pure,
        "pure_python_pins": pure,
        "total_pins": len(packages),
        "wheel_pins": len(packages),
    }


def build_platform_manifest(
    lock_path: Path,
    site_packages: Path,
    existing_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pins = parse_lock(lock_path)
    if not site_packages.is_dir():
        raise SystemExit(f"site-packages 目录不存在：{site_packages}")
    installed: dict[str, tuple[str, str, list[str], str | None, list[dict[str, str]]]] = {}
    for dist_info in sorted(site_packages.glob("*.dist-info")):
        if not dist_info.is_dir():
            continue
        parsed = _parse_installed_package(dist_info)
        if parsed is None:
            continue
        name, _version, _tags, _requires_python, _conditionals = parsed
        installed[name] = parsed

    packages: dict[str, dict[str, Any]] = {}
    for name in sorted(pins):
        version = pins[name]
        parsed = installed.get(name)
        if parsed is None:
            raise SystemExit(f"site-packages 缺少已锁定包元数据：{name}=={version}")
        installed_name, installed_version, tags, requires_python, conditionals = parsed
        if installed_name != name or installed_version != version:
            raise SystemExit(
                f"site-packages 元数据版本不匹配：期望 {name}=={version}，"
                f"实际 {installed_name}=={installed_version}"
            )
        platform_tags, pure_python = _platform_tags_from_wheel_tags(tags)
        environment = _environment_for_platform_tags(platform_tags, pure_python)
        packages[f"{name}=={version}"] = {
            "conditional_requirements": conditionals,
            "environment": environment,
            "platform_tags": platform_tags,
            "pure_python": pure_python,
            "requires_python": requires_python,
        }

    matrix = detect_supported_matrix()
    primary_env = matrix["supported_environments"][0]
    primary_platform = matrix["platform"]
    platform_specific_packages = sorted(
        key for key, entry in packages.items() if not entry["pure_python"]
    )
    primary_coverage = _package_coverage(packages)
    primary_env_entry = {
        "coverage": primary_coverage,
        "hashed_lock": PRIMARY_HASHED_LOCK,
        "implementation": "cpython",
        "machine": matrix["machine"],
        "packages": packages,
        "pins": {name: pins[name] for name in sorted(pins)},
        "platform": primary_platform,
        "platform_specific_packages": platform_specific_packages,
        "platform_tags": environment_platform_tags(
            primary_env, primary_platform, matrix["machine"]
        ),
        "python_version": matrix["python_version"],
        "requires_python": matrix["requires_python"],
    }
    environments: dict[str, Any] = {}
    if isinstance(existing_manifest, dict) and isinstance(
        existing_manifest.get("environments"), dict
    ):
        for env_id, env_entry in existing_manifest["environments"].items():
            if env_id != primary_env and isinstance(env_id, str) and isinstance(env_entry, dict):
                environments[env_id] = env_entry
    environments[primary_env] = primary_env_entry
    environments = dict(sorted(environments.items()))
    supported_environments = list(environments)
    supported_platforms = {
        entry.get("platform")
        for entry in environments.values()
        if isinstance(entry, dict) and isinstance(entry.get("platform"), str)
    }

    unsupported_platforms_reason = {
        env_name: (
            f"{env_name} is not represented in the supported dependency matrix "
            f"({', '.join(supported_environments)}); it has no wheel/hash proof "
            f"in requirements.hashes.json"
        )
        for env_name in KNOWN_ENVIRONMENTS
        if env_name not in supported_platforms
    }
    required_wheelhouse_actions = {
        env_name: (
            f"provide a {env_name} wheelhouse covering all platform_specific_packages, "
            f"regenerate requirements.hashes.json / requirements.platform.json / "
            f"requirements.markers.json on {env_name} CPython {matrix['python_version']}, "
            f"and add the resulting environment id to supported_environments"
        )
        for env_name in KNOWN_ENVIRONMENTS
        if env_name not in supported_platforms
    }
    environment_markers = {
        "darwin": {
            "notes": "pure-Python pins are portable; platform-specific pins need macOS wheels/hashes (macosx_11_0_arm64 supported via cp312-macosx_11_0_arm64)",
            "supported": "darwin" in supported_platforms,
            "wheel_tags": ["any", "macosx*"],
        },
        "linux": {
            "notes": (
                "hashed artifacts in requirements.hashes.json target this platform; "
                "platform-specific pins need Linux wheels matching their platform tags"
            ),
            "supported": "linux" in supported_platforms,
            "wheel_tags": ["any", "manylinux*"],
        },
        "win32": {
            "notes": (
                "Windows x64 supported via cp312-win_amd64 with its own marker-aware pin set: "
                "uvloop is excluded (upstream marker sys_platform != win32) and Windows "
                "conditional dependencies colorama/tzdata are pinned; binary pins use "
                "win_amd64 wheels"
            ),
            "supported": "win32" in supported_platforms,
            "wheel_tags": ["any", "win*"],
        },
    }
    blocked = _merged_blocked_environments(existing_manifest)
    return {
        "blocked_environments": blocked,
        "coverage": primary_coverage,
        "environment_markers": environment_markers,
        "environments": environments,
        "generated_on": generated_on(),
        "lock_platform_neutral": True,
        "lockfile": "requirements.lock",
        "machine": matrix["machine"],
        "packages": packages,
        "platform": matrix["platform"],
        "platform_specific_packages": platform_specific_packages,
        "primary_environment": primary_env,
        "python_version": matrix["python_version"],
        "required_wheelhouse_actions": required_wheelhouse_actions,
        "requires_python": matrix["requires_python"],
        "schema_version": SCHEMA_VERSION,
        "supported_environments": supported_environments,
        "unsupported_platforms_reason": unsupported_platforms_reason,
    }


def _marker_packages(
    platform_packages: dict[str, Any], python_version: str, platform_name: str, machine: str
) -> dict[str, Any]:
    pure_marker = f'python_version == "{python_version}"'
    platform_marker = (
        f'sys_platform == "{platform_name}" and '
        f'platform_machine == "{machine}" and '
        f'python_version == "{python_version}"'
    )
    packages: dict[str, dict[str, Any]] = {}
    for key in sorted(platform_packages):
        entry = platform_packages[key]
        packages[key] = {
            "conditional_requirements": entry["conditional_requirements"],
            "marker": pure_marker if entry["pure_python"] else platform_marker,
            "pure_python": entry["pure_python"],
        }
    return packages


def build_markers_manifest(platform_manifest: dict[str, Any]) -> dict[str, Any]:
    """从平台清单派生确定性 PEP 508 环境 marker 视图（覆盖全部锁 pin 与各受支持环境）。"""
    python_version = platform_manifest["python_version"]
    platform_name = platform_manifest["platform"]
    machine = platform_manifest["machine"]
    packages = _marker_packages(
        platform_manifest["packages"], python_version, platform_name, machine
    )
    environments: dict[str, Any] = {}
    raw_environments = platform_manifest.get("environments")
    if isinstance(raw_environments, dict):
        for env_id in sorted(raw_environments):
            entry = raw_environments[env_id]
            if not isinstance(entry, dict):
                continue
            env_platform = entry.get("platform", platform_name)
            env_machine = entry.get("machine", machine)
            env_python = entry.get("python_version", python_version)
            env_packages = entry.get("packages")
            if not isinstance(env_packages, dict):
                env_packages = platform_manifest["packages"]
            env_pins = entry.get("pins")
            if not isinstance(env_pins, dict):
                env_pins = {}
                for key in sorted(env_packages):
                    if isinstance(key, str) and "==" in key:
                        name, version = key.split("==", 1)
                        env_pins[name] = version
            environments[env_id] = {
                "machine": env_machine,
                "packages": _marker_packages(
                    env_packages, env_python, env_platform, env_machine
                ),
                "pins": {name: env_pins[name] for name in sorted(env_pins)},
                "platform": env_platform,
                "python_version": env_python,
            }
    if not environments:
        environments = {
            platform_manifest.get("primary_environment")
            or platform_manifest["supported_environments"][0]: {
                "machine": machine,
                "packages": packages,
                "pins": {
                    name: version
                    for name, version in sorted(
                        (key.split("==", 1) for key in platform_manifest["packages"])
                    )
                },
                "platform": platform_name,
                "python_version": python_version,
            }
        }
    supported = sorted(platform_manifest["supported_environments"])
    return {
        "environments": environments,
        "generated_on": generated_on(),
        "lockfile": "requirements.lock",
        "packages": packages,
        "primary_environment": platform_manifest.get("primary_environment")
        or supported[0],
        "schema_version": SCHEMA_VERSION,
        "supported_environments": supported,
    }


def build_hashes_manifest(
    lock_path: Path, cache_dir: Path, existing_manifest: dict[str, Any] | None = None
) -> dict[str, Any]:
    pins = parse_lock(lock_path)
    artifacts, unhashed = scan_cache_artifacts(cache_dir, pins)
    matrix = detect_supported_matrix()
    primary_env = matrix["supported_environments"][0]
    primary_entry = {
        "artifacts": artifacts,
        "coverage": hash_coverage(len(pins), len(artifacts), len(unhashed)),
        "hashed_lock": PRIMARY_HASHED_LOCK,
        "implementation": "cpython",
        "machine": matrix["machine"],
        "pins": {name: pins[name] for name in sorted(pins)},
        "platform": matrix["platform"],
        "platform_tags": environment_platform_tags(
            primary_env, matrix["platform"], matrix["machine"]
        ),
        "python_version": matrix["python_version"],
        "requires_python": matrix["requires_python"],
        "source": "pip-cache",
        "unhashed": unhashed,
    }
    environments: dict[str, Any] = {}
    if isinstance(existing_manifest, dict) and isinstance(
        existing_manifest.get("environments"), dict
    ):
        for env_id, env_entry in existing_manifest["environments"].items():
            if env_id != primary_env and isinstance(env_id, str) and isinstance(env_entry, dict):
                environments[env_id] = env_entry
    environments[primary_env] = primary_entry
    environments = dict(sorted(environments.items()))
    supported_environments = list(environments)
    return {
        "artifacts": artifacts,
        "blocked_environments": _merged_blocked_environments(existing_manifest),
        "coverage": primary_entry["coverage"],
        "environments": environments,
        "generated_on": generated_on(),
        "lockfile": "requirements.lock",
        "primary_environment": primary_env,
        "schema_version": SCHEMA_VERSION,
        "supported_environments": supported_environments,
        "unhashed": unhashed,
    }


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _pin_hashes(key: str, entry: Any) -> list[str]:
    """从 hashes 条目提取确定性排序的 sha256 列表（兼容字符串与列表）。"""
    if not isinstance(entry, dict):
        raise SystemExit(f"{key} 哈希条目必须为对象")
    raw = entry.get("sha256")
    if isinstance(raw, str):
        values = [raw]
    elif isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
        values = list(raw)
    else:
        raise SystemExit(f"{key} sha256 必须为 64 位小写十六进制字符串或非空字符串列表：{raw!r}")
    for value in values:
        if not SHA256_RE.fullmatch(value):
            raise SystemExit(f"{key} sha256 非法（需 64 位小写十六进制）：{value!r}")
    hashes = sorted(set(values))
    if not hashes:
        raise SystemExit(f"{key} 缺少 sha256 哈希")
    return hashes


def resolve_supported_environments(
    lock_path: Path, platform_manifest: dict[str, Any] | None = None
) -> list[str]:
    """确定 hashed lock 声明的受支持环境（优先显式 platform 清单，其次 lock 同目录清单）。"""
    manifest = platform_manifest
    if manifest is None:
        candidate = lock_path.parent / "requirements.platform.json"
        if candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{candidate} JSON 解析失败：{exc}") from exc
            if isinstance(loaded, dict):
                manifest = loaded
    if isinstance(manifest, dict):
        supported = manifest.get("supported_environments")
        if (
            isinstance(supported, list)
            and supported
            and all(isinstance(item, str) and item.strip() for item in supported)
        ):
            return list(supported)
    return list(detect_supported_matrix()["supported_environments"])


def build_hashed_lock(
    pins: dict[str, str],
    hashes_manifest: dict[str, Any],
    supported_environments: list[str],
    *,
    environment: str | None = None,
    lock_filename: str | None = None,
) -> str:
    """从 lock pins + hashes JSON 生成确定性 pip hashed requirements 文本。"""
    environments = list(supported_environments)
    if not environments or not all(isinstance(item, str) and item.strip() for item in environments):
        raise SystemExit("supported_environments 必须为非空字符串列表")
    primary_env = hashes_manifest.get("primary_environment")
    if not isinstance(primary_env, str) or primary_env not in environments:
        primary_env = environments[0]
    env_name = environment or primary_env
    if env_name not in environments:
        raise SystemExit(
            f"环境 {env_name!r} 不在 supported_environments {environments} 中"
        )
    environments_map = hashes_manifest.get("environments")
    env_entry: dict[str, Any] = {}
    if isinstance(environments_map, dict) and isinstance(environments_map.get(env_name), dict):
        env_entry = environments_map[env_name]
        artifacts = env_entry.get("artifacts")
        unhashed = env_entry.get("unhashed", [])
    elif env_name == primary_env:
        artifacts = hashes_manifest.get("artifacts")
        unhashed = hashes_manifest.get("unhashed", [])
    else:
        raise SystemExit(f"hashes 清单缺少环境 {env_name} 的 artifacts")
    if not isinstance(artifacts, dict):
        raise SystemExit("hashes 清单缺少 artifacts 对象")
    if not isinstance(unhashed, list):
        raise SystemExit("hashes 清单 unhashed 必须为列表")
    effective_pins = pins
    env_pins = env_entry.get("pins")
    if isinstance(env_pins, dict) and env_pins:
        normalized_env_pins: dict[str, str] = {}
        for raw_name, raw_version in env_pins.items():
            if not isinstance(raw_name, str) or not isinstance(raw_version, str):
                raise SystemExit(f"环境 {env_name} pins 必须为 name->version 字符串映射")
            normalized_env_pins[normalize_name(raw_name)] = raw_version
        effective_pins = normalized_env_pins
    lock_name = lock_filename or hashed_lock_filename(env_name, primary_env)
    lines: list[str] = [
        f"# Hashed Python dependency lock for supported platform {env_name}.",
        "# Install with hash verification:",
        f"#   pip install --require-hashes -r {lock_name}",
        "# Generated by scripts/ci/generate-requirements-hashes.py from requirements.lock and",
        "# requirements.hashes.json; do not edit manually (deterministic, no timestamps).",
        f"# Artifact hashes are only proven for supported environment(s): {env_name}.",
        "# Other platforms fail closed here: provide a platform wheelhouse, regenerate",
        "# requirements.hashes.json / requirements.platform.json / requirements.markers.json,",
        "# then regenerate this file for the new supported environment.",
    ]
    base_pins = pins
    if isinstance(environments_map, dict):
        primary_entry = environments_map.get(primary_env)
        if isinstance(primary_entry, dict) and isinstance(primary_entry.get("pins"), dict):
            primary_pins = primary_entry["pins"]
            if all(isinstance(k, str) and isinstance(v, str) for k, v in primary_pins.items()):
                base_pins = {
                    normalize_name(name): version for name, version in primary_pins.items()
                }
    if effective_pins != base_pins:
        only_env = sorted(set(effective_pins) - set(base_pins))
        only_lock = sorted(set(base_pins) - set(effective_pins))
        changed_versions = sorted(
            name
            for name in set(effective_pins) & set(base_pins)
            if effective_pins[name] != base_pins[name]
        )
        lines.append(
            f"# Environment pin set differs from requirements.lock: "
            f"+{','.join(only_env) or '-'} -{','.join(only_lock) or '-'} "
            f"version_overrides={','.join(changed_versions) or '-'} "
            f"({len(effective_pins)} environment pins)."
        )
    pin_lines: list[str] = []
    hash_count = 0
    for name in sorted(effective_pins):
        version = effective_pins[name]
        key = f"{name}=={version}"
        if key in unhashed:
            raise SystemExit(f"无法生成 hashed lock：pin 缺少哈希（unhashed）：{key}")
        if key not in artifacts:
            raise SystemExit(f"无法生成 hashed lock：hashes 清单缺少 pin：{key}")
        hashes = _pin_hashes(key, artifacts[key])
        hash_count += len(hashes)
        if len(hashes) == 1:
            pin_lines.append(f"{key} \\\n    --hash=sha256:{hashes[0]}")
        else:
            continuation = " \\\n".join(f"    --hash=sha256:{value}" for value in hashes)
            pin_lines.append(f"{key} \\\n{continuation}")
    lines.append(
        f"# Source lock: requirements.lock ({len(effective_pins)} pinned packages, "
        f"{hash_count} sha256 hash entries)."
    )
    lines.append("")
    lines.extend(pin_lines)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="离线生成 requirements.lock 的制品哈希与平台标记清单（确定性、仅标准库）"
    )
    parser.add_argument("--lock", default="requirements.lock", help="requirements.lock 路径")
    parser.add_argument("--cache-dir", default=None, help="pip 缓存目录或 wheelhouse（只读）")
    parser.add_argument("--output", default=None, help="输出 requirements.hashes.json 路径")
    parser.add_argument("--platform-output", default=None, help="输出 requirements.platform.json 路径")
    parser.add_argument("--markers-output", default=None, help="输出 requirements.markers.json 路径")
    parser.add_argument(
        "--hashed-output",
        default=None,
        help=(
            "输出 requirements.hashed.lock 路径（默认：--output 同目录 requirements.hashed.lock，"
            "即仓库标准路径 requirements.hashed.lock）"
        ),
    )
    parser.add_argument(
        "--hashes-input",
        default=None,
        help="仅重生成 hashed lock 时读取的现有 requirements.hashes.json 路径",
    )
    parser.add_argument(
        "--site-packages",
        default=None,
        help="生成平台清单时读取的已安装 dist-info 目录（默认当前解释器 purelib）",
    )
    parser.add_argument(
        "--environment",
        default=None,
        help="生成 hashed lock 时选择的环境 id（默认 primary_environment）",
    )
    args = parser.parse_args(argv)

    if args.output is not None and not args.cache_dir:
        parser.error("--output 需要同时提供 --cache-dir")
    if args.output is None and args.cache_dir is not None:
        parser.error("--cache-dir 需要同时提供 --output（或显式省略以仅生成平台清单）")
    if (
        args.cache_dir is None
        and args.platform_output is None
        and args.markers_output is None
        and args.hashed_output is None
    ):
        parser.error(
            "至少提供 --cache-dir/--output、--platform-output、--markers-output "
            "或 --hashed-output 之一"
        )

    lock_path = Path(args.lock)
    pins = parse_lock(lock_path)
    hashes_manifest: dict[str, Any] | None = None
    if args.cache_dir is not None:
        cache_dir = Path(args.cache_dir)
        output = Path(args.output or "requirements.hashes.json")
        hashes_manifest = build_hashes_manifest(
            lock_path, cache_dir, existing_manifest=_load_existing_json(output)
        )
        output.write_text(deterministic_json(hashes_manifest), encoding="utf-8")
        hashed = len(hashes_manifest["artifacts"])
        total = len(pins)
        unhashed = hashes_manifest["unhashed"]
        print(
            f"wrote {output} (hashed {hashed}/{total} pinned packages; "
            f"unhashed={len(unhashed)})"
        )
        if unhashed:
            print("unhashed pins: " + ", ".join(unhashed))

    platform_manifest: dict[str, Any] | None = None
    if args.platform_output is not None or args.markers_output is not None:
        site_packages = (
            Path(args.site_packages)
            if args.site_packages
            else Path(sysconfig.get_path("purelib"))
        )
        existing_platform = _load_existing_json(lock_path.parent / "requirements.platform.json")
        platform_manifest = build_platform_manifest(
            lock_path, site_packages, existing_manifest=existing_platform
        )
        if args.platform_output is not None:
            platform_output = Path(args.platform_output)
            platform_output.write_text(deterministic_json(platform_manifest), encoding="utf-8")
            packages = platform_manifest["packages"]
            pure = sum(1 for entry in packages.values() if entry["pure_python"])
            print(
                f"wrote {platform_output} ({len(packages)} packages; "
                f"pure_python={pure}; platform_specific={len(packages) - pure})"
            )
        if args.markers_output is not None:
            markers_manifest = build_markers_manifest(platform_manifest)
            markers_output = Path(args.markers_output)
            markers_output.write_text(deterministic_json(markers_manifest), encoding="utf-8")
            print(
                f"wrote {markers_output} ({len(markers_manifest['packages'])} package markers; "
                f"supported_environments={','.join(platform_manifest['supported_environments'])})"
            )

    emit_hashed = args.hashed_output is not None or args.output is not None
    if emit_hashed:
        if args.hashed_output is not None:
            hashed_output = Path(args.hashed_output)
        elif args.output is not None:
            hashed_output = Path(args.output).parent / "requirements.hashed.lock"
        else:  # pragma: no cover - emit_hashed requires one of the above
            hashed_output = Path("requirements.hashed.lock")
        if hashes_manifest is None:
            hashes_input = Path(args.hashes_input or "requirements.hashes.json")
            if not hashes_input.is_file():
                raise SystemExit(f"缺少 hashes 输入文件：{hashes_input}")
            try:
                loaded_hashes = json.loads(hashes_input.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{hashes_input} JSON 解析失败：{exc}") from exc
            if not isinstance(loaded_hashes, dict):
                raise SystemExit(f"{hashes_input} 顶层必须为对象")
            hashes_manifest = loaded_hashes
        supported = (
            list(platform_manifest["supported_environments"])
            if platform_manifest is not None
            else resolve_supported_environments(lock_path)
        )
        primary_env = hashes_manifest.get("primary_environment")
        if not isinstance(primary_env, str) or primary_env not in supported:
            primary_env = supported[0]
        selected_env = args.environment or primary_env
        if selected_env not in supported:
            raise SystemExit(
                f"环境 {selected_env!r} 不在 supported_environments {supported} 中"
            )
        env_entries = hashes_manifest.get("environments")
        if isinstance(env_entries, dict) and isinstance(env_entries.get(selected_env), dict):
            unhashed = env_entries[selected_env].get("unhashed", [])
        elif selected_env == primary_env:
            unhashed = hashes_manifest.get("unhashed", [])
        else:
            raise SystemExit(f"hashes 清单缺少环境 {selected_env} 的条目")
        if not isinstance(unhashed, list):
            raise SystemExit("hashes 清单 unhashed 必须为列表")
        if unhashed:
            if args.hashed_output is not None:
                raise SystemExit(
                    f"无法生成 {hashed_output}：存在未哈希 pin（unhashed={len(unhashed)}）"
                    f"{unhashed}；请先补齐 wheelhouse 并运行 --write-hashes"
                )
            print(
                f"skipped {hashed_output}: hashed lock requires all pins hashed "
                f"(unhashed={len(unhashed)})"
            )
        else:
            hashed_text = build_hashed_lock(
                pins,
                hashes_manifest,
                supported,
                environment=selected_env,
                lock_filename=hashed_lock_filename(selected_env, primary_env),
            )
            hashed_output.write_text(hashed_text, encoding="utf-8")
            print(
                f"wrote {hashed_output} ({len(pins)} hashed pins; "
                f"supported={selected_env}; --require-hashes compatible)"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
