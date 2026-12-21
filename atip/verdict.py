"""JSON verdict schema v1 与退出码约定（workbench 设计 §4.2/§4.3）。"""

from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from . import __version__

SCHEMA_VERSION = 1

# 退出码即结论：0 pass（含 skip）/ 1 fail / 2 blocked / 3 invalid-input / 4 error
EXIT_CODES = {"pass": 0, "fail": 1, "blocked": 2, "skip": 0, "error": 4}
INVALID_INPUT_EXIT = 3

ENV_FIRST_LOOK = (
    "环境优先（TESTING_POLICY §1.2）：先查工具/环境/配置/依赖/权限，"
    "排除后再归因产品缺陷；blocked/error 不得当作产品 fail。"
)


def git_info(root: Path) -> dict:
    """verdict 必填的 git 锚点（evidence 三方对账用）。"""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
        )
        return {"head": head or "unknown", "dirty": dirty}
    except Exception:
        return {"head": "unknown", "dirty": False}


def make_verdict(
    command: str,
    gate: str,
    verdict: str,
    *,
    root: Path,
    started_at: _dt.datetime,
    duration_s: float,
    summary: dict | None = None,
    failures: list[dict] | None = None,
    env: dict | None = None,
    evidence: dict | None = None,
    secrets_scan: dict | None = None,
) -> dict:
    if verdict not in EXIT_CODES:
        raise ValueError(f"未知 verdict: {verdict}")
    return {
        "schema_version": SCHEMA_VERSION,
        "atip_version": __version__,
        "command": command,
        "gate": gate,
        "verdict": verdict,
        "started_at": started_at.isoformat(timespec="seconds"),
        "duration_s": round(duration_s, 3),
        "agent": os.environ.get("ATIP_AGENT", "unknown"),
        "git": git_info(root),
        "env": env or {},
        "summary": summary or {},
        "failures": failures or [],
        "evidence": evidence or {},
        "secrets_scan": secrets_scan or {"status": "not-implemented", "method": None, "hits": []},
    }


def parse_junit(path: Path) -> dict:
    """从 pytest --junitxml 产物提取结构化计数（不解析自由文本，G2）。"""
    tree = ET.parse(path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = failed = skipped = 0
    for suite in suites:
        total += int(suite.get("tests", 0))
        failed += int(suite.get("failures", 0)) + int(suite.get("errors", 0))
        skipped += int(suite.get("skipped", 0))
    return {"total": total, "passed": total - failed - skipped, "failed": failed, "skipped": skipped}


def junit_failures(path: Path, limit: int = 20) -> list[dict]:
    """提取失败用例 id + 首查指引。"""
    out: list[dict] = []
    for case in ET.parse(path).getroot().iter("testcase"):
        bad = case.find("failure") is not None or case.find("error") is not None
        if not bad:
            continue
        node = case.find("failure") if case.find("failure") is not None else case.find("error")
        msg = (node.get("message") or "").strip().splitlines()
        out.append(
            {
                "id": f"{case.get('classname', '')}.{case.get('name', '')}",
                "first_look": (msg[0][:300] if msg else "无消息") + " | " + ENV_FIRST_LOOK,
            }
        )
        if len(out) >= limit:
            break
    return out


def emit(verdict: dict, as_json: bool) -> int:
    """输出 verdict 并返回退出码。人类模式只打摘要，详情走 --json。"""
    if as_json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
    else:
        print(f"[atip] {verdict['command']} → {verdict['verdict']} (exit {EXIT_CODES[verdict['verdict']]})")
        summary = verdict.get("summary") or {}
        if summary:
            print(f"  summary: {summary}")
        for f in verdict.get("failures", [])[:10]:
            print(f"  FAIL {f.get('id')}: {f.get('first_look')}")
        if verdict["verdict"] in ("blocked", "error"):
            print(f"  {ENV_FIRST_LOOK}")
    return EXIT_CODES[verdict["verdict"]]
