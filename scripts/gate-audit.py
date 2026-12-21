#!/usr/bin/env python3
"""gate-audit.py — 门禁固化流水线审计 + 水位扫描 + 基线燃尽（workbench 设计 §4.10 元门禁 1/2/3）。

默认（处置审计，元门禁 1）检查三件事（报告模式，M3 先报告后阻断）：
  1. gate_backlog.yaml schema 与三态封闭（converted 需 check_ref；not-convertible 需 reason）
  2. 约定生效日之后关闭的缺陷必须在台账有处置（sources 覆盖）
  3. AGENTS.md 硬性规则必须在 prose 盘点表有处置标注

扩展模式：
  --scan      水位扫描：新关单/新经验候选 + 已转类别 recurrence_patterns 复发警报（元门禁 2）
  --baseline  采集 ruff B/BLE/C901 总数 + noqa 数，检查连续 N 次未下降（元门禁 3）
  --all       三者全跑
  --update-state  扫描/基线成功后推进水位（cron 用；状态默认 /var/lib/atip/gate_state.json，本地不入库）

用法（181 上建议 venv/bin/python）：
  python3 scripts/gate-audit.py            # 报告模式：有发现也退出 0
  python3 scripts/gate-audit.py --strict   # 阻断模式：有发现/复发/基线停滞退出 1
  python3 scripts/gate-audit.py --json     # 结构化 verdict（atip schema v1 预览）

退出码：0=无发现或报告模式；1=strict 且有发现/复发/基线停滞；4=工具自身错误。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
BACKLOG = ROOT / "docs" / "gate_backlog.yaml"
BUG_TRACKER = ROOT / "docs" / "bug_tracker.md"
INVENTORY = ROOT / "docs" / "gate_prose_inventory.md"
AGENTS = ROOT / "AGENTS.md"

CLOSED_STATUSES = {"已修复", "已确认非问题"}
DISPOSITIONS = {"converted", "convertible", "not-convertible"}
FORMS = {"lint", "arch-test", "type", "cli-gate", "mechanism", "doc-lint"}
LAYERS = {"static", "verify", "architecture", "entry"}
INVENTORY_DISPOSITIONS = {"已转", "可转", "不可转"}
ID_RE = re.compile(r"^(?:[A-Z]+-)+\d+$")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
RULE_RE = re.compile(r"^(\d+)\.\s")
EXPERIENCE_ENTRY_RE = re.compile(r"^###\s+(\d{4}-\d{2}-\d{2})\s+(.+)$")
STATE_DEFAULT = Path(os.environ.get("ATIP_GATE_STATE", "/var/lib/atip/gate_state.json"))
EXPERIENCE_DEFAULT = Path(os.environ.get("ATIP_EXPERIENCE_DIR", "/opt/workbench/experience"))
EXPERIENCE_FILES = ("经验记录.md", "踩坑记录.md")


def parse_bug_rows(text: str) -> list[dict]:
    """从 bug_tracker markdown 提取含 ID/状态/日期的表格行（不追溯表结构差异）。"""
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) < 3:
            continue
        status = cells[0].replace("*", "").strip()
        if status not in CLOSED_STATUSES:
            continue
        bug_id = next((c for c in cells if ID_RE.match(c.replace("*", ""))), None)
        date = next((c for c in reversed(cells) if DATE_RE.fullmatch(c)), None)
        if bug_id and date:
            rows.append({"id": bug_id.replace("*", ""), "status": status, "date": date, "raw": line})
    return rows


def covered_ids(backlog: dict) -> set[str]:
    covered: set[str] = set()
    for item in backlog.get("items", []):
        covered.update(str(s) for s in item.get("sources", []))
    return covered


def find_uncovered(rows: list[dict], covered: set[str], exempt_before: str) -> list[dict]:
    """生效日之后关闭、且台账无处置的缺陷。"""
    out = []
    for row in rows:
        if row["date"] >= exempt_before and row["id"] not in covered:
            out.append(row)
    return out


def validate_backlog(data: dict) -> list[str]:
    """schema 与三态封闭校验，返回错误描述列表。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["backlog 顶层必须是 mapping"]
    if data.get("schema_version") != 1:
        errors.append("schema_version 必须为 1")
    if not DATE_RE.fullmatch(str(data.get("exempt_before", ""))):
        errors.append("exempt_before 必须是 YYYY-MM-DD")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return errors + ["items 必须是非空列表"]
    seen: set[str] = set()
    for item in items:
        bid = item.get("id", "?")
        if not re.fullmatch(r"B\d+", str(bid)):
            errors.append(f"{bid}: id 必须形如 B<数字>")
        if bid in seen:
            errors.append(f"{bid}: id 重复（写入前查重纪律）")
        seen.add(bid)
        if not item.get("class"):
            errors.append(f"{bid}: 缺 class（类别一句话，写类别不写实例）")
        if item.get("form") not in FORMS:
            errors.append(f"{bid}: form 必须是 {sorted(FORMS)}")
        if item.get("layer") not in LAYERS:
            errors.append(f"{bid}: layer 必须是 {sorted(LAYERS)}")
        disp = item.get("disposition")
        if disp not in DISPOSITIONS:
            errors.append(f"{bid}: disposition 必须是三态之一 {sorted(DISPOSITIONS)}（不允许'忘了'）")
        elif disp == "converted" and not item.get("check_ref"):
            errors.append(f"{bid}: converted 必须附 check_ref（检查上线+prose 瘦身+台账置位三同步）")
        elif disp == "not-convertible" and not item.get("reason"):
            errors.append(f"{bid}: not-convertible 必须附 reason")
        if not isinstance(item.get("sources", []), list):
            errors.append(f"{bid}: sources 必须是列表")
    return errors


def parse_hard_rules(agents_text: str) -> list[str]:
    """AGENTS.md '硬性规则' 节的编号规则 → R1..Rn。"""
    rules: list[str] = []
    in_section = False
    for line in agents_text.splitlines():
        if line.startswith("## "):
            in_section = "硬性规则" in line
            continue
        if in_section:
            m = RULE_RE.match(line)
            if m:
                rules.append(f"R{m.group(1)}")
    return rules


def parse_inventory(text: str) -> dict[str, str]:
    """盘点表 → {规则ID: 处置}。行格式 | R1/C1 | 出处 | 摘要 | 处置 | 候选/检查 | 理由 |"""
    result: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) >= 4 and re.fullmatch(r"[RC]\d+", cells[0]):
            result[cells[0]] = cells[3]
    return result


def load_state(path: Path) -> dict:
    """读取水位/基线状态；缺失时返回空状态（首次运行）。"""
    if not path.exists():
        return {"schema_version": 1, "last_scan": None, "baseline": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("gate state 必须是 JSON object")
    data.setdefault("schema_version", 1)
    data.setdefault("last_scan", None)
    data.setdefault("baseline", [])
    return data


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_experience_entries(text: str) -> list[dict]:
    """解析经验库 `### YYYY-MM-DD 标题` 条目（正文到下一个 ###）。"""
    entries: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        m = EXPERIENCE_ENTRY_RE.match(line)
        if m:
            if current:
                entries.append(current)
            current = {"date": m.group(1), "title": m.group(2).strip(), "body": ""}
        elif current is not None:
            current["body"] += line + "\n"
    if current:
        entries.append(current)
    return entries


def scan_watermark(
    root: Path,
    backlog: dict,
    state: dict,
    experience_dir: Path,
    today: str | None = None,
) -> dict:
    """水位扫描 + 元门禁 2（已转类别复发候选）。只报告，永不自动转化。"""
    today_iso = today or _dt.date.today().isoformat()
    since = str(state.get("last_scan") or backlog.get("exempt_before") or today_iso)
    covered = covered_ids(backlog)
    rows = parse_bug_rows((root / "docs" / "bug_tracker.md").read_text(encoding="utf-8"))
    new_bugs = [
        {"id": r["id"], "status": r["status"], "date": r["date"]}
        for r in rows
        if r["date"] >= since and r["id"] not in covered
    ]

    experience: list[dict] = []
    files_read: list[str] = []
    for name in EXPERIENCE_FILES:
        path = experience_dir / name
        if not path.exists():
            continue
        files_read.append(str(path))
        for entry in parse_experience_entries(path.read_text(encoding="utf-8")):
            if entry["date"] >= since:
                experience.append({**entry, "source": name})

    recurrence: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in backlog.get("items", []):
        if item.get("disposition") != "converted":
            continue
        for pattern in item.get("recurrence_patterns") or []:
            try:
                rx = re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"{item.get('id')}: recurrence_pattern 非法：{exc}") from exc
            converted_at = str(item.get("converted_at") or since)
            threshold = max(converted_at, since)
            for row in rows:
                if row["date"] >= threshold and rx.search(row["raw"]):
                    key = (str(item["id"]), pattern, f"bug {row['id']}")
                    if key not in seen:
                        seen.add(key)
                        recurrence.append(
                            {"id": item["id"], "pattern": pattern, "where": f"bug_tracker {row['id']} ({row['date']})"}
                        )
            for entry in experience:
                if entry["date"] >= threshold and (rx.search(entry["title"]) or rx.search(entry["body"])):
                    key = (str(item["id"]), pattern, f"exp {entry['date']} {entry['title']}")
                    if key not in seen:
                        seen.add(key)
                        recurrence.append(
                            {
                                "id": item["id"],
                                "pattern": pattern,
                                "where": f"experience {entry['date']} {entry['title']}",
                            }
                        )

    return {
        "since": since,
        "today": today_iso,
        "new_bug_candidates": new_bugs,
        "experience_candidates": [{"date": e["date"], "title": e["title"], "source": e["source"]} for e in experience],
        "recurrence_alarms": recurrence,
        "experience_files": files_read,
    }


def count_noqa(root: Path) -> int:
    """统计 app/tests 中 `# noqa` 行数（M3 基线存量指标）。"""
    count = 0
    for base in ("app", "tests"):
        for path in (root / base).rglob("*.py"):
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "# noqa" in line:
                    count += 1
    return count


def baseline_sample(root: Path, today: str | None = None) -> dict:
    """采集一次 M3 基线：ruff B/BLE/C901 总数 + noqa 数 + HEAD。"""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "app",
            "tests",
            "--select",
            "B,BLE,C901",
            "--exit-zero",
            "--statistics",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ruff 运行失败（工具层）：{(proc.stderr or proc.stdout).strip()[:200]}")
    m = re.search(r"Found (\d+) errors?", proc.stdout)
    total = int(m.group(1)) if m else 0
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    return {
        "date": today or _dt.date.today().isoformat(),
        "head": head,
        "ruff_total": total,
        "noqa": count_noqa(root),
    }


def append_baseline(state: dict, sample: dict, keep: int = 26) -> None:
    """按日期去重后追加，保留最近 keep 个样本。"""
    samples = [s for s in state.get("baseline", []) if s.get("date") != sample.get("date")]
    samples.append(sample)
    state["baseline"] = samples[-keep:]


def baseline_alarm(samples: list[dict], window: int = 4) -> str | None:
    """元门禁 3：连续 window 次基线未下降 → 报告（M3 可能卡在报告阶段）。

    计量用 ruff_total + noqa：把 finding 改成 noqa 会降低 ruff_total 却抬高 noqa，
    合并计量可防止“假燃尽”。
    """
    if len(samples) < window:
        return None
    recent = samples[-window:]
    totals = [int(s.get("ruff_total", 0)) + int(s.get("noqa", 0)) for s in recent]
    if totals[-1] <= 0:
        return None
    if all(totals[i] >= totals[i - 1] for i in range(1, len(totals))):
        return (
            f"基线连续 {window} 次未下降（ruff+noqa {totals[0]} → {totals[-1]}）："
            "M3 可能卡在报告阶段，给 B/BLE/C901 排期或设期限"
        )
    return None


def audit(root: Path = ROOT) -> tuple[list[str], dict]:
    """执行全部检查，返回 (findings, summary)。文件缺失/解析失败抛异常由上层落 error。"""
    findings: list[str] = []
    backlog = yaml.safe_load((root / "docs" / "gate_backlog.yaml").read_text(encoding="utf-8"))
    errors = validate_backlog(backlog)
    findings.extend(f"[台账] {e}" for e in errors)

    rows = parse_bug_rows((root / "docs" / "bug_tracker.md").read_text(encoding="utf-8"))
    uncovered = find_uncovered(rows, covered_ids(backlog), str(backlog.get("exempt_before", "")))
    findings.extend(
        f"[入口漏] {r['id']}（{r['date']} {r['status']}）关闭但台账无处置：补 sources 或登记 not-convertible"
        for r in uncovered
    )

    expected = parse_hard_rules((root / "AGENTS.md").read_text(encoding="utf-8"))
    inv_path = root / "docs" / "gate_prose_inventory.md"
    inventory = parse_inventory(inv_path.read_text(encoding="utf-8")) if inv_path.exists() else {}
    if not inv_path.exists():
        findings.append("[prose] 缺 docs/gate_prose_inventory.md 盘点表")
    for rule in expected:
        disp = inventory.get(rule)
        if disp is None:
            findings.append(f"[prose] AGENTS.md 硬规则 {rule} 无盘点标注（已转/可转/不可转）")
        elif disp not in INVENTORY_DISPOSITIONS:
            findings.append(f"[prose] {rule} 处置 '{disp}' 不在 {sorted(INVENTORY_DISPOSITIONS)}")

    summary = {
        "backlog_items": len(backlog.get("items", [])),
        "backlog_errors": len(errors),
        "closed_bugs_scanned": len(rows),
        "uncovered_bugs": len(uncovered),
        "hard_rules": len(expected),
        "rules_annotated": sum(1 for r in expected if inventory.get(r) in INVENTORY_DISPOSITIONS),
    }
    return findings, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="门禁固化流水线审计 + 水位扫描 + 基线燃尽（报告模式，M3）")
    parser.add_argument("--json", action="store_true", help="输出结构化 verdict")
    parser.add_argument("--strict", action="store_true", help="有发现/复发/基线停滞时退出 1（转阻断后用）")
    parser.add_argument("--scan", action="store_true", help="水位扫描 + 已转类别复发警报（元门禁 2）")
    parser.add_argument("--baseline", action="store_true", help="采集 M3 基线并检查燃尽（元门禁 3）")
    parser.add_argument("--all", action="store_true", help="处置审计 + 水位扫描 + 基线燃尽")
    parser.add_argument("--state", type=Path, default=STATE_DEFAULT, help=f"水位/基线状态文件（默认 {STATE_DEFAULT}）")
    parser.add_argument(
        "--experience-dir", type=Path, default=EXPERIENCE_DEFAULT, help="经验库目录（默认 /opt/workbench/experience）"
    )
    parser.add_argument("--update-state", action="store_true", help="扫描/基线成功后推进水位（cron 用）")
    args = parser.parse_args(argv)

    run_audit = args.all or not (args.scan or args.baseline)
    run_scan = args.all or args.scan
    run_baseline = args.all or args.baseline

    started = _dt.datetime.now().astimezone()
    findings: list[str] = []
    summary: dict = {}
    scan_result: dict | None = None
    baseline_result: dict | None = None
    alarms: list[str] = []

    try:
        state: dict = load_state(args.state) if (run_scan or run_baseline) else {}
        backlog: dict = {}
        if run_audit:
            findings, summary = audit()
        if run_scan:
            backlog = yaml.safe_load((ROOT / "docs" / "gate_backlog.yaml").read_text(encoding="utf-8"))
            scan_result = scan_watermark(ROOT, backlog, state, args.experience_dir)
            alarms.extend(
                f"[复发] {a['id']} 命中 {a['pattern']} @ {a['where']}" for a in scan_result["recurrence_alarms"]
            )
        if run_baseline:
            sample = baseline_sample(ROOT)
            append_baseline(state, sample)
            alarm = baseline_alarm(state["baseline"])
            baseline_result = {"sample": sample, "samples": len(state["baseline"]), "alarm": alarm}
            if alarm:
                alarms.append(f"[基线] {alarm}")
        if args.update_state and (run_scan or run_baseline):
            if run_scan and scan_result:
                state["last_scan"] = scan_result["today"]
            save_state(args.state, state)
    except Exception as exc:  # 工具自身错误 ≠ 审计发现，退出 4（设计 §4.3）
        if args.json:
            print(
                json.dumps(
                    {
                        "schema_version": 1,
                        "command": "gate-audit",
                        "verdict": "error",
                        "started_at": started.isoformat(timespec="seconds"),
                        "failures": [{"id": "tool-error", "first_look": f"工具/环境层：{exc}"}],
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"gate-audit 工具错误（非审计发现）：{exc}", file=sys.stderr)
        return 4

    verdict = "pass" if not (findings or alarms) else "fail"
    if args.json:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "command": "gate-audit",
                    "verdict": verdict,
                    "started_at": started.isoformat(timespec="seconds"),
                    "summary": summary,
                    "failures": [{"id": f"finding-{i}", "first_look": f} for i, f in enumerate(findings, 1)],
                    "scan": scan_result,
                    "baseline": baseline_result,
                    "alarms": alarms,
                    "report_only": not args.strict,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if run_audit:
            print("=== 门禁固化审计（gate-audit，报告模式 M3）===")
            for key, val in summary.items():
                print(f"{key}: {val}")
            if findings:
                print(f"\n发现 {len(findings)} 项：")
                for f in findings:
                    print(f"  - {f}")
            else:
                print("\n无发现。")
        if scan_result:
            print("\n=== 水位扫描（元门禁 2：已转类别复发）===")
            print(f"since: {scan_result['since']}（扫描日 {scan_result['today']}）")
            print(f"经验文件: {len(scan_result['experience_files'])}")
            print(f"新增关单候选: {len(scan_result['new_bug_candidates'])}")
            print(f"经验候选: {len(scan_result['experience_candidates'])}")
            print(f"复发警报: {len(scan_result['recurrence_alarms'])}")
            for bug in scan_result["new_bug_candidates"]:
                print(f"  - 关单候选 {bug['id']}（{bug['date']} {bug['status']}）")
            for exp in scan_result["experience_candidates"]:
                print(f"  - 经验候选 {exp['date']} {exp['title']}（{exp['source']}）")
            for alarm in scan_result["recurrence_alarms"]:
                print(f"  - 复发 {alarm['id']}：{alarm['pattern']} @ {alarm['where']}")
        if baseline_result:
            print("\n=== 基线燃尽（元门禁 3）===")
            sample = baseline_result["sample"]
            print(
                f"date={sample['date']} head={sample['head']} ruff_total={sample['ruff_total']} noqa={sample['noqa']}"
            )
            print(f"samples={baseline_result['samples']} alarm={baseline_result['alarm'] or 'none'}")
        if not args.strict:
            print("\nREPORT-ONLY：退出 0（转阻断请加 --strict，走 M3 收紧流程）")
    if (findings or alarms) and args.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
