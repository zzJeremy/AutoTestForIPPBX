"""Loop v1 选择性部署：仅 web 组件（web/dist 构建 + 快照 + 健康检查 + 回滚）。

不重启任何服务、不调用 scripts/deploy.sh、不触碰真机/lease/migration。
部署版本写入 outbox/release.json 与 web/dist/loop-release.json。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from loopctl import schema as schema_mod
from loopctl.core import (
    SCHEMA_DIR,
    LoopError,
    atomic_write_json,
    git,
    git_head,
    home_paths,
    iso,
    now_cst,
    read_json,
    sha256_tree,
)

SUPPORTED_COMPONENTS = {"web"}
_UNSET = object()


def _env() -> dict:
    env = os.environ.copy()
    path = env.get("PATH", "")
    for extra in ("/usr/local/bin", "/usr/bin", "/bin"):
        if extra not in path.split(":"):
            path = f"{path}:{extra}" if path else extra
    env["PATH"] = path
    env.setdefault("HOME", "/root")
    return env


def _run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, env=_env())


def build_web(repo_root: Path, timeout: int = 600) -> tuple[bool, str]:
    """在 repo_root/web 执行 npm run build；返回 (ok, 输出尾部)。"""
    web = repo_root / "web"
    if not (web / "package.json").is_file():
        return False, f"缺 web/package.json：{web}"
    try:
        proc = _run(["npm", "run", "build"], web, timeout=timeout)
    except FileNotFoundError:
        return False, "未找到 npm（需要 node/npm 在 PATH）"
    except subprocess.TimeoutExpired:
        return False, f"npm run build 超时（{timeout}s）"
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, out[-1500:]


def _snapshot_dist(repo_root: Path, home: Path, label: str) -> str:
    dist = repo_root / "web" / "dist"
    if not dist.is_dir():
        return ""
    snap = home_paths(home)["snapshots"] / label
    if snap.exists():
        snap = snap.with_name(f"{snap.name}-{now_cst().strftime('%H%M%S')}")
    snap.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(dist, snap, symlinks=True)
    return str(snap)


def _restore_dist(repo_root: Path, snapshot: str | Path | None) -> bool:
    if not snapshot:
        return False
    snap = Path(snapshot)
    if not snap.is_dir():
        return False
    dist = repo_root / "web" / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    shutil.copytree(snap, dist, symlinks=True)
    return True


def dist_sha(repo_root: Path) -> str:
    return sha256_tree(repo_root / "web" / "dist", exclude={"loop-release.json"})


def health_ok(base_url: str = "http://127.0.0.1:8888", api_url: str = "http://127.0.0.1:8003", timeout: int = 5) -> tuple[bool, str]:
    """GET base_url/ 与 api_url/health，均 200 视为健康。"""
    targets = [(base_url.rstrip("/") + "/", "front"), (api_url.rstrip("/") + "/health", "api-health")]
    for url, name in targets:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                code = getattr(resp, "status", 200)
            if code != 200:
                return False, f"{name} {url} → HTTP {code}"
        except urllib.error.HTTPError as exc:
            return False, f"{name} {url} → HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001 - 部署健康检查需要覆盖所有网络异常
            return False, f"{name} {url} 不可达：{exc}"
    return True, "ok"


def _write_release(home: Path, release: dict) -> None:
    errors = schema_mod.validate_named(release, SCHEMA_DIR, "release")
    if errors:
        raise LoopError(f"release.json 不符合 schema：{errors}")
    import json

    from loopctl.core import atomic_write_text

    paths = home_paths(home)
    paths["outbox"].mkdir(parents=True, exist_ok=True)
    atomic_write_text(paths["release"], json.dumps(release, ensure_ascii=False, indent=2) + "\n")


def init_release(
    home: Path,
    repo_root: Path,
    *,
    base_url: str = "http://127.0.0.1:8888",
    api_url: str = "http://127.0.0.1:8003",
    now: datetime | None = None,
) -> dict:
    """初始化 release.json（幂等：已存在则原样返回）。不构建、不写 dist。"""
    paths = home_paths(home)
    existing = read_json(paths["release"], None)
    if isinstance(existing, dict):
        return existing
    dist = repo_root / "web" / "dist"
    ok, _detail = health_ok(base_url, api_url)
    release = {
        "schema_version": "1.0",
        "release_git": git_head(repo_root),
        "built_at": iso(now),
        "dist_sha256": sha256_tree(dist, exclude={"loop-release.json"}) if dist.is_dir() else sha256_tree(Path("/nonexistent")),
        "deployed_components": ["web"],
        "services_restarted": [],
        "health": "ok" if ok else "failed",
        "baseline": True,
        "loop_run": "",
    }
    _write_release(home, release)
    return release


def deploy_web(
    home: Path,
    repo_root: Path,
    *,
    git_sha: str = "",
    prev_sha: str = "",
    components: list[str] | tuple[str, ...] = ("web",),
    run_id: str = "",
    baseline: bool = False,
    base_url: str = "http://127.0.0.1:8888",
    api_url: str = "http://127.0.0.1:8003",
    timeout: int = 900,
    now: datetime | None = None,
    build_fn=None,
    health_fn=None,
) -> dict:
    """部署 web 组件：快照旧 dist → npm build → 校验 dist sha → 写 marker → 健康检查 → 写 release。

    失败时恢复 dist 快照与 old release（不自行 git reset；由调用方按需 reset 主树）。
    返回 {"ok", "rolled_back", "release", "snapshot", "message", "errors"}。
    """
    now = now or now_cst()
    paths = home_paths(home)
    components = list(components or [])
    errors: list[str] = []
    result = {"ok": False, "rolled_back": False, "release": None, "snapshot": "", "message": "", "errors": errors}
    if not components:
        errors.append("components 不能为空（仅支持 web）")
        result["message"] = "无效组件"
        return result
    unsupported = [c for c in components if c not in SUPPORTED_COMPONENTS]
    if unsupported:
        errors.append(f"不支持的组件 {unsupported}：loop v1 仅支持 web（app/后端需人工 I3，禁止自动重启服务）")
        result["message"] = "组件不受支持"
        return result
    head = git_head(repo_root)
    if git_sha and not (head.startswith(git_sha) or git_sha.startswith(head)):
        errors.append(f"主树 HEAD={head[:12]} 与 --git {git_sha[:12]} 不一致")
        result["message"] = "HEAD 不一致"
        return result
    release_git = head
    old_release = read_json(paths["release"], None)
    old_release_path = paths["state"] / "prev_release.json"
    if isinstance(old_release, dict):
        atomic_write_json(old_release_path, old_release)
    prev_label = (prev_sha or "none")[:7]
    snap = _snapshot_dist(repo_root, home, f"{now.strftime('%Y%m%d%H%M%S')}-{prev_label}")
    result["snapshot"] = snap

    builder = build_fn or build_web
    ok, build_out = builder(repo_root, timeout)
    (paths["state"] / "last_build.log").write_text(build_out or "", encoding="utf-8")
    if not ok:
        errors.append("web 构建失败（npm run build）")
        result["message"] = "构建失败：" + (build_out or "")[-500:]
        if snap:
            result["rolled_back"] = _restore_dist(repo_root, snap)
        if isinstance(old_release, dict):
            _write_release(home, old_release)
        return result

    dsha = dist_sha(repo_root)
    release = {
        "schema_version": "1.0",
        "release_git": release_git,
        "built_at": iso(now),
        "dist_sha256": dsha,
        "deployed_components": ["web"],
        "services_restarted": [],
        "health": "ok",
        "loop_run": run_id,
        "baseline": baseline,
        "prev_dist_snapshot": snap,
    }
    marker = {
        "schema_version": "1.0",
        "release_git": release_git,
        "built_at": release["built_at"],
        "dist_sha256": dsha,
        "loop_run": run_id,
    }
    import json

    from loopctl.core import atomic_write_text

    atomic_write_text(repo_root / "web" / "dist" / "loop-release.json", json.dumps(marker, ensure_ascii=False, indent=2) + "\n")

    checker = health_fn or health_ok
    hok, hdetail = checker(base_url, api_url)
    if not hok:
        errors.append(f"健康检查失败：{hdetail}")
        result["message"] = f"健康检查失败：{hdetail}"
        if snap:
            result["rolled_back"] = _restore_dist(repo_root, snap)
        if isinstance(old_release, dict):
            _write_release(home, old_release)
        return result

    _write_release(home, release)
    result["ok"] = True
    result["release"] = release
    result["message"] = f"web 已部署 {release_git[:12]}（dist {dsha[:12]}）"
    return result


def rollback_web(
    home: Path,
    repo_root: Path,
    *,
    snapshot: str | Path | None = None,
    prev_sha: str = "",
    prev_release=_UNSET,
    reset_git: bool = False,
    now: datetime | None = None,
) -> dict:
    """回滚 dist 与 release（可选 git reset --hard prev_sha）。"""
    now = now or now_cst()
    paths = home_paths(home)
    errors: list[str] = []
    restored_dist = _restore_dist(repo_root, snapshot) if snapshot else False
    if prev_release is _UNSET:
        prev_release = read_json(paths["state"] / "prev_release.json", None)
    if isinstance(prev_release, dict):
        _write_release(home, prev_release)
    else:
        try:
            paths["release"].unlink()
        except FileNotFoundError:
            pass
    git_reset = False
    if reset_git and prev_sha:
        proc = git(repo_root, "reset", "--hard", prev_sha)
        git_reset = proc.returncode == 0
        if not git_reset:
            errors.append(f"git reset --hard {prev_sha[:12]} 失败：{proc.stderr.strip()[:300]}")
    ok = (restored_dist or not snapshot) and not errors
    return {
        "ok": ok,
        "restored_dist": restored_dist,
        "git_reset": git_reset,
        "errors": errors,
        "message": f"回滚完成（dist={restored_dist}, git_reset={git_reset}）" if ok else "回滚不完整：" + "；".join(errors),
        "at": iso(now),
    }
