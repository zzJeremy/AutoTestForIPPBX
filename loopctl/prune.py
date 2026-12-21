"""Loop 保留与回收（prune）：清理超期的 loop 会话、run 目录、dist 快照、被拒轮次。

默认只预览（dry-run）；加 `--apply` 才真正删除。默认保留策略（可用 `config.prune` 或 CLI 参数覆盖）：

- **loop 会话 / runs 目录**：LOOP 已 `closed` 且（在最近 `keep_runs=100` 个 run 之内，或创建未满 `keep_days=180` 天）
  → 保留；否则删除 run 目录，并调用 `opencode session delete <sessionID>` 删除该 run 的 opencode 会话。
- **state/dist-snapshots**：最近 `keep_snapshots=3` 份、被 `outbox/release.json` 或 `state/prev_release.json`
  引用的快照、或未满 `keep_days` 天 → 保留；其余清理。
- **rejected/rounds**：最近 `keep_runs=100` 个，或未满 `keep_days` 天 → 保留；其余清理并同步 `state.rejected_rounds`。
- **archive/rounds（已处理轮次）**不清理；**非 closed 的 LOOP**（`queued`/`reopened`/`in_progress`/
  `fixed_pending_retest`/`blocked`/`needs_human`）以及 state 里找不到对应 LOOP 的 run 永不清理。
- loop 之外的 opencode 会话（用户交互会话）不受影响。

run 的 opencode 会话 ID 从 `state.runs[<run>].session_id` 或 `runs/<run>/opencode.ndjson` 的 `sessionID` 提取；
清理前会先把提取到的 `session_id` 回填进 `state.runs`（即使 run 目录已删，之后仍能重试清理会话）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from loopctl.core import (
    CST,
    REPO_ROOT,
    append_history,
    home_paths,
    iso,
    now_cst,
    parse_iso,
    read_json,
    save_state,
)

DEFAULT_KEEP_RUNS = 100
DEFAULT_KEEP_DAYS = 180
DEFAULT_KEEP_SNAPSHOTS = 3

SESSION_ID_RE = re.compile(r'"sessionID"\s*:\s*"(ses_[A-Za-z0-9_-]+)"')
RUN_ID_STAMP_RE = re.compile(r"^run-\d+-(\d{14})$")
ROUND_ID_DATE_RE = re.compile(r"^L(\d{8})-")
PATH_ENV = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def extract_session_id(text: str) -> str:
    """从 opencode ndjson 文本提取第一个 sessionID（无则空串）。"""
    match = SESSION_ID_RE.search(text or "")
    return match.group(1) if match else ""


def run_session_id(home: Path, state: dict, run_id: str) -> str:
    """取 run 的 opencode 会话 ID：state 记录优先，其次 ndjson。"""
    rec = (state.get("runs") or {}).get(run_id) or {}
    sid = str(rec.get("session_id") or "")
    if sid:
        return sid
    path = home_paths(home)["runs"] / run_id / "opencode.ndjson"
    try:
        return extract_session_id(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def _run_started(run_id: str, rec: dict) -> datetime | None:
    raw = rec.get("started_at")
    if raw:
        try:
            return parse_iso(str(raw))
        except (TypeError, ValueError):
            pass
    match = RUN_ID_STAMP_RE.match(run_id)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(tzinfo=CST)
        except ValueError:
            return None
    return None


def _round_time(path: Path, name: str) -> datetime | None:
    match = ROUND_ID_DATE_RE.match(name)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y%m%d").replace(tzinfo=CST)
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, CST)
    except OSError:
        return None


def _snapshot_refs(home: Path) -> set[str]:
    refs: set[str] = set()
    for path in (home / "outbox" / "release.json", home / "state" / "prev_release.json"):
        doc = read_json(path, None)
        if not isinstance(doc, dict):
            continue
        snap = str(doc.get("prev_dist_snapshot") or "").strip()
        if snap:
            refs.add(Path(snap).name)
    return refs


def _resolve_limits(config: dict, keep_runs, keep_days, keep_snapshots) -> dict:
    prune_cfg = config.get("prune") if isinstance(config, dict) else None
    prune_cfg = prune_cfg if isinstance(prune_cfg, dict) else {}

    def pick(value, key: str, default: int, minimum: int = 1) -> int:
        raw = value if value is not None else prune_cfg.get(key, default)
        try:
            number = int(raw)
        except (TypeError, ValueError):
            number = default
        return max(minimum, number)

    return {
        "keep_runs": pick(keep_runs, "keep_runs", DEFAULT_KEEP_RUNS),
        "keep_days": pick(keep_days, "keep_days", DEFAULT_KEEP_DAYS),
        "keep_snapshots": pick(keep_snapshots, "keep_snapshots", DEFAULT_KEEP_SNAPSHOTS),
    }


def plan_prune(
    home: Path,
    state: dict,
    config: dict,
    *,
    now: datetime | None = None,
    keep_runs: int | None = None,
    keep_days: int | None = None,
    keep_snapshots: int | None = None,
) -> dict:
    """只读计算清理计划（不删除任何文件、不改 state）。"""
    now = now or now_cst()
    paths = home_paths(home)
    limits = _resolve_limits(config, keep_runs, keep_days, keep_snapshots)
    keep_n = limits["keep_runs"]
    days = limits["keep_days"]
    keep_snaps = limits["keep_snapshots"]

    issues = state.get("issues") or {}
    runs = state.get("runs") or {}
    if not isinstance(runs, dict):
        runs = {}

    dated: list[tuple[datetime, str]] = []
    for run_id, rec in runs.items():
        rec = rec if isinstance(rec, dict) else {}
        started = _run_started(run_id, rec)
        if started is not None:
            dated.append((started, run_id))
    dated.sort(key=lambda item: (item[0], item[1]), reverse=True)
    recent_ids = {run_id for _dt, run_id in dated[:keep_n]}

    run_candidates: list[dict] = []
    session_candidates: list[dict] = []
    session_kept = {"recent": 0, "within_days": 0, "not_closed": 0, "no_session": 0, "already_deleted": 0, "undated": 0}
    unmapped: list[str] = []
    backfill: dict[str, str] = {}

    for run_id, rec in runs.items():
        rec = rec if isinstance(rec, dict) else {}
        if not rec.get("session_id"):
            sid = run_session_id(home, state, run_id)
            if sid:
                backfill[run_id] = sid
        loop_id = str(rec.get("loop_id") or "")
        loop = issues.get(loop_id)
        if not isinstance(loop, dict) or loop.get("status") != "closed":
            session_kept["not_closed"] += 1
            continue
        started = _run_started(run_id, rec)
        if started is None:
            session_kept["undated"] += 1
            continue
        recent = run_id in recent_ids
        fresh = (now - started) < timedelta(days=days)
        run_dir = paths["runs"] / run_id
        if run_dir.is_dir() and not recent and not fresh:
            run_candidates.append({"run_id": run_id, "loop_id": loop_id, "started_at": iso(started)})
        sid = run_session_id(home, state, run_id)
        if not sid:
            session_kept["no_session"] += 1
            unmapped.append(run_id)
            continue
        if rec.get("session_deleted_at"):
            session_kept["already_deleted"] += 1
            continue
        if recent:
            session_kept["recent"] += 1
            continue
        if fresh:
            session_kept["within_days"] += 1
            continue
        session_candidates.append(
            {"session_id": sid, "run_id": run_id, "loop_id": loop_id, "started_at": iso(started)}
        )

    # dist 快照
    snaps_dir = paths["snapshots"]
    snaps = sorted(p for p in snaps_dir.iterdir() if p.is_dir()) if snaps_dir.is_dir() else []
    refs = _snapshot_refs(home)
    newest_snaps = {p.name for p in snaps[-keep_snaps:]} if keep_snaps > 0 else set()
    snap_candidates: list[str] = []
    snap_kept: list[str] = []
    for path in snaps:
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, CST)
        except OSError:
            snap_kept.append(path.name)
            continue
        fresh = (now - mtime) < timedelta(days=days)
        if path.name in newest_snaps or path.name in refs or fresh:
            snap_kept.append(path.name)
        else:
            snap_candidates.append(path.name)

    # 被拒轮次
    rej_dir = paths["rejected"]
    rej_names = sorted(p.name for p in rej_dir.iterdir() if p.is_dir()) if rej_dir.is_dir() else []
    recent_rej = set(rej_names[-keep_n:])
    rej_candidates: list[str] = []
    rej_kept: list[str] = []
    for name in rej_names:
        created = _round_time(rej_dir / name, name)
        fresh = created is not None and (now - created) < timedelta(days=days)
        if name in recent_rej or created is None or fresh:
            rej_kept.append(name)
        else:
            rej_candidates.append(name)

    # 与 state.rejected_rounds 对账：已清理或目录已不存在 的条目移除
    drop_entries: list[str] = []
    for entry in state.get("rejected_rounds") or []:
        if not isinstance(entry, dict):
            continue
        rid = str(entry.get("round_id") or "")
        raw_path = str(entry.get("path") or "")
        exists = Path(raw_path).exists() if raw_path else False
        if rid in rej_candidates or (raw_path and not exists):
            drop_entries.append(rid or raw_path)

    return {
        "generated_at": iso(now),
        "retention": {
            "keep_runs": keep_n,
            "keep_days": days,
            "keep_snapshots": keep_snaps,
        },
        "runs": {"candidates": run_candidates, "kept": len(runs) - len(run_candidates)},
        "sessions": {
            "candidates": session_candidates,
            "kept": session_kept,
            "unmapped": unmapped,
            "backfill": backfill,
        },
        "snapshots": {"candidates": snap_candidates, "kept": snap_kept, "referenced": sorted(refs)},
        "rejected": {"candidates": rej_candidates, "kept": rej_kept},
        "rejected_state": {"drop": drop_entries},
    }


def opencode_session_delete(session_id: str, timeout: int = 120) -> tuple[bool, str]:
    """调用 `opencode session delete <sessionID>`；返回 (ok, 输出尾)。"""
    env = os.environ.copy()
    env["PATH"] = PATH_ENV + (":" + env["PATH"] if env.get("PATH") else "")
    try:
        proc = subprocess.run(
            ["opencode", "session", "delete", session_id],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(REPO_ROOT),
            env=env,
        )
    except FileNotFoundError:
        return False, "opencode 不可执行"
    except subprocess.TimeoutExpired:
        return False, f"opencode session delete 超时（{timeout}s）"
    msg = (proc.stdout + proc.stderr).strip()[-300:]
    return proc.returncode == 0, msg


def _safe_rmtree(path: Path, base: Path) -> str | None:
    """只在 base 之下删除真实目录；拒绝越界与符号链接。返回错误文本或 None。"""
    if path.is_symlink():
        return f"拒绝删除符号链接：{path}"
    try:
        resolved = path.resolve()
        base_resolved = base.resolve()
    except OSError as exc:
        return f"无法解析路径 {path}：{exc}"
    if resolved == base_resolved or base_resolved not in resolved.parents:
        return f"拒绝删除越界路径：{path}"
    if not path.exists():
        return None
    try:
        shutil.rmtree(path)
    except OSError as exc:
        return f"删除失败 {path.name}：{exc}"
    return None


def apply_prune(
    home: Path,
    state: dict,
    config: dict,
    plan: dict,
    *,
    now: datetime | None = None,
    session_delete_fn=None,
) -> dict:
    """按 plan 删除文件/会话/快照并更新 state。返回 {ok, errors, deleted, ...}。"""
    now = now or now_cst()
    paths = home_paths(home)
    delete_session = session_delete_fn or opencode_session_delete
    errors: list[str] = []

    runs = state.setdefault("runs", {})

    # 1) 回填 session_id（先于删除 run 目录）
    for run_id, sid in (plan["sessions"].get("backfill") or {}).items():
        rec = runs.setdefault(run_id, {})
        if isinstance(rec, dict) and not rec.get("session_id"):
            rec["session_id"] = sid

    # 2) 删除 loop 会话
    deleted_sessions: list[str] = []
    for item in plan["sessions"].get("candidates") or []:
        ok, msg = delete_session(item["session_id"])
        if ok:
            deleted_sessions.append(item["session_id"])
            rec = runs.setdefault(item["run_id"], {})
            if isinstance(rec, dict):
                rec["session_deleted_at"] = iso(now)
        else:
            errors.append(f"会话 {item['session_id']}（{item['loop_id']}）删除失败：{msg or 'opencode 返回非 0'}")

    # 3) 删除超期 run 目录
    deleted_runs: list[str] = []
    for item in plan["runs"].get("candidates") or []:
        err = _safe_rmtree(paths["runs"] / item["run_id"], paths["runs"])
        if err:
            errors.append(err)
            continue
        deleted_runs.append(item["run_id"])
        rec = runs.setdefault(item["run_id"], {})
        if isinstance(rec, dict):
            rec["pruned_at"] = iso(now)

    # 4) 删除超期 dist 快照
    deleted_snaps: list[str] = []
    for name in plan["snapshots"].get("candidates") or []:
        err = _safe_rmtree(paths["snapshots"] / name, paths["snapshots"])
        if err:
            errors.append(err)
            continue
        deleted_snaps.append(name)

    # 5) 删除超期被拒轮次
    deleted_rej: list[str] = []
    for name in plan["rejected"].get("candidates") or []:
        err = _safe_rmtree(paths["rejected"] / name, paths["rejected"])
        if err:
            errors.append(err)
            continue
        deleted_rej.append(name)

    # 6) 清理 state.rejected_rounds 中的失效/已删条目
    drop = set(plan["rejected_state"].get("drop") or [])
    if drop and isinstance(state.get("rejected_rounds"), list):
        state["rejected_rounds"] = [
            entry
            for entry in state["rejected_rounds"]
            if not (
                isinstance(entry, dict)
                and (
                    str(entry.get("round_id") or "") in drop
                    or str(entry.get("path") or "") in drop
                )
            )
        ]

    save_state(home, state)
    append_history(
        home,
        {
            "event": "prune",
            "applied": True,
            "keep_runs": plan["retention"]["keep_runs"],
            "keep_days": plan["retention"]["keep_days"],
            "keep_snapshots": plan["retention"]["keep_snapshots"],
            "sessions": len(deleted_sessions),
            "runs": len(deleted_runs),
            "snapshots": len(deleted_snaps),
            "rejected": len(deleted_rej),
            "errors": len(errors),
        },
    )
    return {
        "ok": not errors,
        "applied": True,
        "now": iso(now),
        "errors": errors,
        "deleted": {
            "sessions": deleted_sessions,
            "runs": deleted_runs,
            "snapshots": deleted_snaps,
            "rejected": deleted_rej,
            "rejected_state_entries": sorted(drop),
        },
    }


def run_prune(
    home: Path,
    state: dict,
    config: dict,
    *,
    apply: bool = False,
    keep_runs: int | None = None,
    keep_days: int | None = None,
    keep_snapshots: int | None = None,
    now: datetime | None = None,
    session_delete_fn=None,
) -> dict:
    """计算并（apply=True 时）执行清理。dry-run 不改 state、不删除。"""
    now = now or now_cst()
    plan = plan_prune(
        home,
        state,
        config,
        now=now,
        keep_runs=keep_runs,
        keep_days=keep_days,
        keep_snapshots=keep_snapshots,
    )
    if not apply:
        return {
            "ok": True,
            "applied": False,
            "plan": plan,
            "errors": [],
            "deleted": {
                "sessions": [],
                "runs": [],
                "snapshots": [],
                "rejected": [],
                "rejected_state_entries": [],
            },
            "saved": False,
        }
    result = apply_prune(home, state, config, plan, now=now, session_delete_fn=session_delete_fn)
    result["plan"] = plan
    result["saved"] = True
    return result
