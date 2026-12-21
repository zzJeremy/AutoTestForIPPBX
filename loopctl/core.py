"""Loop v1 核心工具：路径、配置、状态、锁、写窗口、lease/r01 守卫、git 与密钥扫描。"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOME = Path(os.environ.get("ATIP_LOOP_DIR", "/opt/loop"))
SCHEMA_DIR = REPO_ROOT / "docs" / "loop" / "schemas"
CST = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc
AGENT = os.environ.get("LOOP_AGENT", "loop-opencode")
LEASE_LOCK_DIR = Path(os.environ.get("ATIP_LOCK_DIR", "/var/lock"))

DEFAULT_SAFE_SPECS = [
    "tests/simple-test.spec.ts",
    "tests/signaling-trace.spec.ts",
    "tests/system-logs.spec.ts",
    "tests/system-settings.spec.ts",
    "tests/report-center.spec.ts",
    "tests/flow-slot-insertion.spec.ts",
]

ALLOWED_EVIDENCE_EXT = {"png", "jpg", "jpeg", "webp", "txt", "json", "log"}
MAX_EVIDENCE_FILE_BYTES = 10 * 1024 * 1024
MAX_EVIDENCE_FILES = 20
MAX_EVIDENCE_TOTAL_BYTES = 50 * 1024 * 1024


class LoopError(Exception):
    """统一错误基类；exit_code 沿用 atip 语义（0/1/2/3/4）。"""

    exit_code = 4

    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if exit_code is not None:
            self.exit_code = exit_code


class LoopBusy(LoopError):
    exit_code = 2


class LoopBlocked(LoopError):
    exit_code = 2


class LoopInputError(LoopError):
    exit_code = 3


# 模型路由（2026-12-17）：代码修改/迭代（fixer）走 Go 套餐 DeepSeek 4.1 Flash；
# 非代码杂活（chore，如分诊说明/摘要）走 OpenRouter 免费模型。部署/门禁/e2e/证据/回执
# 全部是确定性脚本，不经过任何 LLM。
DEFAULT_FIX_MODEL = "opencode-go/deepseek-v4.1-flash"
DEFAULT_CHORE_MODEL = "omniroute/stealth/openrouter/free"


def opencode_model(config: dict, role: str = "fix") -> str:
    """按角色解析 opencode 模型：fix=代码修复（Go 套餐），chore=杂活（OpenRouter 免费）。"""
    if role == "chore":
        return str(config.get("chore", {}).get("model") or DEFAULT_CHORE_MODEL)
    return str(config.get("fix", {}).get("opencode", {}).get("model") or DEFAULT_FIX_MODEL)


def default_config() -> dict:
    return {
        "schema_version": "1.0",
        "agent": "loop-opencode",
        "tester_allowed": ["dsh-win", "trae-cn", "human"],
        "write_windows": [
            {"days": [0, 1, 2, 3, 4, 5, 6], "start": "22:00", "end": "06:00", "label": "每晚写窗口（Asia/Shanghai）"},
        ],
        "lease_guard": "live",
        "r01_guard_until": "2026-12-17T10:50:00+08:00",
        "max_issues_per_tick": 2,
        "max_attempts": 2,
        "fix": {
            "timeout_s": 1800,
            "allow_dirs": ["web/", "app/", "tests/"],
            "r01_allow_dirs": ["web/"],
            "forbidden_dirs": ["docs/", "scripts/", "alembic/", ".github/", ".opencode/"],
            "opencode": {
                "command": ["opencode", "run", "--auto", "--format", "json", "--archived"],
                "model": DEFAULT_FIX_MODEL,
            },
        },
        "chore": {
            "model": DEFAULT_CHORE_MODEL,
        },
        "e2e": {
            "base_url": "http://localhost:8888",
            "api_url": "http://127.0.0.1:8003",
            "safe_specs": list(DEFAULT_SAFE_SPECS),
        },
        "deploy": {"components": ["web"]},
        "prune": {
            "keep_runs": 100,
            "keep_days": 180,
            "keep_snapshots": 3,
        },
        "env_file": "/etc/sysconfig/ippbx-test",
        "qa_token_ttl_minutes": 30,
    }


# ---------------------------------------------------------------- 时间

def now_cst() -> datetime:
    return datetime.now(CST)


def fmt_cst(dt: datetime | None = None) -> str:
    dt = dt or now_cst()
    return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M CST")


def iso(dt: datetime | None = None) -> str:
    return (dt or now_cst()).astimezone(CST).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime:
    """解析 ISO 时间；无时区按 UTC（atip lease 的 expires_iso 为 UTC）。"""
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


# ---------------------------------------------------------------- 文件 / 状态

def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    if mode is not None:
        tmp.chmod(mode)
    os.replace(tmp, path)


def atomic_write_json(path: Path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        raise LoopError(f"JSON 解析失败：{path}（{exc}）") from exc


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_tree(root: Path, exclude: set[str] | None = None) -> str:
    """对目录内所有常规文件（按相对路径排序）计算组合 sha256。"""
    exclude = exclude or set()
    h = hashlib.sha256()
    if not root.is_dir():
        return h.hexdigest()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if rel in exclude:
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def home_paths(home: Path) -> dict[str, Path]:
    return {
        "inbox": home / "inbox",
        "outbox_receipts": home / "outbox" / "receipts",
        "outbox_rounds": home / "outbox" / "rounds",
        "outbox": home / "outbox",
        "state": home / "state",
        "runs": home / "runs",
        "worktrees": home / "worktrees",
        "rejected": home / "rejected" / "rounds",
        "archive": home / "archive" / "rounds",
        "evidence": home / "evidence",
        "snapshots": home / "state" / "dist-snapshots",
        "release": home / "outbox" / "release.json",
        "pending": home / "outbox" / "pending.md",
        "config": home / "state" / "config.json",
        "state_file": home / "state" / "state.json",
        "history": home / "state" / "history.jsonl",
        "window": home / "state" / "window.json",
        "paused": home / "state" / "paused.json",
        "qa_token": home / "state" / "qa_token",
        "qa_meta": home / "state" / "qa_token.meta.json",
        "lock": home / "state" / "loop.lock",
        "systemd": home / "systemd",
    }


def ensure_home(home: Path) -> None:
    paths = home_paths(home)
    for key in (
        "inbox", "outbox_receipts", "outbox_rounds", "state", "runs", "worktrees",
        "rejected", "archive", "evidence", "snapshots", "systemd",
    ):
        paths[key].mkdir(parents=True, exist_ok=True)


def load_config(home: Path) -> dict:
    cfg = default_config()
    stored = read_json(home_paths(home)["config"], None)
    if isinstance(stored, dict):
        _deep_merge(cfg, stored)
    return cfg


def save_config(home: Path, cfg: dict) -> None:
    atomic_write_json(home_paths(home)["config"], cfg)


def _deep_merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def default_state() -> dict:
    return {
        "schema_version": "1.0",
        "next_loop_seq": 1,
        "next_run_seq": 1,
        "rounds": {},
        "issues": {},
        "runs": {},
        "rejected_rounds": [],
        "last_tick": None,
    }


def load_state(home: Path) -> dict:
    state = read_json(home_paths(home)["state_file"], None)
    if not isinstance(state, dict):
        return default_state()
    for key, value in default_state().items():
        state.setdefault(key, value)
    return state


def save_state(home: Path, state: dict) -> None:
    atomic_write_json(home_paths(home)["state_file"], state)


def append_history(home: Path, entry: dict) -> None:
    path = home_paths(home)["history"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": iso(), **entry}, ensure_ascii=False) + "\n")


@contextlib.contextmanager
def file_lock(path: Path):
    """非阻塞排他文件锁；拿不到抛 LoopBusy。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LoopBusy(f"锁被占用：{path}（另一个 tick 正在运行）") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ---------------------------------------------------------------- 环境文件 / git

def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[key.strip()] = val
    return values


def git(root: Path, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def git_head(root: Path) -> str:
    r = git(root, "rev-parse", "HEAD", timeout=30)
    if r.returncode != 0:
        raise LoopError(f"git rev-parse HEAD 失败：{r.stderr.strip()[:300]}")
    return r.stdout.strip()


def git_is_clean(root: Path) -> bool:
    r = git(root, "status", "--porcelain", timeout=60)
    return r.returncode == 0 and not r.stdout.strip()


def git_dirty_summary(root: Path) -> str:
    r = git(root, "status", "--porcelain", timeout=60)
    return ", ".join(line.strip() for line in r.stdout.splitlines()[:8])


def git_commit_paths(root: Path, message: str, paths: list[str], timeout: int = 300) -> tuple[bool, str]:
    """add + commit 给定路径；pre-commit 会跑 atip check。返回 (ok, 输出尾部)。"""
    for path in paths:
        r = git(root, "add", "--", path, timeout=60)
        if r.returncode != 0:
            return False, f"git add {path} 失败：{r.stderr.strip()[:300]}"
    status = git(root, "diff", "--cached", "--name-only", timeout=60)
    if not status.stdout.strip():
        return True, "nothing to commit"
    r = git(root, "commit", "-m", message, timeout=timeout)
    out = (r.stdout or "") + (r.stderr or "")
    return r.returncode == 0, out.strip()[-1500:]


# ---------------------------------------------------------------- 密钥扫描

SECRET_PATTERNS = [
    ("credential-assign", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|authorization)\b"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9_./+=-]{6,}")),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("cloud-key", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b")),
]


def scan_text_secrets(text: str) -> list[str]:
    """返回命中种类列表（不返回命中的明文，避免二次泄露）。"""
    hits: list[str] = []
    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(kind)
    return hits


# ---------------------------------------------------------------- 写窗口 / lease / r01

def _hhmm(value: str) -> tuple[int, int]:
    hour, _, minute = str(value).partition(":")
    return int(hour), int(minute or 0)


def in_write_window(cfg: dict, moment: datetime | None = None) -> bool:
    moment = (moment or now_cst()).astimezone(CST)
    for window in cfg.get("write_windows", []):
        days = set(window.get("days", list(range(7))))
        start = _hhmm(window.get("start", "22:00"))
        end = _hhmm(window.get("end", "06:00"))
        cur = (moment.hour, moment.minute)
        if start <= end:
            if moment.weekday() in days and start <= cur <= end:
                return True
        else:
            if moment.weekday() in days and cur >= start:
                return True
            if ((moment.weekday() - 1) % 7) in days and cur <= end:
                return True
    return False


def write_window_status(home: Path, cfg: dict, moment: datetime | None = None) -> tuple[bool, str]:
    moment = moment or now_cst()
    paths = home_paths(home)
    manual = read_json(paths["window"], None)
    if isinstance(manual, dict) and manual.get("expires_at"):
        try:
            if moment < parse_iso(manual["expires_at"]):
                return True, f"manual（{manual.get('reason', '')[:80]}，至 {manual['expires_at']}）"
        except ValueError:
            pass
    if in_write_window(cfg, moment):
        return True, "auto（写窗口）"
    return False, "不在写窗口（自动写窗口 22:00–06:00 CST，或人工 window open）"


def active_leases(lock_dir: Path = LEASE_LOCK_DIR) -> list[dict]:
    now = now_cst()
    leases: list[dict] = []
    for lock in sorted(lock_dir.glob("atip-*.lock")):
        info = read_json(lock / "info.json", None)
        if not isinstance(info, dict):
            continue
        device = str(info.get("device") or lock.name[len("atip-"):-len(".lock")])
        expires_raw = info.get("expires_iso") or info.get("expires_at") or ""
        try:
            expires = parse_iso(expires_raw)
        except ValueError:
            continue
        if expires > now:
            leases.append({
                "device": device,
                "agent": info.get("agent", ""),
                "expires_at": expires.isoformat(timespec="seconds"),
                "restore_plan": str(info.get("restore_plan", ""))[:120],
            })
    return leases


def lease_conflict(cfg: dict, live_devices: list[str], lock_dir: Path = LEASE_LOCK_DIR) -> str | None:
    leases = active_leases(lock_dir)
    if not leases:
        return None
    if cfg.get("lease_guard", "live") == "any":
        return "存在活跃 lease：" + ", ".join(f"{le['device']}({le['agent']})" for le in leases)
    wanted = {str(dev).split(":")[0] for dev in live_devices if str(dev).strip()}
    for lease in leases:
        if lease["device"].split(":")[0] in wanted:
            return f"live_devices 与活跃 lease 冲突：{lease['device']}({lease['agent']})"
    return None


def r01_guard_active(cfg: dict, moment: datetime | None = None, lock_dir: Path = LEASE_LOCK_DIR) -> bool:
    moment = moment or now_cst()
    until = cfg.get("r01_guard_until")
    if until:
        try:
            if moment < parse_iso(until):
                return True
        except ValueError:
            pass
    try:
        probe = subprocess.run(["pgrep", "-f", "r01_soak_window.py"], capture_output=True, timeout=10)
        if probe.returncode == 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    for lease in active_leases(lock_dir):
        if lease["device"].split(":")[0] == "198.51.100.6":
            return True
    return False


def current_occupy_conflict(root: Path = REPO_ROOT) -> str | None:
    """CURRENT.md 顶部若声明其他 agent 占用且未释放，则阻止进入修复。"""
    path = root / "docs" / "handoff" / "CURRENT.md"
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:40]
    for line in lines:
        if "占用" not in line:
            continue
        if any(word in line for word in ("已释放", "释放完成", "释放完毕", "无占用", "未占用", "已完成", "已结束", "占用解除", "已解除")):
            continue
        m = re.search(r"(opencode|loop|assistant|dsh|trae|workbench)", line, re.IGNORECASE)
        if m:
            return f"CURRENT.md 顶部声明 {m.group(1)} 占用：{line.strip()[:120]}"
    return None


# ---------------------------------------------------------------- YAML / 杂项

def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def dump_yaml(obj) -> str:
    return yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)


def tail(text: str, limit: int = 1500) -> str:
    text = (text or "").strip()
    return text[-limit:]


def parse_json_stdout(stdout: str) -> dict | None:
    """从 atip --json 的 stdout 中提取 JSON 对象。"""
    if not stdout:
        return None
    start = stdout.find("{")
    end = stdout.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(stdout[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def normalize_title(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text)).lower()
