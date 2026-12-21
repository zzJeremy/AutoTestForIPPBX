"""轮次校验、入库（issue/retest → 收据/状态）与归档。

契约见 docs/loop/README.md 与 docs/loop/schemas/。DSH 一律写 inbox；
loopctl 只在这里把 inbox 变成 state，并把已处理轮次移入 archive/rejected。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from loopctl import docs as docs_mod
from loopctl import schema as schema_mod
from loopctl.core import (
    ALLOWED_EVIDENCE_EXT,
    MAX_EVIDENCE_FILE_BYTES,
    MAX_EVIDENCE_FILES,
    MAX_EVIDENCE_TOTAL_BYTES,
    SCHEMA_DIR,
    append_history,
    fmt_cst,
    home_paths,
    iso,
    normalize_title,
    now_cst,
    read_json,
    scan_text_secrets,
    tail,
)

ROUND_RE = re.compile(r"^L\d{8}-\d{2}$")
LOCAL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,31}$")
LOOP_ID_RE = re.compile(r"^LOOP-\d{3,}$")
TEXT_EVIDENCE_EXT = {"txt", "log", "json"}


# ---------------------------------------------------------------- 校验

def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from _iter_strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_strings(value)


def _scan_json_secrets(obj, label: str, errors: list[str]) -> None:
    for text in _iter_strings(obj):
        hits = scan_text_secrets(text)
        if hits:
            errors.append(f"{label}: secrets_suspected（{','.join(sorted(set(hits)))}）")
            return


def check_evidence(item_dir: Path, evidence, label: str, errors: list[str]) -> None:
    """校验 evidence/* 文件：存在、常规文件、无符号链接/穿越、类型与大小、文本密钥扫描。"""
    base = item_dir / "evidence"
    if base.is_symlink() or not base.is_dir():
        errors.append(f"{label}: 缺 evidence/ 目录")
        return
    total_bytes = 0
    file_count = 0
    for idx, item in enumerate(evidence):
        rel = item.get("file", "") if isinstance(item, dict) else ""
        if not isinstance(rel, str) or not rel.startswith("evidence/"):
            errors.append(f"{label}: evidence[{idx}].file 必须形如 evidence/<name>")
            continue
        parts = Path(rel).parts
        if ".." in parts or Path(rel).is_absolute():
            errors.append(f"{label}: 证据路径非法 {rel}")
            continue
        cur = item_dir
        symlink = False
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                errors.append(f"{label}: 证据禁止符号链接 {rel}")
                symlink = True
                break
        if symlink:
            continue
        try:
            inside = cur.resolve().is_relative_to(base.resolve())
        except OSError:
            inside = False
        if not inside:
            errors.append(f"{label}: 证据路径越界 {rel}")
            continue
        if not cur.is_file():
            errors.append(f"{label}: 证据文件不存在 {rel}")
            continue
        ext = cur.suffix.lower().lstrip(".")
        if ext not in ALLOWED_EVIDENCE_EXT:
            errors.append(f"{label}: 证据类型不允许 .{ext}（{rel}）")
            continue
        size = cur.stat().st_size
        if size > MAX_EVIDENCE_FILE_BYTES:
            errors.append(f"{label}: 证据超过 10MB（{rel}）")
            continue
        file_count += 1
        total_bytes += size
        if ext in TEXT_EVIDENCE_EXT:
            try:
                text = cur.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            hits = scan_text_secrets(text)
            if hits:
                errors.append(f"{label}: secrets_suspected in {rel}（{','.join(sorted(set(hits)))}）")
    if file_count > MAX_EVIDENCE_FILES:
        errors.append(f"{label}: 证据文件数超过 {MAX_EVIDENCE_FILES}")
    if total_bytes > MAX_EVIDENCE_TOTAL_BYTES:
        errors.append(f"{label}: 证据总量超过 50MB")


def _check_item_dir(item_dir: Path, schema_name: str, label: str, errors: list[str], schemas_dir: Path) -> dict:
    """校验单个 issue/retest 目录，返回解析后的 JSON（失败时为空 dict）。"""
    if item_dir.is_symlink() or not item_dir.is_dir():
        errors.append(f"{label}: 目录不存在或为符号链接")
        return {}
    doc_path = item_dir / f"{schema_name}.json"
    if doc_path.is_symlink() or not doc_path.is_file():
        errors.append(f"{label}: 缺 {schema_name}.json")
        return {}
    try:
        data = json.loads(doc_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"{label}: {schema_name}.json 解析失败（{exc}）")
        return {}
    for err in schema_mod.validate_named(data, schemas_dir, schema_name):
        errors.append(f"{label}: {err}")
    if not isinstance(data, dict):
        return {}
    _scan_json_secrets(data, label, errors)
    return data


def validate_round(round_dir: Path, config: dict, schemas_dir: Path = SCHEMA_DIR) -> tuple[list[str], dict, dict]:
    """校验一个 inbox 轮次。返回 (errors, round_data, extras{issues, retests})。"""
    errors: list[str] = []
    extras: dict[str, dict] = {"issues": {}, "retests": {}}
    if round_dir.is_symlink() or not round_dir.is_dir():
        return [f"轮次目录不存在或为符号链接：{round_dir}"], {}, extras
    round_id = round_dir.name
    if not ROUND_RE.match(round_id):
        errors.append(f"轮次目录名不合法：{round_id}（应为 LYYYYMMDD-NN）")
    for path in round_dir.rglob("*"):
        if path.is_symlink():
            errors.append(f"轮次目录禁止符号链接：{path.relative_to(round_dir)}")
    round_json = round_dir / "round.json"
    if not round_json.is_file():
        errors.append("缺 round.json")
        return errors, {}, extras
    try:
        data = json.loads(round_json.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"round.json 解析失败（{exc}）")
        return errors, {}, extras
    for err in schema_mod.validate_named(data, schemas_dir, "round"):
        errors.append(f"round.json: {err}")
    if not isinstance(data, dict):
        return errors, {}, extras
    _scan_json_secrets(data, "round.json", errors)
    if data.get("round_id") != round_id:
        errors.append(f"round.json.round_id={data.get('round_id')!r} 与目录名 {round_id!r} 不一致")
    if data.get("tester") not in config.get("tester_allowed", ["dsh-win", "trae-cn", "human"]):
        errors.append(f"tester 不在允许集合：{data.get('tester')!r}")

    # issues
    issues_dir = round_dir / "issues"
    issue_ids = list(data.get("issues") or [])
    actual_issues: list[str] = []
    if issues_dir.is_dir():
        actual_issues = sorted(p.name for p in issues_dir.iterdir() if p.is_dir())
    if len(set(issue_ids)) != len(issue_ids):
        errors.append("round.json.issues 含重复 local_id")
    if set(issue_ids) != set(actual_issues):
        errors.append(f"round.json.issues={sorted(issue_ids)} 与 issues/ 目录 {actual_issues} 不一致")
    for local_id in actual_issues:
        label = f"issues/{local_id}"
        if not LOCAL_ID_RE.match(local_id):
            errors.append(f"{label}: local_id 不合法")
        item = _check_item_dir(issues_dir / local_id, "issue", label, errors, schemas_dir)
        if not item:
            continue
        if item.get("local_id") != local_id:
            errors.append(f"{label}: issue.json.local_id={item.get('local_id')!r} 与目录名不一致")
        if item.get("tester") != data.get("tester"):
            errors.append(f"{label}: issue.json.tester 与 round.json.tester 不一致")
        check_evidence(issues_dir / local_id, item.get("evidence") or [], label, errors)
        extras["issues"][local_id] = item

    # retests
    retests_dir = round_dir / "retests"
    retest_ids = list(data.get("retests") or [])
    actual_retests: list[str] = []
    if retests_dir.is_dir():
        actual_retests = sorted(p.name for p in retests_dir.iterdir() if p.is_dir())
    if len(set(retest_ids)) != len(retest_ids):
        errors.append("round.json.retests 含重复 LOOP ID")
    if set(retest_ids) != set(actual_retests):
        errors.append(f"round.json.retests={sorted(retest_ids)} 与 retests/ 目录 {actual_retests} 不一致")
    for loop_id in actual_retests:
        label = f"retests/{loop_id}"
        if not LOOP_ID_RE.match(loop_id):
            errors.append(f"{label}: LOOP ID 不合法")
        item = _check_item_dir(retests_dir / loop_id, "retest", label, errors, schemas_dir)
        if not item:
            continue
        if item.get("loop_id") != loop_id:
            errors.append(f"{label}: retest.json.loop_id={item.get('loop_id')!r} 与目录名不一致")
        if item.get("round_id") != round_id:
            errors.append(f"{label}: retest.json.round_id 与轮次不一致")
        if item.get("tester") != data.get("tester"):
            errors.append(f"{label}: retest.json.tester 与 round.json.tester 不一致")
        check_evidence(retests_dir / loop_id, item.get("evidence") or [], label, errors)
        extras["retests"][loop_id] = item
    return errors, data, extras


# ---------------------------------------------------------------- 收据

def receipt_for(issue: dict, now=None) -> dict:
    receipt = {
        "schema_version": "1.0",
        "loop_id": issue["loop_id"],
        "source": {"round_id": issue["source"]["round_id"], "local_id": issue["source"]["local_id"]},
        "title": issue["title"],
        "severity": issue["severity"],
        "status": issue["status"],
        "updated_at": iso(now),
    }
    for key in (
        "disposition", "run_id", "fix_commit", "release_git", "deployed_at", "gates",
        "verified_specs", "message", "evidence_refs", "blocked_reason", "reject_reason",
    ):
        value = issue.get(key)
        if value not in (None, "", [], {}):
            receipt[key] = value
    return receipt


def write_receipt(home: Path, issue: dict, now=None) -> dict:
    receipt = receipt_for(issue, now)
    errors = schema_mod.validate_named(receipt, SCHEMA_DIR, "receipt")
    if errors:
        raise ValueError(f"回执不符合 schema：{errors}")
    paths = home_paths(home)
    paths["outbox_receipts"].mkdir(parents=True, exist_ok=True)
    from loopctl.core import atomic_write_json

    atomic_write_json(paths["outbox_receipts"] / f"{issue['loop_id']}.json", receipt)
    return receipt


def _move_dir(src: Path, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        stamp = now_cst().strftime("%Y%m%d%H%M%S")
        dst = dst.with_name(f"{dst.name}-{stamp}")
    shutil.move(str(src), str(dst))
    return dst


def _copy_tree(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)


# ---------------------------------------------------------------- 入库

def _reject_round(home: Path, state: dict, round_dir: Path, errors: list[str], now) -> dict:
    paths = home_paths(home)
    round_id = round_dir.name
    dest = _move_dir(round_dir, paths["rejected"] / round_id)
    rejection = {"round_id": round_id, "rejected_at": iso(now), "errors": errors}
    (dest / "REJECTION.json").write_text(json.dumps(rejection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state["rejected_rounds"].append({"round_id": round_id, "at": iso(now), "errors": errors[:10], "path": str(dest)})
    append_history(home, {"event": "round_rejected", "round_id": round_id, "errors": errors[:10]})
    return {"round_id": round_id, "action": "rejected", "errors": errors[:20], "dir": str(dest)}


def _precheck_retests(home: Path, state: dict, retests: dict[str, dict], now) -> list[str]:
    """retest 与当前状态/部署版本的一致性检查；任一失败 → 整轮拒收。"""
    errors: list[str] = []
    release = read_json(home_paths(home)["release"], None)
    current_git = str((release or {}).get("release_git", "")) if isinstance(release, dict) else ""
    for loop_id, retest in retests.items():
        issue = state["issues"].get(loop_id)
        if not issue:
            errors.append(f"retests/{loop_id}: 未知 LOOP ID")
            continue
        if issue["status"] != "fixed_pending_retest":
            errors.append(f"retests/{loop_id}: 当前状态 {issue['status']} 不可复测（要求 fixed_pending_retest）")
            continue
        given = str(retest.get("release_git", ""))
        if not current_git:
            errors.append(f"retests/{loop_id}: 当前无 release.json，无法核对被测版本")
        elif len(given) < 7 or not (current_git.startswith(given) or given.startswith(current_git)):
            errors.append(f"retests/{loop_id}: release_git={given} ≠ 当前部署 {current_git}")
    return errors


def _apply_retests(home, state, retests, round_id, round_data, now, commit_fn, steps) -> list[dict]:
    paths = home_paths(home)
    release = read_json(paths["release"], {}) or {}
    release_git = str(release.get("release_git", ""))
    applied: list[dict] = []
    bug_rows: list[tuple[str, str]] = []
    current_blocks: list[str] = []
    for loop_id, retest in retests.items():
        issue = state["issues"][loop_id]
        result = retest["result"]
        tester = retest.get("tester", "")
        actual = str(retest.get("actual", ""))
        _copy_tree(
            paths["inbox"] / round_id / "retests" / loop_id / "evidence",
            paths["evidence"] / loop_id / f"retest-{round_id}" / "evidence",
        )
        if result == "pass":
            issue["status"] = "closed"
            issue["retest"] = {"round_id": round_id, "result": "pass", "tester": tester, "tested_at": retest.get("tested_at", "")}
            issue["message"] = f"DSH 复测 pass（{round_id}，{tester}，release {release_git}）"
            issue["resolved_at"] = iso(now)
            status_text = f"已修复（DSH 复测 pass，release `{release_git}`，{round_id}）"
            bug_rows.append((loop_id, status_text))
            current_blocks.append(docs_mod.retest_current_block(
                loop_id=loop_id, round_id=round_id, result="pass", release_git=release_git,
                actual=actual or "复测通过", phase="closed（人工确认后可 push）",
            ))
            append_history(home, {"event": "retest_pass", "loop_id": loop_id, "round_id": round_id})
        else:
            issue["status"] = "reopened"
            issue["attempts"] = 0
            issue["message"] = f"DSH 复测 fail（{round_id}）：{actual[:500]}"
            issue["retest"] = {"round_id": round_id, "result": "fail", "tester": tester, "tested_at": retest.get("tested_at", ""), "actual": actual[:2000]}
            status_text = f"复测未通过（reopened，{round_id}；待下一 tick 修复）"
            bug_rows.append((loop_id, status_text))
            current_blocks.append(docs_mod.retest_current_block(
                loop_id=loop_id, round_id=round_id, result="fail", release_git=release_git,
                actual=actual, phase="reopened（已重新入队）",
            ))
            append_history(home, {"event": "retest_fail", "loop_id": loop_id, "round_id": round_id, "actual": actual[:200]})
        issue["updated_at"] = iso(now)
        issue.setdefault("history", []).append({"at": iso(now), "event": f"retest_{result}", "round_id": round_id})
        write_receipt(home, issue, now)
        applied.append({"loop_id": loop_id, "result": result})
        steps.append(f"retest {loop_id} {result} → {issue['status']}")

    if bug_rows or current_blocks:
        root = docs_mod_root(home)
        for loop_id, status_text in bug_rows:
            issue = state["issues"][loop_id]
            docs_mod.update_bug_tracker(
                root, loop_id, severity=issue["severity"], category=issue["category"],
                title=issue["title"], page=issue["page"], status_text=status_text,
                location=_location_for(issue),
            )
        block = "\n\n".join(current_blocks)
        docs_mod.prepend_current(root, block)
        if commit_fn is not None:
            ok, out = commit_fn(root, f"docs(loop): 复测回执 {', '.join(x['loop_id'] for x in applied)}（round {round_id}）",
                                ["docs/bug_tracker.md", "docs/handoff/CURRENT.md"])
            steps.append(f"docs commit（复测）：{'ok' if ok else 'FAILED: ' + tail(out, 300)}")
    return applied


def docs_mod_root(home: Path) -> Path:
    """文档根=仓库根；测试可通过 monkeypatch 覆盖。"""
    return docs_mod.REPO_ROOT if hasattr(docs_mod, "REPO_ROOT") else Path(__file__).resolve().parent.parent


def _location_for(issue: dict) -> str:
    hints = issue.get("source_hints") or []
    if hints:
        return "；".join(f"`{h}`" for h in hints[:3])
    return "（见修复提交）"


def _find_duplicate(state: dict, issue: dict) -> dict | None:
    page = issue.get("page", "")
    norm = normalize_title(issue.get("title", ""))
    return next(
        (i for i in state["issues"].values()
         if i.get("page") == page and normalize_title(i.get("title", "")) == norm),
        None,
    )


def _ingest_issues(home, state, issues, round_id, round_data, now, steps) -> tuple[list[dict], list[dict], dict]:
    paths = home_paths(home)
    created: list[dict] = []
    duplicates: list[dict] = []
    id_map: dict[str, dict] = {}
    for local_id, issue in issues.items():
        title = issue["title"]
        page = issue["page"]
        norm = normalize_title(title)
        existing = next(
            (i for i in state["issues"].values()
             if i.get("page") == page and normalize_title(i.get("title", "")) == norm),
            None,
        )
        if existing:
            loop_id = existing["loop_id"]
            existing.setdefault("duplicates", []).append({
                "round_id": round_id, "local_id": local_id, "title": title, "at": iso(now),
            })
            existing["updated_at"] = iso(now)
            duplicates.append({"local_id": local_id, "loop_id": loop_id, "title": title})
            id_map[local_id] = {"loop_id": loop_id, "action": "duplicate"}
            append_history(home, {"event": "issue_duplicate", "loop_id": loop_id, "round_id": round_id, "local_id": local_id})
            steps.append(f"issue {local_id} → duplicate of {loop_id}")
            continue
        seq = int(state.get("next_loop_seq", 1))
        loop_id = f"LOOP-{seq:03d}"
        state["next_loop_seq"] = seq + 1
        _copy_tree(
            paths["inbox"] / round_id / "issues" / local_id / "evidence",
            paths["evidence"] / loop_id / f"issue-{round_id}" / "evidence",
        )
        record = {
            "loop_id": loop_id,
            "source": {"round_id": round_id, "local_id": local_id, "tester": issue.get("tester", "")},
            "title": title,
            "severity": issue["severity"],
            "category": issue["category"],
            "page": page,
            "steps": issue["steps"],
            "expected": issue["expected"],
            "actual": issue["actual"],
            "source_hints": issue.get("source_hints") or [],
            "related": issue.get("related") or [],
            "evidence": [e["file"] for e in issue.get("evidence") or []],
            "evidence_dir": f"evidence/{loop_id}/issue-{round_id}/evidence",
            "status": "queued",
            "disposition": "",
            "attempts": 0,
            "run_ids": [],
            "created_at": iso(now),
            "updated_at": iso(now),
            "history": [{"at": iso(now), "event": "created", "round_id": round_id, "local_id": local_id}],
            "duplicates": [],
        }
        if issue.get("notes"):
            record["notes"] = issue["notes"]
        state["issues"][loop_id] = record
        write_receipt(home, record, now)
        created.append({"local_id": local_id, "loop_id": loop_id})
        id_map[local_id] = {"loop_id": loop_id, "action": "created"}
        append_history(home, {"event": "issue_created", "loop_id": loop_id, "round_id": round_id, "local_id": local_id})
        steps.append(f"issue {local_id} → {loop_id} queued")
        _ = round_data
    return created, duplicates, id_map


def ingest_rounds(
    home: Path,
    state: dict,
    config: dict,
    repo_root: Path,
    *,
    commit_fn=None,
    now=None,
    dry_run: bool = False,
) -> dict:
    """扫描 inbox 并入库（先处理 retest，再轮次内 issue，最后 issue 入库）。"""
    now = now or now_cst()
    paths = home_paths(home)
    result: dict = {"rounds": [], "steps": [], "blocked": [], "failures": []}
    if not paths["inbox"].is_dir():
        return result
    round_dirs = sorted(
        p for p in paths["inbox"].iterdir()
        if p.is_dir() and not p.name.startswith(".") and not p.name.endswith(".tmp")
    )
    for round_dir in round_dirs:
        round_id = round_dir.name
        errors, round_data, extras = validate_round(round_dir, config)
        if dry_run:
            planned = []
            for local_id in sorted(extras["issues"]):
                issue = extras["issues"][local_id]
                dup = _find_duplicate(state, issue)
                planned.append({
                    "local_id": local_id,
                    "title": issue.get("title", ""),
                    "severity": issue.get("severity", ""),
                    "page": issue.get("page", ""),
                    "duplicate_of": dup["loop_id"] if dup else None,
                })
            result["rounds"].append({
                "round_id": round_id, "action": "validated" if not errors else "would_reject",
                "errors": errors[:20],
                "issues": sorted(extras["issues"]), "retests": sorted(extras["retests"]),
                "would_create": planned,
            })
            continue
        if errors:
            rec = _reject_round(home, state, round_dir, errors, now)
            result["rounds"].append(rec)
            result["steps"].append(f"round {round_id} rejected：{errors[0]}")
            continue
        if round_data.get("status") == "aborted":
            dest = _move_dir(round_dir, paths["archive"] / f"{round_id}-aborted")
            state["rounds"][round_id] = {"round_id": round_id, "status": "aborted", "ingested_at": iso(now), "archive": str(dest)}
            append_history(home, {"event": "round_aborted", "round_id": round_id})
            result["rounds"].append({"round_id": round_id, "action": "aborted", "dir": str(dest)})
            result["steps"].append(f"round {round_id} aborted，已归档")
            continue
        pre_errors = _precheck_retests(home, state, extras["retests"], now)
        if pre_errors:
            rec = _reject_round(home, state, round_dir, pre_errors, now)
            result["rounds"].append(rec)
            result["steps"].append(f"round {round_id} rejected（retest 一致性）：{pre_errors[0]}")
            continue

        steps: list[str] = []
        applied_retests = []
        if extras["retests"]:
            before = len(steps)
            applied_retests = _apply_retests(
                home, state, extras["retests"], round_id, round_data, now, commit_fn, steps
            )
            result["steps"].extend(steps[before:])
        created, duplicates, id_map = _ingest_issues(
            home, state, extras["issues"], round_id, round_data, now, result["steps"]
        )
        id_map_full = {"round_id": round_id, "processed_at": iso(now), "issues": id_map, "retests": applied_retests}
        round_out = paths["outbox_rounds"] / round_id
        round_out.mkdir(parents=True, exist_ok=True)
        (round_out / "id_map.json").write_text(json.dumps(id_map_full, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        dest = _move_dir(round_dir, paths["archive"] / round_id)
        state["rounds"][round_id] = {
            "round_id": round_id,
            "tester": round_data.get("tester", ""),
            "status": "completed",
            "ingested_at": iso(now),
            "new": [c["loop_id"] for c in created],
            "duplicates": [d["loop_id"] for d in duplicates],
            "retests": applied_retests,
            "archive": str(dest),
        }
        append_history(home, {"event": "round_ingested", "round_id": round_id, "new": created, "duplicates": duplicates})
        result["rounds"].append({
            "round_id": round_id, "action": "ingested",
            "new": created, "duplicates": duplicates, "retests": applied_retests,
        })
        result["steps"].append(f"round {round_id} ingested → new {[c['loop_id'] for c in created]} dup {[d['loop_id'] for d in duplicates]} retests {[r['loop_id'] for r in applied_retests]}")
    return result


def write_pending(home: Path, state: dict, config: dict, tick_note: str = "") -> None:
    """outbox/pending.md 只读视图。"""
    now = now_cst()
    lines = [f"# Loop 待处理（{fmt_cst(now)}）", ""]
    if tick_note:
        lines += [f"- 最近 tick：{tick_note}", ""]
    groups = {
        "queued": "待修复", "in_progress": "修复中", "reopened": "复测未通过（待重开修复）",
        "fixed_pending_retest": "待 DSH 复测", "blocked": "blocked", "needs_human": "needs_human",
    }
    for status, label in groups.items():
        rows = [i for i in state["issues"].values() if i.get("status") == status]
        if not rows:
            continue
        lines.append(f"## {label}（{status}）")
        lines.append("")
        if status == "fixed_pending_retest":
            lines.append("> 已部署并过自动门禁；请 DSH 复测：核对 `outbox/release.json` 的 `release_git`，按 `docs/prompts/loop-tester.md` 写复测轮次到 `inbox/`，再触发 `scripts/loop tick`。")
            lines.append("")
        for issue in sorted(rows, key=lambda x: x["loop_id"]):
            extra = ""
            if issue.get("blocked_reason"):
                extra = f"；原因：{issue['blocked_reason']}"
            elif issue.get("message"):
                extra = f"；{issue['message'][:160]}"
            lines.append(f"- {issue['loop_id']} [{issue['severity']}] {issue['title']}（{issue['page']}）{extra}")
        lines.append("")
    closed = [i for i in state["issues"].values() if i.get("status") in ("closed", "not_a_bug", "env_issue", "test_issue", "duplicate")]
    if closed:
        lines.append("## 已结束")
        lines.append("")
        for issue in sorted(closed, key=lambda x: x["loop_id"]):
            lines.append(f"- {issue['loop_id']} → {issue['status']}：{issue['title']}")
        lines.append("")
    lines.append(f"- 最近 tick：{state.get('last_tick') or '—'}")
    from loopctl.core import atomic_write_text

    atomic_write_text(home_paths(home)["pending"], "\n".join(lines) + "\n")
