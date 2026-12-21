"""atip/audit.py — 依赖与密钥门禁（B16/B17）。

- pip-audit：审计当前 venv 已安装包，输出去重漏洞列表（不含凭据）。
- secret scan：密钥文件中的密钥类变量值精确匹配 tracked files + 通用私钥/令牌 regex；
  只报告变量名/文件位置，绝不回显明文。
- npm audit（--web 可选）：镜像未实现端点或网络不可达时如实 blocked，不伪造 pass。

规格：docs/design/workbench-design-autotest-for-ippbx.md §4.1 / §4.10。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRET_FILE = Path(os.environ.get("IPPBX_SECRET_FILE", "/etc/sysconfig/ippbx-test"))
SECRET_KEY_RE = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE|CREDENTIAL|AUTH)", re.I)
SKIP_VALUES = {"", "true", "false", "none", "null", "changeme", "change_me", "localhost", "127.0.0.1"}
GENERIC_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)
SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp4",
    ".wav",
    ".so",
}
MAX_SCAN_BYTES = 2_000_000


def parse_secret_values(text: str) -> dict[str, str]:
    """只提取密钥类变量（名字命中 SECRET_KEY_RE 且值足够长）。"""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if SECRET_KEY_RE.search(key) and len(value) >= 6 and value.lower() not in SKIP_VALUES:
            values[key] = value
    return values


def _tracked_files(root: Path = ROOT) -> list[str]:
    proc = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files 失败：{(proc.stderr or proc.stdout).strip()[:200]}")
    return proc.stdout.splitlines()


def scan_known_values(values: dict[str, str], root: Path = ROOT) -> list[dict]:
    """已知密钥值精确匹配 tracked files（只报变量名与文件）。"""
    hits: list[dict] = []
    for key, value in values.items():
        proc = subprocess.run(["git", "grep", "-l", "-F", "--", value], cwd=root, capture_output=True, text=True)
        if proc.returncode not in (0, 1):
            raise RuntimeError(f"git grep 失败：{(proc.stderr or proc.stdout).strip()[:200]}")
        for rel in proc.stdout.splitlines():
            hits.append({"kind": "known-value", "key": key, "file": rel})
    return hits


def scan_generic(root: Path = ROOT, files: list[str] | None = None) -> list[dict]:
    """通用私钥/令牌模式兜底；跳过二进制与超大文件。"""
    hits: list[dict] = []
    for rel in files if files is not None else _tracked_files(root):
        path = root / rel
        if not path.is_file() or path.suffix.lower() in SKIP_SUFFIXES:
            continue
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern in GENERIC_PATTERNS:
            if pattern.search(text):
                hits.append({"kind": "generic", "pattern": pattern.pattern, "file": rel})
    return hits


def secret_scan(secret_file: Path = SECRET_FILE, root: Path = ROOT) -> dict:
    """密钥扫描结果对象（design §4.2）：clean | hits + method/计数/命中位置。"""
    note = None
    values: dict[str, str] = {}
    hits: list[dict] = []
    if secret_file.exists():
        values = parse_secret_values(secret_file.read_text(encoding="utf-8", errors="replace"))
        hits.extend(scan_known_values(values, root))
    else:
        note = "密钥文件不存在：已知值阶段跳过，通用 regex 仍执行（CI/非 181 预期）"
    hits.extend(scan_generic(root))
    deduped = {(h["kind"], h.get("key"), h.get("file")): h for h in hits}
    ordered = list(deduped.values())
    return {
        "status": "clean" if not ordered else "hits",
        "method": "known-value+regex",
        "vars_checked": len(values),
        "hits": ordered,
        "note": note,
    }


def pip_audit(root: Path = ROOT) -> dict:
    """审计当前 venv（--local），返回去重漏洞列表。工具缺失/网络失败→blocked。"""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip_audit", "--local", "--format", "json"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except FileNotFoundError:
        return {"status": "blocked", "reason": "python 解释器不可用"}
    except subprocess.TimeoutExpired:
        return {"status": "blocked", "reason": "pip-audit 超时（依赖库/网络不可达）"}
    err = (proc.stderr or proc.stdout).strip()
    if "No module named" in err:
        return {"status": "blocked", "reason": "pip-audit 未安装（pip install pip-audit）"}
    if proc.returncode not in (0, 1):
        return {"status": "blocked", "reason": err[:300]}
    if proc.returncode == 1 and not proc.stdout.strip():
        return {"status": "blocked", "reason": err[:300] or "pip-audit 无输出（工具/网络层）"}
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"status": "blocked", "reason": f"pip-audit JSON 解析失败：{exc}"}

    seen: set[tuple[str, str, str]] = set()
    vulns: list[dict] = []
    dependencies = data.get("dependencies", [])
    for dep in dependencies:
        for vuln in dep.get("vulns", []):
            key = (dep.get("name", "?"), dep.get("version", "?"), vuln.get("id", "?"))
            if key in seen:
                continue
            seen.add(key)
            vulns.append(
                {
                    "name": key[0],
                    "version": key[1],
                    "id": key[2],
                    "fix_versions": vuln.get("fix_versions", []),
                }
            )
    return {
        "status": "clean" if not vulns else "vulns",
        "packages": len(dependencies),
        "vulns": vulns,
    }


def npm_audit(root: Path = ROOT) -> dict:
    """前端依赖审计；镜像未实现 audit 端点或网络不可达→blocked。"""
    web = root / "web"
    if not (web / "package.json").exists():
        return {"status": "skipped", "reason": "web/package.json 不存在"}
    try:
        proc = subprocess.run(
            ["npm", "audit", "--omit=dev", "--json"],
            cwd=web,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except FileNotFoundError:
        return {"status": "blocked", "reason": "npm 未安装"}
    except subprocess.TimeoutExpired:
        return {"status": "blocked", "reason": "npm audit 超时（registry 不可达）"}

    blob = (proc.stdout or "") + (proc.stderr or "")
    if "NOT_IMPLEMENTED" in blob or "audit endpoint returned an error" in blob:
        return {"status": "blocked", "reason": "当前 registry 未实现 npm audit 端点（npmmirror）"}
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {"status": "blocked", "reason": f"npm audit 无 JSON 输出：{blob.strip()[:200]}"}
    counts = data.get("metadata", {}).get("vulnerabilities", {})
    total = sum(v for v in counts.values() if isinstance(v, int)) if isinstance(counts, dict) else 0
    if total:
        return {"status": "vulns", "counts": counts}
    return {"status": "clean", "counts": counts}
