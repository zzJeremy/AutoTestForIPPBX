#!/usr/bin/env bash
# 依赖锁定、制品哈希、平台标记与前端包管理器一致性检查（离线，不访问网络）。
# - requirements.lock：规范名（PEP 503）排序、唯一、全部 `==` 精确锁定（平台中立，无 marker）；
#   覆盖 requirements.txt 与 requirements-dev.txt 的直接依赖且版本满足约束。
#   优先使用仓库 venv 的 Python + packaging；无 packaging 时使用标准库回退。
# - requirements.hashes.json：确定性 JSON schema（schema_version 2 支持多环境与每环境
#   不同 pin 集，同时兼容 v1），每个环境的 artifacts+unhashed 恰好覆盖该环境 pins、
#   sha256 为 64 位小写十六进制、无孤儿/遗漏，受支持环境强制完整覆盖；顶层保留 primary
#   linux x86_64 字段，environments 记录每个受支持环境（python/platform/machine、
#   pins、平台标签、artifact 文件/哈希、coverage），blocked_environments 记录阻塞环境。
# - requirements.platform.json：确定性 JSON schema（v2 多环境，兼容 v1），顶层保留 primary
#   linux x86_64 字段（python 3.12 / linux / x86_64 / >=3.12,<3.13），每 pin 记录 wheel
#   平台标签/是否纯 Python/Requires-Python/条件环境标记；environments 记录每个环境的
#   pins/分类/平台标签/覆盖率；支持平台含 linux x86_64/aarch64、macos arm64、win amd64；
#   blocked_environments 不得与受支持环境冲突；平台标记仅允许
#   python_version/python_full_version/sys_platform/platform_system/platform_machine/
#   os_name/implementation_name。
# - requirements.markers.json：确定性 PEP 508 环境 marker 视图，覆盖全部环境 pins
#   （顶层 primary + environments 每环境；纯 Python: `python_version == "3.12"`；
#   平台包: sys_platform + platform_machine + python_version）。
# - requirements.hashed.lock（primary cp312-linux-x86_64）及各受支持环境
#   requirements.<env>.hashed.lock（含 Windows marker-aware pin 集）：
#   pip `--require-hashes` 安装文件；每环境与该环境 pins 完全一致，每个 pin 的 sha256
#   与该环境 hashes 条目匹配，摘要/排序/格式/字节确定性均由生成器复核，无孤儿/缺失哈希。
# - web：仅允许 package-lock.json（禁止 pnpm-lock.yaml / yarn.lock 等重复锁）；
#   lockfileVersion 合法，package.json 依赖与 packages[""] 一致且已解析。
# 默认校验当前解释器/平台是否在 supported matrix 中（可用 --platform/--python 指定目标环境，
# 或 --env/--verify-env 选择受支持环境，或 CHECK_DEPS_ALLOW_OTHER_PLATFORM=1 仅做清单一致性检查；
# 未受支持环境被拒绝，blocked 环境不可被选择）。
# 用法：
#   bash scripts/ci/check-deps-lock.sh [--print-matrix] [--print-hashed] [--platform linux/x86_64] [--python 3.12]
#   bash scripts/ci/check-deps-lock.sh --env <environment-id> [--print-matrix]
#   bash scripts/ci/check-deps-lock.sh --verify-env <environment-id>
#   bash scripts/ci/check-deps-lock.sh --write-lock   # 从当前环境重生成 requirements.lock（离线）
#   bash scripts/ci/check-deps-lock.sh --write-hashes [cache-dir]
#       # 从缓存/wheelhouse 重生成 hashes/requirements.hashed.lock，并从当前 venv 重生成
#       # platform + markers 清单（保留其他已支持环境条目）
#   bash scripts/ci/check-deps-lock.sh --verify-hashes [cache-dir]
#       # 额外用缓存重算并逐项校验 primary requirements.hashes.json 的 sha256/文件/覆盖
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${CHECK_DEPS_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"

PYTHON_BIN=""
if [[ -n "${CHECK_DEPS_PYTHON:-}" ]]; then
  PYTHON_BIN="$(command -v "$CHECK_DEPS_PYTHON" || true)"
elif [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="$(command -v "$PYTHON" || true)"
elif [[ -x "$REPO_ROOT/venv/bin/python" ]]; then
  PYTHON_BIN="$REPO_ROOT/venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || command -v python || true)"
fi
if [[ -z "$PYTHON_BIN" || ! -x "$PYTHON_BIN" ]]; then
  echo "::error::未找到可用 Python 解释器（需要 python3）" >&2
  exit 1
fi

usage() {
  cat >&2 <<'USAGE'
usage: bash scripts/ci/check-deps-lock.sh [--print-matrix] [--print-hashed] [--platform linux/x86_64] [--python 3.12]
       bash scripts/ci/check-deps-lock.sh --env <environment-id> [--print-matrix]
       bash scripts/ci/check-deps-lock.sh --verify-env <environment-id>
       bash scripts/ci/check-deps-lock.sh --write-lock
       bash scripts/ci/check-deps-lock.sh --write-hashes [cache-dir]
       bash scripts/ci/check-deps-lock.sh --verify-hashes [cache-dir]
USAGE
}

MODE="check"
CACHE_DIR=""
TARGET_PLATFORM=""
TARGET_PYTHON=""
SELECTED_ENV=""
VERIFY_ENV=""
PRINT_MATRIX="0"
PRINT_HASHED="0"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --write-lock)
      MODE="write-lock"
      shift
      ;;
    --write-hashes)
      MODE="write-hashes"
      shift
      if [[ $# -gt 0 && "${1:-}" != --* ]]; then
        CACHE_DIR="$1"
        shift
      fi
      ;;
    --verify-hashes)
      MODE="verify-hashes"
      shift
      if [[ $# -gt 0 && "${1:-}" != --* ]]; then
        CACHE_DIR="$1"
        shift
      fi
      ;;
    --env)
      if [[ $# -lt 2 ]]; then
        echo "::error::--env 需要环境标识参数（例如 cp312-linux-aarch64）" >&2
        usage
        exit 2
      fi
      SELECTED_ENV="$2"
      shift 2
      ;;
    --env=*)
      SELECTED_ENV="${1#*=}"
      shift
      ;;
    --verify-env)
      if [[ $# -lt 2 ]]; then
        echo "::error::--verify-env 需要环境标识参数（例如 cp312-macosx_11_0_arm64）" >&2
        usage
        exit 2
      fi
      VERIFY_ENV="$2"
      shift 2
      ;;
    --verify-env=*)
      VERIFY_ENV="${1#*=}"
      shift
      ;;
    --platform)
      if [[ $# -lt 2 ]]; then
        echo "::error::--platform 需要 os/machine 参数（例如 linux/x86_64）" >&2
        usage
        exit 2
      fi
      TARGET_PLATFORM="$2"
      shift 2
      ;;
    --platform=*)
      TARGET_PLATFORM="${1#*=}"
      shift
      ;;
    --python)
      if [[ $# -lt 2 ]]; then
        echo "::error::--python 需要版本参数（例如 3.12）" >&2
        usage
        exit 2
      fi
      TARGET_PYTHON="$2"
      shift 2
      ;;
    --python=*)
      TARGET_PYTHON="${1#*=}"
      shift
      ;;
    --print-matrix)
      PRINT_MATRIX="1"
      shift
      ;;
    --print-hashed)
      PRINT_HASHED="1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "::error::未知参数：$1" >&2
      usage
      exit 2
      ;;
  esac
done

if [[ "$MODE" == "write-lock" ]]; then
  "$PYTHON_BIN" - "$REPO_ROOT" <<'PY'
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
lock_path = root / "requirements.lock"
pin_re = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)$")

try:
    freeze = subprocess.check_output(
        [sys.executable, "-m", "pip", "freeze"],
        text=True,
        stderr=subprocess.PIPE,
    )
except subprocess.CalledProcessError as exc:
    raise SystemExit(f"pip freeze 失败：{exc.stderr.strip()}") from exc

pins: dict[str, str] = {}
for raw in freeze.splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    match = pin_re.fullmatch(line)
    if not match:
        raise SystemExit(f"拒绝写入无法规范锁定的条目（本地/可编辑包或选项）：{line}")
    name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
    version = match.group(2)
    if name in pins:
        raise SystemExit(f"pip freeze 存在重复包：{name}")
    pins[name] = version

if not pins:
    raise SystemExit("pip freeze 未返回任何包，拒绝生成空 lock")

header = """# Python dependency lock (full working environment: runtime + dev).
#
# Covers the transitive closure of requirements.txt + requirements-dev.txt as
# installed in the working venv. CI installs this single lock:
#   pip install -r requirements.lock
# requirements.txt / requirements-dev.txt remain the source constraints.
#
# Artifact hashes (offline pip cache / wheelhouse) live in requirements.hashes.json;
# platform applicability markers (Linux/macOS/Windows, wheel tags, conditional
# requirements) live in requirements.platform.json. This lock itself stays
# platform-neutral and contains only exact `name==version` pins (no markers).
#
# Regenerate offline from the current environment (no network, no install/upgrade):
#   bash scripts/ci/check-deps-lock.sh --write-lock
# Regenerate hashes + platform manifest offline:
#   bash scripts/ci/check-deps-lock.sh --write-hashes [cache-dir]
# Validate offline (CI gate, no cache required):
#   bash scripts/ci/check-deps-lock.sh
# Validate + re-verify hashes against a cache/wheelhouse:
#   bash scripts/ci/check-deps-lock.sh --verify-hashes [cache-dir]
#
# Names are PEP 503 normalized (lowercase, '-' separators), sorted, one exact
# `name==version` pin per line. Local/editable/project path entries are refused.
"""
lock_path.write_text(
    header + "".join(f"{name}=={pins[name]}\n" for name in sorted(pins)),
    encoding="utf-8",
)
print(f"wrote {lock_path} ({len(pins)} pinned packages)")
PY
  exit 0
fi

VERIFY_HASHES="0"
if [[ "$MODE" == "write-hashes" ]]; then
  CACHE_DIR="${CACHE_DIR:-${PIP_CACHE_DIR:-${HOME:-/root}/.cache/pip}}"
  if [[ ! -d "$CACHE_DIR" ]]; then
    echo "::error::缓存/wheelhouse 目录不存在：$CACHE_DIR" >&2
    exit 1
  fi
  SITE_PACKAGES="$("$PYTHON_BIN" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
  "$PYTHON_BIN" "$SCRIPT_DIR/generate-requirements-hashes.py" \
    --lock "$REPO_ROOT/requirements.lock" \
    --cache-dir "$CACHE_DIR" \
    --output "$REPO_ROOT/requirements.hashes.json" \
    --platform-output "$REPO_ROOT/requirements.platform.json" \
    --markers-output "$REPO_ROOT/requirements.markers.json" \
    --hashed-output "$REPO_ROOT/requirements.hashed.lock" \
    --site-packages "$SITE_PACKAGES"
  exit 0
elif [[ "$MODE" == "verify-hashes" ]]; then
  VERIFY_HASHES="1"
  CACHE_DIR="${CACHE_DIR:-${PIP_CACHE_DIR:-${HOME:-/root}/.cache/pip}}"
  if [[ ! -d "$CACHE_DIR" ]]; then
    echo "::error::缓存/wheelhouse 目录不存在：$CACHE_DIR" >&2
    exit 1
  fi
fi

export CHECK_DEPS_VERIFY_HASHES="$VERIFY_HASHES"
export CHECK_DEPS_CACHE_DIR="$CACHE_DIR"
export CHECK_DEPS_GENERATOR="$SCRIPT_DIR/generate-requirements-hashes.py"
export CHECK_DEPS_TARGET_PLATFORM="$TARGET_PLATFORM"
export CHECK_DEPS_TARGET_PYTHON="$TARGET_PYTHON"
export CHECK_DEPS_SELECTED_ENV="$SELECTED_ENV"
export CHECK_DEPS_VERIFY_ENV="$VERIFY_ENV"
export CHECK_DEPS_PRINT_MATRIX="$PRINT_MATRIX"
export CHECK_DEPS_PRINT_HASHED="$PRINT_HASHED"
"$PYTHON_BIN" - "$REPO_ROOT" <<'PY'
from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
errors: list[str] = []
KNOWN_ENVIRONMENTS = ("darwin", "linux", "win32")
KNOWN_DEPLOY_ENVIRONMENTS = {"any", "darwin", "linux", "win32", "source"}
ALLOWED_MARKER_VARS = {
    "python_version",
    "python_full_version",
    "sys_platform",
    "platform_system",
    "platform_machine",
    "os_name",
    "implementation_name",
}
MARKER_OPERATOR_WORDS = {"and", "or", "not", "in"}
SAFE_PLATFORM_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
WHEEL_TAG_GLOB_RE = re.compile(r"^[a-z0-9][a-z0-9_.*-]*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ARTIFACT_PIN_RE = re.compile(r"^([a-z0-9][a-z0-9-]*)==([^\s;#]+)$")
FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.(?:whl|tar\.gz|zip)$")
REQUIREMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]*\])?\s*[^;@\n]*$")
SUPPORTED_ENV_ID_RE = re.compile(r"^cp(\d{3,})-[a-z0-9][a-z0-9_.-]*$")
MATRIX_PYTHON_RE = re.compile(r"^(\d+)\.(\d+)$")
HASHED_LOCK_NAME_RE = re.compile(r"^requirements(?:\.[a-z0-9_]+-[a-z0-9_.-]+)?\.hashed\.lock$")
BLOCKED_ENV_KEYS = {
    "blockers",
    "environment",
    "implementation",
    "machine",
    "missing_conditional_pins",
    "platform",
    "python_version",
    "reason",
    "wheelhouse_action",
}
HASHES_ENV_KEYS = {
    "artifacts",
    "coverage",
    "hashed_lock",
    "implementation",
    "machine",
    "pins",
    "platform",
    "platform_tags",
    "python_version",
    "requires_python",
    "source",
    "unhashed",
}
PLATFORM_ENV_KEYS = {
    "coverage",
    "hashed_lock",
    "implementation",
    "machine",
    "packages",
    "pins",
    "platform",
    "platform_specific_packages",
    "platform_tags",
    "python_version",
    "requires_python",
}
DIRECT_DEPS: list[tuple[str, str, list[tuple[str, str]], int]] = []
PLATFORM_COVERAGE_KEYS = {
    "platform_specific_pins",
    "pure_python_pins",
    "total_pins",
    "wheel_pins",
}
HASHES_COVERAGE_KEYS = {"hashed_pins", "total_pins", "unhashed_pins"}
GENERATED_ON_KEYS = {"implementation", "platform", "python_version"}


def fail(message: str) -> None:
    errors.append(message)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# --- PEP 440 subset fallback (used only when packaging is unavailable/disabled) ---
def parse_version(raw: str) -> tuple:
    text = raw.strip()
    match = re.fullmatch(
        r"(?:(\d+)!)?(\d+(?:\.\d+)*)"
        r"(?:[-_.]?(a|b|c|rc|alpha|beta|pre|preview)[-_.]?(\d*))?"
        r"(?:[-_.]?(post|rev|r)[-_.]?(\d*))?"
        r"(?:[-_.]?dev[-_.]?(\d*))?"
        r"(?:\+[A-Za-z0-9._-]+)?",
        text,
        re.IGNORECASE,
    )
    if not match:
        raise ValueError(f"无法解析版本号：{raw!r}")
    epoch = int(match.group(1) or 0)
    release = [int(part) for part in match.group(2).split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    pre_label = (match.group(3) or "").lower()
    if pre_label:
        pre_rank = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}[
            pre_label
        ]
        stage = (0, pre_rank * 100000 + int(match.group(4) or 0))
    else:
        stage = (1, 0)
    post = int(match.group(6) or 0) if match.group(5) else -1
    dev = int(match.group(7) or 0) if match.group(7) is not None else 1
    return (epoch, tuple(release), stage, post, dev)


use_packaging = os.environ.get("CHECK_DEPS_DISABLE_PACKAGING", "").strip().lower() not in {
    "1",
    "true",
    "yes",
}
Marker = None
if use_packaging:
    try:
        from packaging.markers import Marker
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version
    except ImportError:
        use_packaging = False
        Marker = None


def _fallback_satisfies(version: str, specs: list[tuple[str, str]]) -> bool:
    parsed = parse_version(version)
    for op, target in specs:
        if op == "===":
            if version != target:
                return False
            continue
        if op in {"==", "!="} and target.endswith(".*"):
            prefix_match = re.match(
                r"^(?:(\d+)!)?(\d+(?:\.\d+)*)$", target[:-2].strip()
            )
            if not prefix_match:
                raise ValueError(f"无法解析通配版本约束：{target!r}")
            raw_match = re.match(
                r"^(?:(\d+)!)?(\d+(?:\.\d+)*)", version.strip()
            )
            if not raw_match:
                raise ValueError(f"无法解析版本号：{version!r}")
            prefix_epoch = int(prefix_match.group(1) or 0)
            prefix_release = tuple(int(part) for part in prefix_match.group(2).split("."))
            raw_epoch = int(raw_match.group(1) or 0)
            raw_release = tuple(int(part) for part in raw_match.group(2).split("."))
            matched = (
                raw_epoch == prefix_epoch
                and raw_release[: len(prefix_release)] == prefix_release
            )
            if (op == "==" and not matched) or (op == "!=" and matched):
                return False
            continue
        target_parsed = parse_version(target)
        if op in {"==", "!="}:
            matched = parsed == target_parsed
            if (op == "==" and not matched) or (op == "!=" and matched):
                return False
        elif op == ">=":
            if not parsed >= target_parsed:
                return False
        elif op == "<=":
            if not parsed <= target_parsed:
                return False
        elif op == ">":
            if not parsed > target_parsed:
                return False
        elif op == "<":
            if not parsed < target_parsed:
                return False
        elif op == "~=":
            upper = parsed[1][: max(len(target_parsed[1]) - 1, 0)] == target_parsed[1][:-1]
            if not (parsed >= target_parsed and upper):
                return False
        else:
            raise ValueError(f"不支持的版本约束操作符：{op}")
    return True


def version_satisfies(version: str, specs: list[tuple[str, str]]) -> bool:
    if not specs:
        return True
    if use_packaging:
        spec_text = ",".join(f"{op}{target}" for op, target in specs)
        try:
            return SpecifierSet(spec_text).contains(Version(version), prereleases=True)
        except Exception:
            return False
    return _fallback_satisfies(version, specs)


REQ_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(.*)$")
SPEC_RE = re.compile(r"^(===|==|~=|!=|<=|>=|<|>)\s*([A-Za-z0-9][A-Za-z0-9.*+!_-]*)$")
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)$")
HASHED_HASH_TOKEN_RE = re.compile(r"^--hash=sha256:([0-9a-f]{64})$")


def parse_requirement_file(path: Path) -> list[tuple[str, list[tuple[str, str]], int]]:
    if not path.is_file():
        fail(f"缺少依赖约束文件：{path.relative_to(root)}")
        return []
    result: list[tuple[str, list[tuple[str, str]], int]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-") or line.startswith(("git+", "file:", "http:", "https:")):
            fail(f"{path.name}:{lineno} 不支持的非约束行：{line}")
            continue
        match = REQ_NAME_RE.fullmatch(line)
        if not match:
            fail(f"{path.name}:{lineno} 无法解析依赖：{line}")
            continue
        specs: list[tuple[str, str]] = []
        spec_text = match.group(2).strip()
        if spec_text:
            for part in spec_text.split(","):
                spec_match = SPEC_RE.fullmatch(part.strip())
                if not spec_match:
                    fail(f"{path.name}:{lineno} 无法解析版本约束：{line}")
                    continue
                specs.append((spec_match.group(1), spec_match.group(2)))
        result.append((normalize_name(match.group(1)), specs, lineno))
    return result


def check_python_lock() -> dict[str, str]:
    lock_path = root / "requirements.lock"
    if not lock_path.is_file():
        fail("缺少 requirements.lock")
        pins: dict[str, str] = {}
    else:
        pins = {}
        ordered: list[str] = []
        for lineno, raw in enumerate(lock_path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("-", "git+", "file:", "http:", "https:")) or " @ " in line:
                fail(f"requirements.lock:{lineno} 含本地/可编辑/URL 条目：{line}")
                continue
            match = PIN_RE.fullmatch(line)
            if not match:
                fail(f"requirements.lock:{lineno} 非精确锁定行（需 name==version）：{line}")
                continue
            raw_name, version = match.group(1), match.group(2)
            name = normalize_name(raw_name)
            if raw_name != name:
                fail(f"requirements.lock:{lineno} 包名未规范化（期望 {name}）：{raw_name}")
            if name in pins:
                fail(f"requirements.lock:{lineno} 重复包：{name}")
                continue
            try:
                parse_version(version)
            except ValueError:
                fail(f"requirements.lock:{lineno} 版本号无法解析：{raw_name}=={version}")
                continue
            pins[name] = version
            ordered.append(name)
        if not pins:
            fail("requirements.lock 不含任何锁定包")
        if ordered != sorted(ordered):
            fail("requirements.lock 未按规范包名排序（非确定性）")

    runtime = parse_requirement_file(root / "requirements.txt")
    dev = parse_requirement_file(root / "requirements-dev.txt")
    for filename, entries in (("requirements.txt", runtime), ("requirements-dev.txt", dev)):
        for name, specs, lineno in entries:
            DIRECT_DEPS.append((filename, name, specs, lineno))
            locked = pins.get(name)
            if locked is None:
                fail(f"{filename}:{lineno} 直接依赖未锁定：{name}")
                continue
            if not version_satisfies(locked, specs):
                spec_text = ",".join(f"{op}{target}" for op, target in specs)
                fail(f"{filename}:{lineno} {name}=={locked} 不满足约束 {spec_text}")
    print(
        f"requirements.lock: {len(pins)} pinned packages; "
        f"runtime direct={len({n for n, _, _ in runtime})}, "
        f"dev direct={len({n for n, _, _ in dev})}"
    )
    return pins


def _validate_env_pins(
    relpath: str,
    label: str,
    raw_pins: object,
    *,
    require_primary_pins: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Validate one environment's explicit pin map and direct-dependency coverage."""
    if not isinstance(raw_pins, dict) or not raw_pins:
        fail(f"{relpath} {label} pins 必须为非空对象")
        return None
    keys = list(raw_pins)
    if keys != sorted(keys):
        fail(f"{relpath} {label} pins 未排序（非确定性）")
    pins: dict[str, str] = {}
    for raw_name, version in raw_pins.items():
        if not isinstance(raw_name, str) or not raw_name:
            fail(f"{relpath} {label} pins 含非法包名：{raw_name!r}")
            continue
        name = normalize_name(raw_name)
        if raw_name != name:
            fail(f"{relpath} {label} pins 包名未规范化（期望 {name}）：{raw_name}")
        if not isinstance(version, str) or not version.strip():
            fail(f"{relpath} {label} pins {name} 版本必须为非空字符串")
            continue
        try:
            parse_version(version)
        except ValueError:
            fail(f"{relpath} {label} pins {name} 版本无法解析：{version!r}")
            continue
        pins[name] = version
    if require_primary_pins is not None and pins != require_primary_pins:
        missing = sorted(set(require_primary_pins) - set(pins))
        extra = sorted(set(pins) - set(require_primary_pins))
        changed = sorted(
            name
            for name in set(pins) & set(require_primary_pins)
            if pins[name] != require_primary_pins[name]
        )
        fail(
            f"{relpath} {label} pins 与 requirements.lock 不一致"
            f"（missing={missing}, extra={extra}, changed={changed}）"
        )
    for filename, name, specs, lineno in DIRECT_DEPS:
        locked = pins.get(name)
        if locked is None:
            fail(f"{relpath} {label} pins 缺少直接依赖：{filename}:{lineno} {name}")
            continue
        if not version_satisfies(locked, specs):
            spec_text = ",".join(f"{op}{target}" for op, target in specs)
            fail(
                f"{relpath} {label} pins {name}=={locked} 不满足约束 "
                f"{filename}:{lineno} {spec_text}"
            )
    return pins


def _check_deterministic_json(relpath: str, text: str, data: object) -> None:
    expected = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if text != expected:
        fail(f"{relpath} 非确定性格式或键未排序（需由 generate-requirements-hashes.py 生成）")


def _check_generated_on(relpath: str, value: object) -> None:
    if not isinstance(value, dict) or set(value) != GENERATED_ON_KEYS:
        fail(f"{relpath} generated_on 必须含字段 {sorted(GENERATED_ON_KEYS)}")
        return
    for key in sorted(GENERATED_ON_KEYS):
        if not isinstance(value[key], str) or not value[key].strip():
            fail(f"{relpath} generated_on.{key} 必须为非空字符串")
    py_version = value.get("python_version")
    if isinstance(py_version, str) and not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", py_version):
        fail(f"{relpath} generated_on.python_version 非法：{py_version!r}")
    plat = value.get("platform")
    if isinstance(plat, str) and plat not in KNOWN_ENVIRONMENTS:
        fail(f"{relpath} generated_on.platform 未知平台标记：{plat!r}")


def _validate_marker(relpath: str, pin: str, marker: str) -> None:
    if not isinstance(marker, str) or not marker.strip():
        fail(f"{relpath} {pin} 条件依赖缺少环境标记")
        return
    if marker.count("'") % 2 or marker.count('"') % 2:
        fail(f"{relpath} {pin} 环境标记引号不匹配：{marker}")
        return
    if marker.count("(") != marker.count(")"):
        fail(f"{relpath} {pin} 环境标记括号不匹配：{marker}")
        return
    without_literals = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "''", marker)
    identifiers = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", without_literals)
    variables = sorted(
        {identifier for identifier in identifiers if identifier not in MARKER_OPERATOR_WORDS}
    )
    if not variables:
        fail(f"{relpath} {pin} 环境标记缺少已知标记变量：{marker}")
        return
    unknown = sorted(set(variables) - ALLOWED_MARKER_VARS)
    if unknown:
        fail(f"{relpath} {pin} 环境标记含未知标记变量 {unknown}（仅允许 {sorted(ALLOWED_MARKER_VARS)}）：{marker}")
    if not re.search(r"===|==|!=|~=|<=|>=|<|>|\bnot\s+in\b|\bin\b", without_literals):
        fail(f"{relpath} {pin} 环境标记缺少比较运算符：{marker}")
    if Marker is not None:
        try:
            Marker(marker)
        except Exception as exc:
            fail(f"{relpath} {pin} 环境标记语法非法（{exc}）：{marker}")


def _parse_specifier_text(text: str) -> list[tuple[str, str]]:
    specs: list[tuple[str, str]] = []
    for part in text.split(","):
        stripped = part.strip()
        if not stripped:
            continue
        match = SPEC_RE.fullmatch(stripped)
        if not match:
            raise ValueError(f"无法解析版本约束片段：{part!r}")
        specs.append((match.group(1), match.group(2)))
    if not specs:
        raise ValueError("版本约束为空")
    return specs


def _tag_matches_machine(tag: str, machine: str) -> bool:
    lowered = tag.lower()
    normalized = machine.lower()
    if normalized in {"x86_64", "amd64", "x64"}:
        return "x86_64" in lowered or "amd64" in lowered or lowered.endswith("_x64")
    if normalized in {"aarch64", "arm64"}:
        return "aarch64" in lowered or "arm64" in lowered or "universal2" in lowered
    if normalized in {"i386", "i686", "x86"}:
        return (
            any(token in lowered for token in ("i386", "i686", "x86"))
            and "x86_64" not in lowered
        )
    return normalized in lowered


def _validate_supported_matrix(relpath: str, data: dict) -> dict | None:
    supported = data.get("supported_environments")
    python_version = data.get("python_version")
    platform_name = data.get("platform")
    machine = data.get("machine")
    requires_python = data.get("requires_python")
    schema_version = data.get("schema_version")
    valid = True
    if (
        not isinstance(supported, list)
        or not supported
        or not all(isinstance(item, str) and item.strip() for item in supported)
    ):
        fail(f"{relpath} supported_environments 必须为非空字符串列表")
        valid = False
    elif supported != sorted(set(supported)):
        fail(f"{relpath} supported_environments 未排序或重复")
    if not isinstance(python_version, str) or not MATRIX_PYTHON_RE.fullmatch(python_version):
        fail(f"{relpath} python_version 必须为 MAJOR.MINOR：{python_version!r}")
        valid = False
    if platform_name not in KNOWN_ENVIRONMENTS:
        fail(f"{relpath} platform 非法：{platform_name!r}（期望 {list(KNOWN_ENVIRONMENTS)}）")
        valid = False
    if not isinstance(machine, str) or not SAFE_PLATFORM_TAG_RE.fullmatch(machine):
        fail(f"{relpath} machine 非法：{machine!r}")
        valid = False
    specs: list[tuple[str, str]] = []
    if not isinstance(requires_python, str) or not requires_python.strip():
        fail(f"{relpath} requires_python 必须为非空字符串")
        valid = False
    else:
        try:
            specs = _parse_specifier_text(requires_python)
        except ValueError as exc:
            fail(f"{relpath} requires_python 非法：{exc}")
            valid = False
    if not valid:
        return None
    compact = python_version.replace(".", "")
    expected_id = f"cp{compact}-{platform_name}-{machine}"
    primary_environment = data.get("primary_environment")
    if schema_version == 1:
        if supported != [expected_id]:
            fail(
                f"{relpath} supported_environments 与 python/platform/machine 不一致"
                f"（期望 [{expected_id}]，实际 {supported}）"
            )
        primary_env = expected_id
    else:
        if primary_environment != expected_id or expected_id not in supported:
            fail(
                f"{relpath} supported_environments 与 python/platform/machine 不一致"
                f"（期望 primary_environment={expected_id} 且包含在 supported_environments，"
                f"实际 primary={primary_environment!r}, supported={supported}）"
            )
        primary_env = primary_environment if isinstance(primary_environment, str) else ""
    for env_id in supported:
        match = SUPPORTED_ENV_ID_RE.fullmatch(env_id)
        if not match:
            fail(f"{relpath} supported_environments 含非法环境标识：{env_id!r}（示例 cp312-linux-x86_64）")
    if not version_satisfies(python_version, specs):
        fail(
            f"{relpath} requires_python={requires_python} 不包含支持的 python_version={python_version}"
        )
    major, minor = (int(part) for part in python_version.split("."))
    next_minor = f"{major}.{minor + 1}"
    if version_satisfies(next_minor, specs):
        fail(
            f"{relpath} requires_python={requires_python} 必须限定在 {major}.{minor}.x"
            f"（应排除 {next_minor}）"
        )
    return {
        "supported_environments": list(supported),
        "primary_environment": primary_env,
        "python_version": python_version,
        "platform": platform_name,
        "machine": machine,
        "requires_python": requires_python,
        "requires_python_specs": specs,
    }


def _blocked_environments_from_manifest() -> dict[str, dict]:
    path = root / "requirements.platform.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    blocked = data.get("blocked_environments") if isinstance(data, dict) else None
    if not isinstance(blocked, dict):
        return {}
    return {
        key: value
        for key, value in blocked.items()
        if isinstance(key, str) and isinstance(value, dict)
    }


def _find_blocked_entry(blocked: dict[str, dict], candidate: str) -> tuple[str, dict] | None:
    for key, entry in blocked.items():
        if candidate == key or candidate == entry.get("environment"):
            return key, entry
    return None


def _check_environment_gate(relpath: str, matrix: dict) -> None:
    supported = matrix["supported_environments"]
    selected = (
        os.environ.get("CHECK_DEPS_SELECTED_ENV", "").strip()
        or os.environ.get("CHECK_DEPS_VERIFY_ENV", "").strip()
    )
    blocked = _blocked_environments_from_manifest()
    if selected:
        found = _find_blocked_entry(blocked, selected)
        if found is not None:
            key, entry = found
            fail(
                f"环境 {selected} 位于 blocked_environments（{key}）："
                f"{entry.get('reason', 'blocked')}；wheelhouse_action="
                f"{entry.get('wheelhouse_action', 'see requirements.platform.json')}"
            )
            return
        if selected in supported:
            print(
                f"supported environment: {selected} (Python {matrix['python_version']}) "
                f"selected via --env/--verify-env; supported matrix {supported}"
            )
            return
        fail(
            f"不受支持的环境 {selected} 不在 supported matrix {supported} 中；"
            "受支持环境选择仅允许 supported_environments 中的非 blocked 环境"
        )
        return
    current_impl = platform.python_implementation().lower()
    impl_prefix = "cp" if current_impl == "cpython" else current_impl
    current_platform = sys.platform
    current_machine = platform.machine()
    current_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    current_full_python = platform.python_version()
    target_platform_text = os.environ.get("CHECK_DEPS_TARGET_PLATFORM", "").strip()
    target_python_text = os.environ.get("CHECK_DEPS_TARGET_PYTHON", "").strip()
    explicit_target = bool(target_platform_text or target_python_text)
    if target_platform_text:
        if "/" in target_platform_text:
            target_platform, target_machine = target_platform_text.split("/", 1)
        else:
            target_platform, target_machine = target_platform_text, current_machine
        target_platform = target_platform.strip()
        target_machine = target_machine.strip()
    else:
        target_platform, target_machine = current_platform, current_machine
    if target_python_text:
        match = MATRIX_PYTHON_RE.match(target_python_text)
        full_match = re.match(r"^(\d+\.\d+)(?:\.(\d+))?$", target_python_text)
        if not match or not full_match:
            fail(f"{relpath} --python 目标非法：{target_python_text!r}（示例 3.12）")
            return
        target_python = f"{int(match.group(1))}.{int(match.group(2))}"
        target_full_python = target_python_text
    else:
        target_python = current_python
        target_full_python = current_full_python
    prefix = "cp" if explicit_target or current_impl == "cpython" else impl_prefix
    target_env = f"{prefix}{target_python.replace('.', '')}-{target_platform}-{target_machine}"
    lookup_envs = [target_env]
    if target_platform == "win32" and target_machine.lower() in {"amd64", "x86_64"}:
        lookup_envs.insert(0, f"{prefix}{target_python.replace('.', '')}-win_amd64")
    try:
        version_ok = version_satisfies(target_full_python, matrix["requires_python_specs"])
    except ValueError:
        version_ok = False
    matched_env = next((env for env in lookup_envs if env in supported), None)
    if matched_env is not None and version_ok:
        print(
            f"supported environment: {matched_env} (Python {target_full_python}) "
            f"matches supported matrix {supported}"
        )
        return
    allow_other = os.environ.get("CHECK_DEPS_ALLOW_OTHER_PLATFORM", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if allow_other:
        print(
            "environment gate skipped (CHECK_DEPS_ALLOW_OTHER_PLATFORM=1): "
            f"target={target_env} (Python {target_full_python}), supported={supported}"
        )
        return
    found = None
    for candidate in (target_env, *lookup_envs[1:]):
        found = _find_blocked_entry(blocked, candidate)
        if found is not None:
            break
    if found is not None:
        key, entry = found
        fail(
            f"环境 {target_env} 位于 blocked_environments（{key}）："
            f"{entry.get('reason', 'blocked')}；wheelhouse_action="
            f"{entry.get('wheelhouse_action', 'see requirements.platform.json')}"
        )
        return
    fail(
        f"不受支持的环境 {target_env}（Python {target_full_python}）不在 supported matrix "
        f"{supported} 中（python_version={matrix['python_version']}, "
        f"platform={matrix['platform']}, machine={matrix['machine']}, "
        f"requires_python={matrix['requires_python']}）；请在受支持环境运行，或使用 "
        f"--env <environment-id>/--platform {matrix['platform']}/{matrix['machine']} "
        f"--python {matrix['python_version']} 指定目标矩阵，或设置 "
        "CHECK_DEPS_ALLOW_OTHER_PLATFORM=1 仅做清单一致性检查"
    )


def _generated_on_matches_matrix(relpath: str, generated_on: object, matrix: dict | None) -> None:
    if matrix is None or not isinstance(generated_on, dict):
        return
    gen_platform = generated_on.get("platform")
    if gen_platform != matrix["platform"]:
        fail(
            f"{relpath} 哈希/平台证明并非针对受支持平台生成："
            f"generated_on.platform={gen_platform!r}，期望 {matrix['platform']!r}"
        )
    gen_python = generated_on.get("python_version")
    if isinstance(gen_python, str):
        major_minor = ".".join(gen_python.split(".")[:2])
        if major_minor != matrix["python_version"]:
            fail(
                f"{relpath} 生成环境 Python 与受支持矩阵不一致："
                f"generated_on.python_version={gen_python!r}，"
                f"期望 {matrix['python_version']}.x"
            )
    implementation = str(generated_on.get("implementation", "")).lower()
    if matrix["supported_environments"][0].startswith("cp") and implementation != "cpython":
        fail(
            f"{relpath} 生成环境实现与受支持矩阵不一致："
            f"generated_on.implementation={generated_on.get('implementation')!r}，期望 'CPython'"
        )


def _normalize_sha256_field(value: object) -> list[str] | None:
    """兼容字符串或字符串列表形式；返回去重排序的合法 sha256 列表，非法返回 None。"""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        values = list(value)
    else:
        return None
    if any(not SHA256_RE.fullmatch(item) for item in values):
        return None
    return sorted(set(values))


def _validate_artifact_map(
    relpath: str,
    pins: dict[str, str],
    artifacts: object,
    unhashed: object,
    allowed_sources: set[str],
) -> tuple[dict[str, object], dict[str, list[str]], list[str]]:
    artifacts_map: dict[str, object] = {}
    hash_map: dict[str, list[str]] = {}
    if not isinstance(artifacts, dict):
        fail(f"{relpath} artifacts 必须为对象")
    else:
        artifacts_map = artifacts
        keys = list(artifacts)
        if keys != sorted(keys):
            fail(f"{relpath} artifacts 未按 pin 排序（非确定性）")
        for key, entry in artifacts.items():
            match = ARTIFACT_PIN_RE.fullmatch(key) if isinstance(key, str) else None
            if not match:
                fail(f"{relpath} 非规范 pin 键：{key!r}")
                continue
            name, version = match.group(1), match.group(2)
            if name not in pins:
                fail(f"{relpath} 孤立哈希条目（不在 requirements.lock）：{key}")
            elif pins[name] != version:
                fail(
                    f"{relpath} 哈希条目版本与 requirements.lock 不一致：{key}"
                    f"（lock 为 {name}=={pins[name]}）"
                )
            if not isinstance(entry, dict) or set(entry) != {"filename", "sha256", "source"}:
                fail(f"{relpath} {key} 条目字段必须为 filename/sha256/source")
                continue
            filename = entry["filename"]
            if (
                not isinstance(filename, str)
                or not FILENAME_RE.fullmatch(filename)
                or "/" in filename
                or "\\" in filename
                or ".." in filename
            ):
                fail(f"{relpath} {key} filename 非法：{filename!r}")
            sha256 = entry["sha256"]
            normalized_hashes = _normalize_sha256_field(sha256)
            if normalized_hashes is None:
                fail(f"{relpath} {key} sha256 必须为 64 位小写十六进制（字符串或列表）：{sha256!r}")
            elif isinstance(sha256, list) and sha256 != sorted(set(sha256)):
                fail(f"{relpath} {key} sha256 列表未排序或重复（非确定性）")
            else:
                hash_map[key] = normalized_hashes
            source = entry["source"]
            if source not in allowed_sources:
                fail(f"{relpath} {key} source 非法：{source!r}")
    if not isinstance(unhashed, list) or not all(isinstance(item, str) for item in unhashed):
        fail(f"{relpath} unhashed 必须为字符串列表")
        unhashed_list: list[str] = []
    else:
        unhashed_list = unhashed
        if unhashed_list != sorted(unhashed_list):
            fail(f"{relpath} unhashed 未排序（非确定性）")
        if len(unhashed_list) != len(set(unhashed_list)):
            fail(f"{relpath} unhashed 存在重复条目")
        for key in unhashed_list:
            match = ARTIFACT_PIN_RE.fullmatch(key)
            if not match:
                fail(f"{relpath} unhashed 含非规范 pin：{key!r}")
                continue
            name, version = match.group(1), match.group(2)
            if name not in pins:
                fail(f"{relpath} unhashed 孤立条目（不在 requirements.lock）：{key}")
            elif pins[name] != version:
                fail(f"{relpath} unhashed 版本与 requirements.lock 不一致：{key}")
            if key in artifacts_map:
                fail(f"{relpath} {key} 同时出现在 artifacts 与 unhashed")
    artifact_keys = {key for key in artifacts_map if isinstance(key, str)}
    accounted = artifact_keys | set(unhashed_list)
    expected_pins = {f"{name}=={version}" for name, version in pins.items()}
    for missing in sorted(expected_pins - accounted):
        fail(f"{relpath} 遗漏 lock pin（既无哈希也未列入 unhashed）：{missing}")
    if unhashed_list:
        fail(
            f"{relpath} 哈希覆盖不完整：unhashed={len(unhashed_list)}"
            f"（hashed {len(artifact_keys)}/{len(pins)}）；"
            "受支持环境要求全部 lock pin 具备 sha256 证明，请补齐 wheelhouse 后运行 "
            "--write-hashes"
        )
    return artifacts_map, hash_map, unhashed_list


def _validate_platform_tags(relpath: str, label: str, value: object) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(tag, str) and SAFE_PLATFORM_TAG_RE.fullmatch(tag) for tag in value)
    ):
        fail(f"{relpath} {label} platform_tags 非法")
        return []
    if value != sorted(set(value)):
        fail(f"{relpath} {label} platform_tags 未排序或重复")
    return value


def _validate_blocked_environments(
    relpath: str,
    blocked: object,
    supported: list[str],
    supported_platforms: set[str],
) -> dict[str, dict]:
    if not isinstance(blocked, dict):
        fail(f"{relpath} blocked_environments 必须为对象")
        return {}
    keys = list(blocked)
    if keys != sorted(keys):
        fail(f"{relpath} blocked_environments 未排序（非确定性）")
    result: dict[str, dict] = {}
    for key, entry in blocked.items():
        if not isinstance(entry, dict) or set(entry) != BLOCKED_ENV_KEYS:
            fail(f"{relpath} blocked_environments.{key} 字段非法（期望 {sorted(BLOCKED_ENV_KEYS)}）")
            continue
        result[key] = entry
        env_id = entry["environment"]
        if not isinstance(env_id, str) or not env_id.strip():
            fail(f"{relpath} blocked_environments.{key}.environment 必须为非空字符串")
        elif env_id in supported:
            fail(f"{relpath} blocked_environments.{key} 不得出现在 supported_environments：{env_id}")
        if key in supported:
            fail(f"{relpath} blocked_environments.{key} 不得声明为支持环境")
        if entry["platform"] not in KNOWN_ENVIRONMENTS:
            fail(f"{relpath} blocked_environments.{key}.platform 非法：{entry['platform']!r}")
        elif entry["platform"] in supported_platforms:
            fail(
                f"{relpath} blocked_environments.{key}.platform={entry['platform']} "
                "与 supported_environments 平台冲突"
            )
        if not isinstance(entry["machine"], str) or not SAFE_PLATFORM_TAG_RE.fullmatch(entry["machine"]):
            fail(f"{relpath} blocked_environments.{key}.machine 非法：{entry['machine']!r}")
        if not isinstance(entry["python_version"], str) or not MATRIX_PYTHON_RE.fullmatch(entry["python_version"]):
            fail(f"{relpath} blocked_environments.{key}.python_version 非法")
        if not isinstance(entry["implementation"], str) or not entry["implementation"].strip():
            fail(f"{relpath} blocked_environments.{key}.implementation 必须为非空字符串")
        blockers = entry["blockers"]
        if (
            not isinstance(blockers, list)
            or not blockers
            or not all(isinstance(item, str) and item.strip() for item in blockers)
        ):
            fail(f"{relpath} blocked_environments.{key}.blockers 必须为非空字符串列表")
        elif blockers != sorted(set(blockers)):
            fail(f"{relpath} blocked_environments.{key}.blockers 未排序或重复")
        missing_pins = entry["missing_conditional_pins"]
        if (
            not isinstance(missing_pins, list)
            or not missing_pins
            or not all(isinstance(item, str) and item.strip() for item in missing_pins)
        ):
            fail(f"{relpath} blocked_environments.{key}.missing_conditional_pins 必须为非空字符串列表")
        elif missing_pins != sorted(set(missing_pins)):
            fail(f"{relpath} blocked_environments.{key}.missing_conditional_pins 未排序或重复")
        for field in ("reason", "wheelhouse_action"):
            if not isinstance(entry[field], str) or not entry[field].strip():
                fail(f"{relpath} blocked_environments.{key}.{field} 必须为非空字符串")
    return result


def check_hash_manifest(pins: dict[str, str], matrix: dict | None) -> tuple[dict | None, dict[str, list[str]]]:
    relpath = "requirements.hashes.json"
    path = root / relpath
    hash_map: dict[str, list[str]] = {}
    if not path.is_file():
        fail(f"缺少 {relpath}")
        return None, hash_map
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"{relpath} JSON 解析失败：{exc}")
        return None, hash_map
    if not isinstance(data, dict):
        fail(f"{relpath} 顶层必须为对象")
        return None, hash_map
    schema_version = data.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version not in (1, 2):
        fail(f"{relpath} schema_version 非法：{schema_version!r}（期望 1 或 2）")
    if schema_version == 1:
        expected_keys = {"artifacts", "generated_on", "lockfile", "schema_version", "unhashed"}
        if set(data) != expected_keys:
            fail(f"{relpath} 顶层字段非法（期望 {sorted(expected_keys)}，实际 {sorted(data)}）")
        _check_generated_on(relpath, data.get("generated_on"))
        _generated_on_matches_matrix(relpath, data.get("generated_on"), matrix)
        if data.get("lockfile") != "requirements.lock":
            fail(f"{relpath} lockfile 必须为 'requirements.lock'")
        artifacts_map, hash_map, unhashed = _validate_artifact_map(
            relpath, pins, data.get("artifacts"), data.get("unhashed"), {"pip-cache", "wheelhouse"}
        )
        _check_deterministic_json(relpath, text, data)
        print(
            f"{relpath}: hashed {len(artifacts_map)}/{len(pins)} pinned packages; "
            f"unhashed={len(unhashed)}"
        )
    else:
        expected_keys = {
            "artifacts",
            "blocked_environments",
            "coverage",
            "environments",
            "generated_on",
            "lockfile",
            "primary_environment",
            "schema_version",
            "supported_environments",
            "unhashed",
        }
        if set(data) != expected_keys:
            fail(f"{relpath} 顶层字段非法（期望 {sorted(expected_keys)}，实际 {sorted(data)}）")
        _check_generated_on(relpath, data.get("generated_on"))
        _generated_on_matches_matrix(relpath, data.get("generated_on"), matrix)
        if data.get("lockfile") != "requirements.lock":
            fail(f"{relpath} lockfile 必须为 'requirements.lock'")
        supported = data.get("supported_environments")
        if not isinstance(supported, list) or not all(isinstance(item, str) for item in supported):
            fail(f"{relpath} supported_environments 必须为字符串列表")
            supported = []
        elif supported != sorted(set(supported)):
            fail(f"{relpath} supported_environments 未排序或重复")
        primary = data.get("primary_environment")
        if not isinstance(primary, str) or not primary.strip():
            fail(f"{relpath} primary_environment 必须为非空字符串")
        if matrix is not None and supported != matrix["supported_environments"]:
            fail(
                f"{relpath} supported_environments 与 requirements.platform.json 不一致"
                f"（期望 {matrix['supported_environments']}，实际 {supported}）"
            )
        if matrix is not None and primary != matrix["primary_environment"]:
            fail(
                f"{relpath} primary_environment 与 requirements.platform.json 不一致"
                f"（期望 {matrix['primary_environment']}，实际 {primary}）"
            )
        artifacts_map, hash_map, unhashed = _validate_artifact_map(
            relpath, pins, data.get("artifacts"), data.get("unhashed"), {"pip-cache", "wheelhouse"}
        )
        environments = data.get("environments")
        env_count = 0
        if not isinstance(environments, dict):
            fail(f"{relpath} environments 必须为对象")
        else:
            env_keys = list(environments)
            if env_keys != sorted(env_keys):
                fail(f"{relpath} environments 未排序（非确定性）")
            if supported and set(env_keys) != set(supported):
                fail(
                    f"{relpath} environments 键与 supported_environments 不一致"
                    f"（environments={env_keys}, supported={supported}）"
                )
            env_count = len(env_keys)
            for env_id, entry in environments.items():
                env_rel = f"{relpath} environments.{env_id}"
                if not isinstance(entry, dict) or set(entry) != HASHES_ENV_KEYS:
                    fail(f"{env_rel} 字段非法（期望 {sorted(HASHES_ENV_KEYS)}）")
                    continue
                if not isinstance(entry["implementation"], str) or not entry["implementation"].strip():
                    fail(f"{env_rel}.implementation 必须为非空字符串")
                env_pins = _validate_env_pins(
                    relpath,
                    f"environments.{env_id}",
                    entry["pins"],
                    require_primary_pins=pins if env_id == primary else None,
                )
                if env_pins is None:
                    env_pins = pins
                if not isinstance(entry["python_version"], str) or not MATRIX_PYTHON_RE.fullmatch(entry["python_version"]):
                    fail(f"{env_rel}.python_version 非法")
                if entry["platform"] not in KNOWN_ENVIRONMENTS:
                    fail(f"{env_rel}.platform 非法：{entry['platform']!r}")
                if not isinstance(entry["machine"], str) or not SAFE_PLATFORM_TAG_RE.fullmatch(entry["machine"]):
                    fail(f"{env_rel}.machine 非法：{entry['machine']!r}")
                _validate_platform_tags(env_rel, "environment", entry["platform_tags"])
                if not isinstance(entry["requires_python"], str) or not entry["requires_python"].strip():
                    fail(f"{env_rel}.requires_python 必须为非空字符串")
                else:
                    try:
                        specs = _parse_specifier_text(entry["requires_python"])
                    except ValueError as exc:
                        fail(f"{env_rel}.requires_python 非法：{exc}")
                    else:
                        if isinstance(entry["python_version"], str) and MATRIX_PYTHON_RE.fullmatch(entry["python_version"]):
                            if not version_satisfies(entry["python_version"], specs):
                                fail(
                                    f"{env_rel}.requires_python={entry['requires_python']} "
                                    f"不包含环境 python_version={entry['python_version']}"
                                )
                expected_lock = (
                    "requirements.hashed.lock"
                    if env_id == primary
                    else f"requirements.{env_id}.hashed.lock"
                )
                if entry["hashed_lock"] != expected_lock:
                    fail(
                        f"{env_rel}.hashed_lock 非法：{entry['hashed_lock']!r}（期望 {expected_lock!r}）"
                    )
                if entry["source"] not in {"pip-cache", "wheelhouse", "pypi-json"}:
                    fail(f"{env_rel}.source 非法：{entry['source']!r}")
                env_artifacts, env_hash_map, env_unhashed = _validate_artifact_map(
                    env_rel,
                    env_pins,
                    entry["artifacts"],
                    entry["unhashed"],
                    {"pip-cache", "wheelhouse", "pypi-json"},
                )
                if env_unhashed:
                    pass
                coverage = entry["coverage"]
                if not isinstance(coverage, dict) or set(coverage) != HASHES_COVERAGE_KEYS:
                    fail(f"{env_rel}.coverage 字段非法（期望 {sorted(HASHES_COVERAGE_KEYS)}）")
                else:
                    values = list(coverage.values())
                    if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in values):
                        fail(f"{env_rel}.coverage 值必须为非负整数")
                    elif (
                        coverage["total_pins"] != len(env_pins)
                        or coverage["hashed_pins"] != len(env_artifacts)
                        or coverage["unhashed_pins"] != len(env_unhashed)
                        or coverage["hashed_pins"] + coverage["unhashed_pins"] != coverage["total_pins"]
                    ):
                        fail(f"{env_rel}.coverage 与实际 pin/哈希覆盖不一致")
                if env_id == primary:
                    if entry["artifacts"] != data.get("artifacts"):
                        fail(f"{relpath} environments[{primary}].artifacts 与顶层 artifacts 不一致")
                    if entry["unhashed"] != data.get("unhashed"):
                        fail(f"{relpath} environments[{primary}].unhashed 与顶层 unhashed 不一致")
                    for key, expected_hashes in hash_map.items():
                        if env_hash_map.get(key) != expected_hashes:
                            fail(f"{relpath} environments[{primary}] 哈希与顶层不一致：{key}")
        top_coverage = data.get("coverage")
        if not isinstance(top_coverage, dict) or set(top_coverage) != HASHES_COVERAGE_KEYS:
            fail(f"{relpath} coverage 字段非法（期望 {sorted(HASHES_COVERAGE_KEYS)}）")
        elif isinstance(environments, dict) and isinstance(primary, str) and isinstance(environments.get(primary), dict):
            if top_coverage != environments[primary].get("coverage"):
                fail(f"{relpath} coverage 与 primary environment coverage 不一致")
        supported_platforms: set[str] = set()
        if isinstance(environments, dict):
            for entry in environments.values():
                if isinstance(entry, dict) and isinstance(entry.get("platform"), str):
                    supported_platforms.add(entry["platform"])
        _validate_blocked_environments(
            relpath, data.get("blocked_environments"), list(supported), supported_platforms
        )
        _check_deterministic_json(relpath, text, data)
        print(
            f"{relpath}: hashed {len(artifacts_map)}/{len(pins)} pinned packages; "
            f"unhashed={len(unhashed)}; environments={env_count}"
        )

    if os.environ.get("CHECK_DEPS_VERIFY_HASHES", "0") == "1":
        cache_dir = Path(os.environ.get("CHECK_DEPS_CACHE_DIR", ""))
        if not cache_dir.is_dir():
            fail(f"哈希校验缓存目录不存在：{cache_dir}")
            return data, hash_map
        generator_path = Path(os.environ.get("CHECK_DEPS_GENERATOR", ""))
        if not generator_path.is_file():
            fail(f"缺少哈希生成器：{generator_path}")
            return data, hash_map
        spec = importlib.util.spec_from_file_location("generate_requirements_hashes", generator_path)
        if spec is None or spec.loader is None:
            fail(f"无法加载哈希生成器：{generator_path}")
            return data, hash_map
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            recomputed_all, recomputed_unhashed = module.scan_cache_artifacts_all(cache_dir, pins)
        except SystemExit as exc:
            fail(f"缓存扫描失败：{exc}")
            return data, hash_map
        for key in sorted(set(artifacts_map) | set(recomputed_all)):
            cached_options = recomputed_all.get(key)
            actual = artifacts_map.get(key)
            if actual is None:
                fail(f"{relpath} 缓存制品未记录在哈希清单：{key}")
                continue
            if not cached_options:
                fail(f"{relpath} 清单哈希在缓存中无对应制品：{key}")
                continue
            if not isinstance(actual, dict):
                continue
            actual_hashes = _normalize_sha256_field(actual.get("sha256"))
            matching_filename = [
                option
                for option in cached_options
                if option.get("filename") == actual.get("filename")
            ]
            if not matching_filename:
                fail(
                    f"{relpath} {key} 文件名与缓存制品不一致："
                    f"manifest={actual.get('filename')} cache="
                    f"{[option.get('filename') for option in cached_options]}"
                )
                continue
            if actual_hashes is None or not any(
                option.get("sha256") in actual_hashes for option in matching_filename
            ):
                fail(
                    f"{relpath} {key} 哈希与缓存制品不匹配："
                    f"manifest={actual.get('sha256')} cache="
                    f"{[option.get('sha256') for option in matching_filename]}"
                )
        if sorted(unhashed) != sorted(recomputed_unhashed):
            fail(
                f"{relpath} unhashed 与缓存扫描结果不一致："
                f"manifest={sorted(unhashed)} cache={sorted(recomputed_unhashed)}"
            )
        if not errors:
            print(f"hash verification against cache passed: {cache_dir}")
    return data, hash_map


def _validate_platform_packages(
    relpath: str,
    pins: dict[str, str],
    packages: object,
    *,
    platform_name: str,
    machine: str,
    python_version: str,
) -> dict[str, object]:
    if not isinstance(packages, dict):
        fail(f"{relpath} packages 必须为对象")
        return {"conditional_count": 0, "non_pure_keys": [], "pure_count": 0}
    package_keys = list(packages)
    if package_keys != sorted(package_keys):
        fail(f"{relpath} packages 未按 pin 排序（非确定性）")
    expected_pins = {f"{name}=={version}" for name, version in pins.items()}
    package_key_set = set(package_keys)
    for key in sorted(package_key_set - expected_pins):
        fail(f"{relpath} 孤立包条目（不在 requirements.lock）：{key}")
    for key in sorted(expected_pins - package_key_set):
        fail(f"{relpath} 缺少 lock pin 的平台条目（含直接依赖覆盖）：{key}")
    entry_keys = {
        "conditional_requirements",
        "environment",
        "platform_tags",
        "pure_python",
        "requires_python",
    }
    conditional_count = 0
    for key, entry in packages.items():
        if not isinstance(entry, dict) or set(entry) != entry_keys:
            fail(f"{relpath} {key} 条目字段非法（期望 {sorted(entry_keys)}）")
            continue
        environment = entry["environment"]
        if environment not in KNOWN_DEPLOY_ENVIRONMENTS:
            fail(f"{relpath} {key} 未知环境标记：{environment!r}")
        pure_python = entry["pure_python"]
        if not isinstance(pure_python, bool):
            fail(f"{relpath} {key} pure_python 必须为布尔值")
            pure_python = False
        tags = entry["platform_tags"]
        if (
            not isinstance(tags, list)
            or not tags
            or not all(isinstance(tag, str) and SAFE_PLATFORM_TAG_RE.fullmatch(tag) for tag in tags)
        ):
            fail(f"{relpath} {key} platform_tags 非法")
            tags = []
        elif tags != sorted(set(tags)):
            fail(f"{relpath} {key} platform_tags 未排序或重复")
        if pure_python:
            if environment != "any" or tags != ["any"]:
                fail(f"{relpath} {key} 纯 Python 包必须 environment=any 且 platform_tags=['any']")
        else:
            if environment == "any" or "any" in tags:
                fail(f"{relpath} {key} 非纯 Python 包不能标记为 any")
            elif environment == "linux" and not any(
                tag.startswith(("manylinux", "musllinux", "linux")) for tag in tags
            ):
                fail(f"{relpath} {key} environment=linux 但 platform_tags 无 Linux 标签：{tags}")
            elif environment == "darwin" and not any(tag.startswith("macosx") for tag in tags):
                fail(f"{relpath} {key} environment=darwin 但 platform_tags 无 macOS 标签：{tags}")
            elif environment == "win32" and not any(tag.startswith("win") for tag in tags):
                fail(f"{relpath} {key} environment=win32 但 platform_tags 无 Windows 标签：{tags}")
            if environment != platform_name:
                fail(
                    f"{relpath} {key} 平台包 environment={environment} 与 supported matrix "
                    f"platform={platform_name} 不一致"
                )
            if tags and not any(_tag_matches_machine(tag, machine) for tag in tags):
                fail(
                    f"{relpath} {key} platform_tags 无匹配 supported matrix "
                    f"machine={machine} 的标签：{tags}"
                )
        requires_python = entry["requires_python"]
        if requires_python is not None and (
            not isinstance(requires_python, str) or not requires_python.strip()
        ):
            fail(f"{relpath} {key} requires_python 必须为非空字符串或 null")
        elif isinstance(requires_python, str):
            try:
                package_specs = _parse_specifier_text(requires_python)
            except ValueError as exc:
                fail(f"{relpath} {key} requires_python 非法：{exc}")
            else:
                if not version_satisfies(python_version, package_specs):
                    fail(
                        f"{relpath} {key} requires_python={requires_python} 不包含 "
                        f"supported matrix Python {python_version}"
                    )
        conditionals = entry["conditional_requirements"]
        if not isinstance(conditionals, list):
            fail(f"{relpath} {key} conditional_requirements 必须为列表")
            continue
        normalized_conditionals: list[tuple[str, str]] = []
        for conditional in conditionals:
            if not isinstance(conditional, dict) or set(conditional) != {"marker", "requirement"}:
                fail(f"{relpath} {key} 条件依赖条目字段必须为 marker/requirement")
                continue
            requirement = conditional["requirement"]
            marker = conditional["marker"]
            if not isinstance(requirement, str) or not REQUIREMENT_RE.fullmatch(requirement):
                fail(f"{relpath} {key} 条件依赖 requirement 非法：{requirement!r}")
            if isinstance(marker, str):
                _validate_marker(relpath, key, marker)
            else:
                fail(f"{relpath} {key} 条件依赖 marker 必须为字符串")
            if isinstance(requirement, str) and isinstance(marker, str):
                normalized_conditionals.append((requirement, marker))
                conditional_count += 1
        if normalized_conditionals != sorted(normalized_conditionals):
            fail(f"{relpath} {key} conditional_requirements 未排序（非确定性）")
    non_pure_keys = sorted(
        key
        for key, entry in packages.items()
        if isinstance(entry, dict) and entry.get("pure_python") is False
    )
    pure_count = sum(
        1
        for entry in packages.values()
        if isinstance(entry, dict) and entry.get("pure_python") is True
    )
    return {
        "conditional_count": conditional_count,
        "non_pure_keys": non_pure_keys,
        "pure_count": pure_count,
    }


def _validate_platform_environment_entry(
    relpath: str,
    env_id: str,
    entry: object,
    pins: dict[str, str],
    primary_env: str,
) -> tuple[dict | None, dict[str, object] | None]:
    env_rel = f"{relpath} environments.{env_id}"
    if not isinstance(entry, dict) or set(entry) != PLATFORM_ENV_KEYS:
        fail(f"{env_rel} 字段非法（期望 {sorted(PLATFORM_ENV_KEYS)}）")
        return None, None
    if not isinstance(entry["implementation"], str) or not entry["implementation"].strip():
        fail(f"{env_rel}.implementation 必须为非空字符串")
    env_pins = _validate_env_pins(
        relpath,
        f"environments.{env_id}",
        entry["pins"],
        require_primary_pins=pins if env_id == primary_env else None,
    )
    if env_pins is None:
        env_pins = pins
    python_version = entry["python_version"]
    if not isinstance(python_version, str) or not MATRIX_PYTHON_RE.fullmatch(python_version):
        fail(f"{env_rel}.python_version 非法：{python_version!r}")
        python_version = "0.0"
    platform_name = entry["platform"]
    if platform_name not in KNOWN_ENVIRONMENTS:
        fail(f"{env_rel}.platform 非法：{platform_name!r}")
        platform_name = "linux"
    machine = entry["machine"]
    if not isinstance(machine, str) or not SAFE_PLATFORM_TAG_RE.fullmatch(machine):
        fail(f"{env_rel}.machine 非法：{machine!r}")
        machine = "x86_64"
    _validate_platform_tags(env_rel, "environment", entry["platform_tags"])
    requires_python = entry["requires_python"]
    if not isinstance(requires_python, str) or not requires_python.strip():
        fail(f"{env_rel}.requires_python 必须为非空字符串")
    else:
        try:
            specs = _parse_specifier_text(requires_python)
        except ValueError as exc:
            fail(f"{env_rel}.requires_python 非法：{exc}")
        else:
            if not version_satisfies(python_version, specs):
                fail(
                    f"{env_rel}.requires_python={requires_python} 不包含 "
                    f"supported matrix Python {python_version}"
                )
    expected_lock = (
        "requirements.hashed.lock"
        if env_id == primary_env
        else f"requirements.{env_id}.hashed.lock"
    )
    if entry["hashed_lock"] != expected_lock:
        fail(f"{env_rel}.hashed_lock 非法：{entry['hashed_lock']!r}（期望 {expected_lock!r}）")
    packages_result = _validate_platform_packages(
        env_rel,
        env_pins,
        entry["packages"],
        platform_name=platform_name,
        machine=machine,
        python_version=python_version,
    )
    platform_specific = entry["platform_specific_packages"]
    if (
        not isinstance(platform_specific, list)
        or not all(isinstance(item, str) and item.strip() for item in platform_specific)
    ):
        fail(f"{env_rel} platform_specific_packages 必须为字符串列表")
    elif platform_specific != sorted(set(platform_specific)):
        fail(f"{env_rel} platform_specific_packages 未排序或重复")
    elif platform_specific != packages_result["non_pure_keys"]:
        fail(
            f"{env_rel} platform_specific_packages 与 packages 不一致"
            f"（期望 {packages_result['non_pure_keys']}，实际 {platform_specific}）"
        )
    coverage = entry["coverage"]
    if not isinstance(coverage, dict) or set(coverage) != PLATFORM_COVERAGE_KEYS:
        fail(f"{env_rel}.coverage 字段非法（期望 {sorted(PLATFORM_COVERAGE_KEYS)}）")
    else:
        values = list(coverage.values())
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in values):
            fail(f"{env_rel}.coverage 值必须为非负整数")
        elif (
            coverage["total_pins"] != len(env_pins)
            or coverage["wheel_pins"] != len(env_pins)
            or coverage["pure_python_pins"] != packages_result["pure_count"]
            or coverage["platform_specific_pins"] != len(packages_result["non_pure_keys"])
        ):
            fail(f"{env_rel}.coverage 与 packages 覆盖不一致")
    details = {
        "implementation": entry["implementation"],
        "machine": machine,
        "pins": env_pins,
        "platform": platform_name,
        "platform_tags": entry["platform_tags"],
        "python_version": python_version,
        "requires_python": requires_python,
        "hashed_lock": entry["hashed_lock"],
    }
    return details, packages_result


def check_platform_manifest(pins: dict[str, str]) -> tuple[dict | None, dict]:
    relpath = "requirements.platform.json"
    path = root / relpath
    if not path.is_file():
        fail(f"缺少 {relpath}")
        return None, {}
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"{relpath} JSON 解析失败：{exc}")
        return None, {}
    if not isinstance(data, dict):
        fail(f"{relpath} 顶层必须为对象")
        return None, {}
    schema_version = data.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version not in (1, 2):
        fail(f"{relpath} schema_version 非法：{schema_version!r}（期望 1 或 2）")
    legacy_keys = {
        "environment_markers",
        "generated_on",
        "lock_platform_neutral",
        "lockfile",
        "machine",
        "packages",
        "platform",
        "platform_specific_packages",
        "python_version",
        "required_wheelhouse_actions",
        "requires_python",
        "schema_version",
        "supported_environments",
        "unsupported_platforms_reason",
    }
    expected_keys = legacy_keys if schema_version == 1 else legacy_keys | {
        "blocked_environments",
        "coverage",
        "environments",
        "primary_environment",
    }
    if set(data) != expected_keys:
        fail(f"{relpath} 顶层字段非法（期望 {sorted(expected_keys)}，实际 {sorted(data)}）")
    _check_generated_on(relpath, data.get("generated_on"))
    matrix = _validate_supported_matrix(relpath, data)
    if matrix is not None:
        _generated_on_matches_matrix(relpath, data.get("generated_on"), matrix)
        _check_environment_gate(relpath, matrix)
    if data.get("lockfile") != "requirements.lock":
        fail(f"{relpath} lockfile 必须为 'requirements.lock'")
    if data.get("lock_platform_neutral") is not True:
        fail(f"{relpath} lock_platform_neutral 必须为 true（lock 保持平台中立精确 pin）")

    platform_specific_packages = data.get("platform_specific_packages")
    if (
        not isinstance(platform_specific_packages, list)
        or not all(isinstance(item, str) and item.strip() for item in platform_specific_packages)
    ):
        fail(f"{relpath} platform_specific_packages 必须为字符串列表")
    elif platform_specific_packages != sorted(set(platform_specific_packages)):
        fail(f"{relpath} platform_specific_packages 未排序或重复")

    top_machine = matrix["machine"] if matrix is not None else data.get("machine", "")
    top_platform = matrix["platform"] if matrix is not None else data.get("platform", "")
    top_python = matrix["python_version"] if matrix is not None else data.get("python_version", "")
    packages_result = _validate_platform_packages(
        relpath,
        pins,
        data.get("packages"),
        platform_name=top_platform,
        machine=top_machine,
        python_version=top_python,
    )
    if isinstance(platform_specific_packages, list) and platform_specific_packages != packages_result["non_pure_keys"]:
        fail(
            f"{relpath} platform_specific_packages 与 packages 不一致"
            f"（期望 {packages_result['non_pure_keys']}，实际 {platform_specific_packages}）"
        )

    env_details_map: dict[str, dict] = {}
    env_package_stats: dict[str, dict] = {}
    if schema_version == 2:
        environments = data.get("environments")
        supported = matrix["supported_environments"] if matrix is not None else []
        primary = matrix["primary_environment"] if matrix is not None else ""
        if not isinstance(environments, dict):
            fail(f"{relpath} environments 必须为对象")
            environments = {}
        else:
            env_keys = list(environments)
            if env_keys != sorted(env_keys):
                fail(f"{relpath} environments 未排序（非确定性）")
            if set(env_keys) != set(supported):
                fail(
                    f"{relpath} environments 键与 supported_environments 不一致"
                    f"（environments={env_keys}, supported={supported}）"
                )
            for env_id, entry in environments.items():
                details, stats = _validate_platform_environment_entry(
                    relpath, env_id, entry, pins, primary
                )
                if details is not None:
                    env_details_map[env_id] = details
                if stats is not None:
                    env_package_stats[env_id] = stats
            if isinstance(environments.get(primary), dict):
                if environments[primary].get("packages") != data.get("packages"):
                    fail(
                        f"{relpath} environments[{primary}].packages 与顶层 primary packages 不一致"
                    )
                if environments[primary].get("pins") != {name: pins[name] for name in sorted(pins)}:
                    fail(
                        f"{relpath} environments[{primary}].pins 与 requirements.lock 不一致"
                    )
                if data.get("coverage") != environments[primary].get("coverage"):
                    fail(f"{relpath} coverage 与 primary environment coverage 不一致")
        if not isinstance(data.get("coverage"), dict):
            fail(f"{relpath} coverage 必须为对象")
        supported_platforms = {
            details.get("platform")
            for details in env_details_map.values()
            if isinstance(details.get("platform"), str)
        }
        _validate_blocked_environments(
            relpath,
            data.get("blocked_environments"),
            list(supported),
            supported_platforms,
        )
    else:
        supported = matrix["supported_environments"] if matrix is not None else []
        supported_platforms = {matrix["platform"]} if matrix is not None else set()

    expected_unsupported = set(KNOWN_ENVIRONMENTS) - supported_platforms if matrix is not None else set()
    for field in ("unsupported_platforms_reason", "required_wheelhouse_actions"):
        mapping = data.get(field)
        if not isinstance(mapping, dict):
            fail(f"{relpath} {field} 必须为对象")
            continue
        if matrix is not None and set(mapping) != expected_unsupported:
            fail(
                f"{relpath} {field} 平台键非法（期望 {sorted(expected_unsupported)}，"
                f"实际 {sorted(mapping)}）"
            )
        for env_name, message in mapping.items():
            if env_name not in KNOWN_ENVIRONMENTS:
                fail(f"{relpath} {field} 含未知平台：{env_name!r}")
            if not isinstance(message, str) or not message.strip():
                fail(f"{relpath} {field}.{env_name} 必须为非空字符串")

    markers = data.get("environment_markers")
    if not isinstance(markers, dict):
        fail(f"{relpath} environment_markers 必须为对象")
    else:
        marker_keys = list(markers)
        if marker_keys != sorted(marker_keys):
            fail(f"{relpath} environment_markers 未排序（非确定性）")
        if set(marker_keys) != set(KNOWN_ENVIRONMENTS):
            fail(
                f"{relpath} environment_markers 平台标记非法（期望 {list(KNOWN_ENVIRONMENTS)}，"
                f"实际 {marker_keys}）"
            )
        for env_name, marker_entry in markers.items():
            if env_name not in KNOWN_ENVIRONMENTS:
                fail(f"{relpath} 未知平台标记：{env_name!r}")
                continue
            if not isinstance(marker_entry, dict) or set(marker_entry) != {
                "notes",
                "supported",
                "wheel_tags",
            }:
                fail(f"{relpath} environment_markers.{env_name} 字段非法")
                continue
            if not isinstance(marker_entry["supported"], bool):
                fail(f"{relpath} environment_markers.{env_name}.supported 必须为布尔值")
            elif matrix is not None:
                expected_supported = env_name in supported_platforms
                if marker_entry["supported"] is not expected_supported:
                    fail(
                        f"{relpath} environment_markers.{env_name}.supported={marker_entry['supported']} "
                        f"与 supported matrix 不一致（期望 {expected_supported}）"
                    )
            if not isinstance(marker_entry["notes"], str) or not marker_entry["notes"].strip():
                fail(f"{relpath} environment_markers.{env_name}.notes 必须为非空字符串")
            wheel_tags = marker_entry["wheel_tags"]
            if (
                not isinstance(wheel_tags, list)
                or not wheel_tags
                or not all(isinstance(item, str) and WHEEL_TAG_GLOB_RE.fullmatch(item) for item in wheel_tags)
            ):
                fail(f"{relpath} environment_markers.{env_name}.wheel_tags 非法")
            elif wheel_tags != sorted(set(wheel_tags)):
                fail(f"{relpath} environment_markers.{env_name}.wheel_tags 未排序或重复")

    _check_deterministic_json(relpath, text, data)
    pure_count = packages_result["pure_count"]
    print(
        f"{relpath}: {len(data.get('packages', {})) if isinstance(data.get('packages'), dict) else 0} packages; "
        f"pure_python={pure_count}; "
        f"platform_specific={len(packages_result['non_pure_keys'])}; "
        f"environments={'/'.join(KNOWN_ENVIRONMENTS)}; "
        f"conditional_markers={packages_result['conditional_count']}; "
        f"supported={'/'.join(matrix['supported_environments']) if matrix else 'invalid'}"
    )
    return matrix, data


def _validate_marker_packages(
    relpath: str,
    pins: dict[str, str],
    packages: object,
    platform_packages: object,
    *,
    python_version: str,
    platform_name: str,
    machine: str,
) -> int:
    if not isinstance(packages, dict):
        fail(f"{relpath} packages 必须为对象")
        return 0
    package_keys = list(packages)
    if package_keys != sorted(package_keys):
        fail(f"{relpath} packages 未按 pin 排序（非确定性）")
    expected_pins = {f"{name}=={version}" for name, version in pins.items()}
    package_key_set = set(package_keys)
    for key in sorted(package_key_set - expected_pins):
        fail(f"{relpath} 孤立包条目（不在 requirements.lock）：{key}")
    for key in sorted(expected_pins - package_key_set):
        fail(f"{relpath} 缺少 lock pin 的环境 marker 条目：{key}")
    pure_marker = f'python_version == "{python_version}"'
    platform_marker = (
        f'sys_platform == "{platform_name}" and '
        f'platform_machine == "{machine}" and '
        f'python_version == "{python_version}"'
    )
    entry_keys = {"conditional_requirements", "marker", "pure_python"}
    marker_count = 0
    for key, entry in packages.items():
        if not isinstance(entry, dict) or set(entry) != entry_keys:
            fail(f"{relpath} {key} 条目字段非法（期望 {sorted(entry_keys)}）")
            continue
        pure_python = entry["pure_python"]
        if not isinstance(pure_python, bool):
            fail(f"{relpath} {key} pure_python 必须为布尔值")
            pure_python = False
        marker = entry["marker"]
        if not isinstance(marker, str):
            fail(f"{relpath} {key} marker 必须为字符串")
        else:
            _validate_marker(relpath, key, marker)
            marker_count += 1
            expected_marker = pure_marker if pure_python else platform_marker
            if marker != expected_marker:
                fail(
                    f"{relpath} {key} marker 与 supported matrix 不一致"
                    f"（期望 {expected_marker}，实际 {marker}）"
                )
        if isinstance(platform_packages, dict) and key in platform_packages:
            platform_entry = platform_packages[key]
            if isinstance(platform_entry, dict):
                if platform_entry.get("pure_python") is not pure_python:
                    fail(f"{relpath} {key} pure_python 与 requirements.platform.json 不一致")
                if entry["conditional_requirements"] != platform_entry.get(
                    "conditional_requirements"
                ):
                    fail(
                        f"{relpath} {key} conditional_requirements 与 "
                        "requirements.platform.json 不一致"
                    )
        conditionals = entry["conditional_requirements"]
        if not isinstance(conditionals, list):
            fail(f"{relpath} {key} conditional_requirements 必须为列表")
            continue
        normalized_conditionals: list[tuple[str, str]] = []
        for conditional in conditionals:
            if not isinstance(conditional, dict) or set(conditional) != {"marker", "requirement"}:
                fail(f"{relpath} {key} 条件依赖条目字段必须为 marker/requirement")
                continue
            requirement = conditional["requirement"]
            conditional_marker = conditional["marker"]
            if not isinstance(requirement, str) or not REQUIREMENT_RE.fullmatch(requirement):
                fail(f"{relpath} {key} 条件依赖 requirement 非法：{requirement!r}")
            if isinstance(conditional_marker, str):
                _validate_marker(relpath, key, conditional_marker)
            else:
                fail(f"{relpath} {key} 条件依赖 marker 必须为字符串")
            if isinstance(requirement, str) and isinstance(conditional_marker, str):
                normalized_conditionals.append((requirement, conditional_marker))
        if normalized_conditionals != sorted(normalized_conditionals):
            fail(f"{relpath} {key} conditional_requirements 未排序（非确定性）")
    return marker_count


def check_markers_manifest(
    pins: dict[str, str], matrix: dict | None, platform_data: dict
) -> None:
    relpath = "requirements.markers.json"
    path = root / relpath
    if not path.is_file():
        fail(f"缺少 {relpath}")
        return
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"{relpath} JSON 解析失败：{exc}")
        return
    if not isinstance(data, dict):
        fail(f"{relpath} 顶层必须为对象")
        return
    schema_version = data.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version not in (1, 2):
        fail(f"{relpath} schema_version 非法：{schema_version!r}（期望 1 或 2）")
    legacy_keys = {
        "generated_on",
        "lockfile",
        "packages",
        "schema_version",
        "supported_environments",
    }
    expected_keys = legacy_keys if schema_version == 1 else legacy_keys | {
        "environments",
        "primary_environment",
    }
    if set(data) != expected_keys:
        fail(f"{relpath} 顶层字段非法（期望 {sorted(expected_keys)}，实际 {sorted(data)}）")
    _check_generated_on(relpath, data.get("generated_on"))
    _generated_on_matches_matrix(relpath, data.get("generated_on"), matrix)
    if data.get("lockfile") != "requirements.lock":
        fail(f"{relpath} lockfile 必须为 'requirements.lock'")
    supported = data.get("supported_environments")
    if not isinstance(supported, list) or not all(isinstance(item, str) for item in supported):
        fail(f"{relpath} supported_environments 必须为字符串列表")
        supported = []
    else:
        if supported != sorted(set(supported)):
            fail(f"{relpath} supported_environments 未排序或重复")
        if matrix is not None and supported != matrix["supported_environments"]:
            fail(
                f"{relpath} supported_environments 与 requirements.platform.json 不一致"
                f"（期望 {matrix['supported_environments']}，实际 {supported}）"
            )
    if schema_version == 2 and matrix is not None:
        if data.get("primary_environment") != matrix["primary_environment"]:
            fail(
                f"{relpath} primary_environment 与 requirements.platform.json 不一致"
                f"（期望 {matrix['primary_environment']}，实际 {data.get('primary_environment')}）"
            )
    python_version = matrix["python_version"] if matrix is not None else platform_data.get("python_version", "")
    platform_name = matrix["platform"] if matrix is not None else platform_data.get("platform", "")
    machine = matrix["machine"] if matrix is not None else platform_data.get("machine", "")
    marker_count = _validate_marker_packages(
        relpath,
        pins,
        data.get("packages"),
        platform_data.get("packages") if isinstance(platform_data, dict) else None,
        python_version=python_version,
        platform_name=platform_name,
        machine=machine,
    )
    if schema_version == 2:
        environments = data.get("environments")
        platform_envs = platform_data.get("environments") if isinstance(platform_data, dict) else None
        if not isinstance(environments, dict):
            fail(f"{relpath} environments 必须为对象")
        else:
            env_keys = list(environments)
            if env_keys != sorted(env_keys):
                fail(f"{relpath} environments 未排序（非确定性）")
            if set(env_keys) != set(supported):
                fail(f"{relpath} environments 键与 supported_environments 不一致")
            primary_env = matrix["primary_environment"] if matrix is not None else ""
            for env_id, entry in environments.items():
                env_rel = f"{relpath} environments.{env_id}"
                if not isinstance(entry, dict) or set(entry) != {
                    "machine",
                    "packages",
                    "pins",
                    "platform",
                    "python_version",
                }:
                    fail(f"{env_rel} 字段非法（期望 machine/packages/pins/platform/python_version）")
                    continue
                env_pins = _validate_env_pins(
                    relpath,
                    f"environments.{env_id}",
                    entry.get("pins"),
                    require_primary_pins=pins if env_id == primary_env else None,
                )
                if env_pins is None:
                    env_pins = pins
                env_platform_entry = (
                    platform_envs.get(env_id)
                    if isinstance(platform_envs, dict)
                    else None
                )
                if isinstance(env_platform_entry, dict):
                    for field in ("machine", "platform", "python_version"):
                        if entry.get(field) != env_platform_entry.get(field):
                            fail(
                                f"{env_rel}.{field} 与 requirements.platform.json 不一致"
                                f"（期望 {env_platform_entry.get(field)!r}，实际 {entry.get(field)!r}）"
                            )
                    if entry.get("pins") != env_platform_entry.get("pins"):
                        fail(
                            f"{env_rel}.pins 与 requirements.platform.json 不一致"
                        )
                _validate_marker_packages(
                    env_rel,
                    env_pins,
                    entry.get("packages"),
                    env_platform_entry.get("packages")
                    if isinstance(env_platform_entry, dict)
                    else None,
                    python_version=entry.get("python_version", python_version),
                    platform_name=entry.get("platform", platform_name),
                    machine=entry.get("machine", machine),
                )
        if isinstance(platform_data, dict):
            for env_id, entry in (platform_envs or {}).items():
                if env_id not in (environments or {}):
                    fail(f"{relpath} environments 缺少 requirements.platform.json 中的环境：{env_id}")
    _check_deterministic_json(relpath, text, data)
    environment_count = len(data.get("environments", {})) if isinstance(data.get("environments"), dict) else 1
    print(
        f"{relpath}: {marker_count} package markers; coverage {len(data.get('packages', {}))}/{len(pins)} pins; "
        f"environments={environment_count}"
    )


def _check_env_hashed_lock(
    relpath: str,
    pins: dict[str, str],
    env_id: str,
    matrix: dict | None,
    hashes_data: dict | None,
    env_hash_map: dict[str, list[str]],
) -> str:
    path = root / relpath
    if not path.is_file():
        fail(f"缺少 {relpath}")
        return ""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header_lines: list[str] = []
    for raw in lines:
        if raw.strip() and not raw.lstrip().startswith("#"):
            break
        header_lines.append(raw)
    header = "\n".join(header_lines)
    if env_id not in header:
        fail(
            f"{relpath} 头部缺少受支持环境声明：{env_id}"
            f"（受支持平台 {env_id}；多平台需补 wheelhouse 后重生成）"
        )
    if "supported platform" not in header:
        fail(f"{relpath} 头部需声明 supported platform 与多平台重生成指引")
    if "--require-hashes" not in header or relpath not in header:
        fail(
            f"{relpath} 头部缺少 pip --require-hashes -r {relpath} 安装指引"
        )

    entries: list[tuple[str, str, list[str]]] = []
    buffer = ""
    start_lineno = 0
    parse_errors_before = len(errors)
    for lineno, raw in enumerate(lines, 1):
        if not buffer and (not raw.strip() or raw.lstrip().startswith("#")):
            continue
        stripped = raw.rstrip()
        continued = stripped.endswith("\\")
        segment = stripped[:-1].strip() if continued else stripped.strip()
        if not buffer:
            start_lineno = lineno
            buffer = segment
        else:
            buffer = f"{buffer} {segment}".strip()
        if continued:
            continue
        logical = buffer
        buffer = ""
        tokens = logical.split()
        if not tokens:
            fail(f"{relpath}:{start_lineno} 空的逻辑行")
            continue
        pin_token = tokens[0]
        match = PIN_RE.fullmatch(pin_token)
        if not match:
            fail(f"{relpath}:{start_lineno} 非精确锁定行（需 name==version --hash=sha256:...）：{pin_token}")
            continue
        raw_name, version = match.group(1), match.group(2)
        name = normalize_name(raw_name)
        if raw_name != name:
            fail(f"{relpath}:{start_lineno} 包名未规范化（期望 {name}）：{raw_name}")
        hashes: list[str] = []
        line_bad = False
        for token in tokens[1:]:
            hash_match = HASHED_HASH_TOKEN_RE.fullmatch(token)
            if not hash_match:
                fail(f"{relpath}:{start_lineno} 非法哈希/选项（需 --hash=sha256:<64hex>）：{token}")
                line_bad = True
                continue
            hashes.append(hash_match.group(1))
        if not hashes and not line_bad:
            fail(f"{relpath}:{start_lineno} {pin_token} 缺少 --hash=sha256:<64hex> 哈希")
            continue
        if not line_bad and len(hashes) != len(set(hashes)):
            fail(f"{relpath}:{start_lineno} {pin_token} 重复哈希")
        if not line_bad and hashes != sorted(hashes):
            fail(f"{relpath}:{start_lineno} {pin_token} 哈希未排序（非确定性）")
        entries.append((name, version, hashes))
    if buffer:
        fail(f"{relpath}:{start_lineno} 续行未结束（末尾存在孤立反斜杠）")

    names = [name for name, _version, _hashes in entries]
    if names != sorted(names):
        fail(f"{relpath} 未按规范包名排序（非确定性）")
    seen_names: set[str] = set()
    for name, version, hashes in entries:
        if name in seen_names:
            fail(f"{relpath} 重复包：{name}")
            continue
        seen_names.add(name)
        key = f"{name}=={version}"
        if name not in pins:
            fail(f"{relpath} 孤立 pin（不在环境 pin 集）：{key}")
            continue
        if pins[name] != version:
            fail(
                f"{relpath} pin 版本与环境 pin 集不一致：{key}"
                f"（环境 pin 为 {name}=={pins[name]}）"
            )
            continue
        expected_hashes = env_hash_map.get(key)
        if expected_hashes is None:
            if hashes_data is not None:
                fail(f"{relpath} {key} 的哈希在 requirements.hashes.json 中缺失")
            continue
        actual_hashes = sorted(set(hashes))
        if actual_hashes != expected_hashes:
            fail(
                f"{relpath} {key} 哈希与 requirements.hashes.json 不一致："
                f"hashed={actual_hashes} manifest={expected_hashes}"
            )
    for name in sorted(set(pins) - seen_names):
        fail(f"{relpath} 缺少 lock pin：{name}=={pins[name]}")

    # 确定性字节复核：必须与生成器从 lock + hashes JSON 重算的文本逐字节一致。
    if hashes_data is not None and len(errors) == parse_errors_before:
        generator_path = Path(os.environ.get("CHECK_DEPS_GENERATOR", ""))
        if not generator_path.is_file():
            fail(f"缺少哈希生成器：{generator_path}")
        else:
            spec = importlib.util.spec_from_file_location(
                "generate_requirements_hashes_check", generator_path
            )
            if spec is None or spec.loader is None:
                fail(f"无法加载哈希生成器：{generator_path}")
            else:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                supported = (
                    list(matrix["supported_environments"])
                    if matrix is not None and matrix.get("supported_environments")
                    else list(hashes_data.get("supported_environments", [])) or [env_id]
                )
                if env_id not in supported:
                    supported = sorted(set(supported) | {env_id})
                try:
                    expected_text = module.build_hashed_lock(
                        pins,
                        hashes_data,
                        supported,
                        environment=env_id,
                        lock_filename=relpath,
                    )  # pins is the environment pin set; generator reads env entry pins
                except SystemExit as exc:
                    fail(f"{relpath} 无法按生成器复核：{exc}")
                else:
                    if text != expected_text:
                        fail(
                            f"{relpath} 与生成器确定性输出不一致（需由 "
                            "scripts/ci/generate-requirements-hashes.py 重新生成）"
                        )
    if len(errors) == parse_errors_before:
        print(
            f"{relpath}: {len(entries)} hashed pins; supported={env_id}; "
            "format=--require-hashes"
        )
    return text


def _wheel_filename_platform_tags(filename: str) -> tuple[list[str], bool] | None:
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return None
    abi_tags = parts[-2].split(".")
    platform_tags = parts[-1].split(".")
    pure = all(tag == "none" for tag in abi_tags) and all(tag == "any" for tag in platform_tags)
    if pure:
        return ["any"], True
    return sorted({tag for tag in platform_tags if tag != "any"}), False


def _cross_check_manifests(hashes_data: dict | None, platform_data: dict | None) -> None:
    if not isinstance(hashes_data, dict) or not isinstance(platform_data, dict):
        return
    if hashes_data.get("schema_version") != 2 or platform_data.get("schema_version") != 2:
        return
    h_envs = hashes_data.get("environments")
    p_envs = platform_data.get("environments")
    if not isinstance(h_envs, dict) or not isinstance(p_envs, dict):
        return
    if set(h_envs) != set(p_envs):
        fail(
            "requirements.hashes.json 与 requirements.platform.json 环境集合不一致"
            f"（hashes={sorted(h_envs)}, platform={sorted(p_envs)}）"
        )
    for env_id in sorted(set(h_envs) & set(p_envs)):
        h_entry = h_envs[env_id]
        p_entry = p_envs[env_id]
        if not isinstance(h_entry, dict) or not isinstance(p_entry, dict):
            continue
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
            if h_entry.get(field) != p_entry.get(field):
                fail(
                    f"requirements.hashes.json environments.{env_id}.{field} 与 "
                    f"requirements.platform.json 不一致（hashes={h_entry.get(field)!r}, "
                    f"platform={p_entry.get(field)!r}）"
                )
        h_cov = h_entry.get("coverage")
        p_cov = p_entry.get("coverage")
        if isinstance(h_cov, dict) and isinstance(p_cov, dict):
            if (
                h_cov.get("total_pins") != p_cov.get("total_pins")
                or h_cov.get("hashed_pins") != p_cov.get("wheel_pins")
                or h_cov.get("unhashed_pins") != 0
            ):
                fail(
                    f"requirements.hashes.json environments.{env_id}.coverage 与 "
                    "requirements.platform.json coverage 不一致"
                )
        artifacts = h_entry.get("artifacts")
        packages = p_entry.get("packages")
        if isinstance(artifacts, dict) and isinstance(packages, dict):
            if set(artifacts) != set(packages):
                fail(
                    f"requirements.hashes.json environments.{env_id}.artifacts 与 "
                    "requirements.platform.json packages pin 集合不一致"
                )
            for key in sorted(set(artifacts) & set(packages)):
                artifact = artifacts.get(key)
                package = packages.get(key)
                if not isinstance(artifact, dict) or not isinstance(package, dict):
                    continue
                if package.get("filename") is not None and package.get("filename") != artifact.get("filename"):
                    fail(f"requirements.platform.json environments.{env_id} {key} filename 与 hashes 不一致")
                if package.get("sha256") is not None and package.get("sha256") != artifact.get("sha256"):
                    fail(f"requirements.platform.json environments.{env_id} {key} sha256 与 hashes 不一致")
                if env_id == hashes_data.get("primary_environment"):
                    continue
                parsed = _wheel_filename_platform_tags(str(artifact.get("filename", "")))
                if parsed is None:
                    fail(f"requirements.hashes.json environments.{env_id} {key} filename 非法：{artifact.get('filename')!r}")
                    continue
                tags, pure = parsed
                if package.get("pure_python") is not pure:
                    fail(
                        f"requirements.platform.json environments.{env_id} {key} pure_python "
                        f"与 wheel 文件名不一致（wheel pure={pure}）"
                    )
                if package.get("platform_tags") != tags:
                    fail(
                        f"requirements.platform.json environments.{env_id} {key} platform_tags "
                        f"与 wheel 文件名不一致（wheel={tags}，实际={package.get('platform_tags')}）"
                    )


def check_web_lock() -> None:
    web = root / "web"
    package_path = web / "package.json"
    lock_path = web / "package-lock.json"
    if not package_path.is_file():
        fail("缺少 web/package.json")
        return
    if not lock_path.is_file():
        fail("缺少 web/package-lock.json")
        return

    forbidden_names = ("npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")
    for name in forbidden_names:
        if (web / name).exists():
            fail(f"web/{name} 与 npm package-lock.json 重复，需保持单一包管理器")
    for name in forbidden_names:
        if name == "npm-shrinkwrap.json":
            continue
        if (root / name).exists():
            fail(f"仓库根目录存在多余锁文件 {name}，只允许 web/package-lock.json")
    if (root / "package-lock.json").exists():
        fail("仓库根目录存在多余锁文件 package-lock.json，只允许 web/package-lock.json")

    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"web JSON 解析失败：{exc}")
        return
    if not isinstance(package, dict) or not isinstance(lock, dict):
        fail("web/package.json 与 web/package-lock.json 顶层必须为对象")
        return

    lockfile_version = lock.get("lockfileVersion")
    if (
        not isinstance(lockfile_version, int)
        or isinstance(lockfile_version, bool)
        or lockfile_version not in (2, 3)
    ):
        fail(f"web/package-lock.json lockfileVersion 非法：{lockfile_version!r}（期望 2 或 3）")

    packages = lock.get("packages")
    if not isinstance(packages, dict):
        fail("web/package-lock.json 缺少 packages 映射（lockfileVersion 2/3 契约）")
        return
    root_package = packages.get("")
    if not isinstance(root_package, dict):
        fail('web/package-lock.json 缺少 packages[""]')
        return

    total_direct = 0
    for section in ("dependencies", "devDependencies"):
        expected = package.get(section) or {}
        locked = root_package.get(section) or {}
        if not isinstance(expected, dict) or not isinstance(locked, dict):
            fail(f"web {section} 必须为对象")
            continue
        total_direct += len(expected)
        missing = sorted(set(expected) - set(locked))
        extra = sorted(set(locked) - set(expected))
        changed = sorted(
            name for name in set(expected) & set(locked) if expected[name] != locked[name]
        )
        if missing:
            fail(f"web/package-lock.json packages[\"\"].{section} 缺少：{', '.join(missing)}")
        if extra:
            fail(f"web/package-lock.json packages[\"\"].{section} 多出：{', '.join(extra)}")
        for name in changed:
            fail(
                f"web {section}.{name} 约束不一致：package.json={expected[name]} "
                f"lock={locked[name]}"
            )
        for dependency in sorted(expected):
            if f"node_modules/{dependency}" not in packages:
                fail(f"web/package-lock.json packages 缺少已解析条目：node_modules/{dependency}")

    print(
        f"web/package-lock.json: lockfileVersion={lockfile_version}, "
        f"direct dependencies={total_direct}"
    )


pins = check_python_lock()
matrix, platform_data = check_platform_manifest(pins)
check_markers_manifest(pins, matrix, platform_data)
hashes_data, hash_map = check_hash_manifest(pins, matrix)
_cross_check_manifests(hashes_data, platform_data)
hashed_lock_text = ""
if (
    isinstance(hashes_data, dict)
    and hashes_data.get("schema_version") == 2
    and isinstance(hashes_data.get("environments"), dict)
):
    environments = hashes_data["environments"]
    primary_env = hashes_data.get("primary_environment")
    for env_id in sorted(environments):
        entry = environments[env_id]
        if not isinstance(entry, dict):
            continue
        env_hash_map: dict[str, list[str]] = {}
        artifacts = entry.get("artifacts")
        if isinstance(artifacts, dict):
            for key, artifact in artifacts.items():
                if isinstance(key, str) and isinstance(artifact, dict):
                    normalized = _normalize_sha256_field(artifact.get("sha256"))
                    if normalized is not None:
                        env_hash_map[key] = normalized
        env_pins = pins
        if isinstance(entry.get("pins"), dict) and entry["pins"]:
            parsed_env_pins: dict[str, str] = {}
            for name, version in entry["pins"].items():
                if isinstance(name, str) and isinstance(version, str):
                    parsed_env_pins[normalize_name(name)] = version
            if parsed_env_pins:
                env_pins = parsed_env_pins
        relpath = entry.get("hashed_lock")
        if not isinstance(relpath, str) or not HASHED_LOCK_NAME_RE.fullmatch(relpath):
            relpath = (
                "requirements.hashed.lock"
                if env_id == primary_env
                else f"requirements.{env_id}.hashed.lock"
            )
        text_for_env = _check_env_hashed_lock(
            relpath, env_pins, env_id, matrix, hashes_data, env_hash_map
        )
        if env_id == primary_env:
            hashed_lock_text = text_for_env
else:
    primary_env = matrix["primary_environment"] if matrix is not None else ""
    hashed_lock_text = _check_env_hashed_lock(
        "requirements.hashed.lock", pins, primary_env, matrix, hashes_data, hash_map
    )
check_web_lock()

if errors:
    for message in errors:
        print(f"ERROR: {message}", file=sys.stderr)
    print(f"dependency lock check failed ({len(errors)} error(s))", file=sys.stderr)
    raise SystemExit(1)
verify_env = os.environ.get("CHECK_DEPS_VERIFY_ENV", "").strip()
if verify_env and isinstance(platform_data, dict):
    env_entry = platform_data.get("environments", {}).get(verify_env)
    hashes_entry = (
        hashes_data.get("environments", {}).get(verify_env)
        if isinstance(hashes_data, dict)
        else None
    )
    if isinstance(env_entry, dict) and isinstance(hashes_entry, dict):
        env_coverage = hashes_entry.get("coverage", {})
        env_total = env_coverage.get("total_pins", len(env_entry.get("pins", pins)))
        print(
            f"verified environment: {verify_env}; python_version={env_entry.get('python_version')}; "
            f"platform={env_entry.get('platform')}; machine={env_entry.get('machine')}; "
            f"platform_tags={','.join(env_entry.get('platform_tags', []))}; "
            f"hashed_lock={env_entry.get('hashed_lock')}; "
            f"hashed_pins={env_coverage.get('hashed_pins')}/{env_total}"
        )
if os.environ.get("CHECK_DEPS_PRINT_MATRIX", "0") == "1" and matrix is not None:
    packages = platform_data.get("packages", {})
    pure_count = sum(
        1
        for entry in packages.values()
        if isinstance(entry, dict) and entry.get("pure_python") is True
    )
    print(
        "supported matrix: "
        f"primary_environment={matrix['primary_environment']}; "
        f"supported_environments={','.join(matrix['supported_environments'])}; "
        f"python_version={matrix['python_version']}; platform={matrix['platform']}; "
        f"machine={matrix['machine']}; requires_python={matrix['requires_python']}; "
        f"packages={len(packages)}; pure_python={pure_count}; "
        f"platform_specific={len(packages) - pure_count}"
    )
    if isinstance(platform_data, dict) and isinstance(platform_data.get("environments"), dict):
        for env_id in sorted(platform_data["environments"]):
            env_entry = platform_data["environments"][env_id]
            if not isinstance(env_entry, dict):
                continue
            coverage = env_entry.get("coverage", {})
            print(
                f"environment: {env_id}; python_version={env_entry.get('python_version')}; "
                f"platform={env_entry.get('platform')}; machine={env_entry.get('machine')}; "
                f"platform_tags={','.join(env_entry.get('platform_tags', []))}; "
                f"hashed_lock={env_entry.get('hashed_lock')}; "
                f"hashed_pins={coverage.get('wheel_pins')}/{coverage.get('total_pins')}; "
                f"pure_python={coverage.get('pure_python_pins')}; "
                f"platform_specific={coverage.get('platform_specific_pins')}"
            )
    if isinstance(platform_data, dict) and isinstance(platform_data.get("blocked_environments"), dict):
        for env_name in sorted(platform_data["blocked_environments"]):
            entry = platform_data["blocked_environments"][env_name]
            if isinstance(entry, dict):
                print(
                    f"blocked environment: {env_name}; platform={entry.get('platform')}; "
                    f"machine={entry.get('machine')}; blockers={','.join(entry.get('blockers', []))}; "
                    f"missing_conditional_pins={','.join(entry.get('missing_conditional_pins', []))}; "
                    f"reason={entry.get('reason')}"
                )
if os.environ.get("CHECK_DEPS_PRINT_HASHED", "0") == "1" and hashed_lock_text:
    print("--- requirements.hashed.lock ---")
    print(hashed_lock_text, end="")
print("dependency lock check passed (offline)")
PY
