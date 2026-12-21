#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用例工作台「待迁移格式」中的人工用例标记（默认只读，``--apply`` 才写库）。

背景：58 条 text/REVIEW 用例在历史迁移补丁里已经标注
``parameters.blocked=true`` + ``blocked_reason``（硬件/外部设备/协议一致性/
长时保持等不可自动化原因），但工作台只看格式，仍把它们算作「待迁移格式」。
本脚本逐条**复核标记完整性**后补 ``parameters.case_kind="manual"``，让工作台
把它们归入「人工/不可自动化」桶；**不生成 flow-v1**（避免伪造可执行流程）。

规则（安全优先）：
- 只有 ``blocked is True`` 且 ``blocked_reason`` 非空的用例才标记；
- 缺少阻断说明 → 跳过并报告，交由人工判断，不猜测；
- 已有 ``case_kind=manual`` 幂等跳过；
- 每条独立提交，并立即回读验证（case_kind/blocked/blocked_reason）；
- 不修改 steps/test_steps/status/评审状态。

退出码：0 成功（含跳过） / 1 存在未通过复核的用例 / 2 数据库不可达 / 3 用法错误。

用法：
    venv/bin/python scripts/case_manual_mark.py plan
    venv/bin/python scripts/case_manual_mark.py apply --case-ids TC-PBXAUX-001,TC-PBXAUX-002
    venv/bin/python scripts/case_manual_mark.py verify --json /tmp/manual.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from _scriptlib import redact as _redact_text  # noqa: E402
from _scriptlib import to_sync_url  # noqa: E402

ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))
CASE_KIND_MANUAL = "manual"
TARGET_QUERY = (
    "select id, case_id, parameters, steps, test_steps, status "
    "from test_cases where steps is null and status = 'REVIEW' order by case_id"
)


class DbUrlError(RuntimeError):
    """数据库连接串缺失或不可读（不打印任何凭据）。"""


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[7:].strip()
            values[key] = value.strip().strip("'\"")
    except OSError:
        return {}
    return values


def resolve_db_url(explicit: str | None = None) -> str:
    url = explicit or os.environ.get("IPPBX_DATABASE_URL") or _read_env_file(ENV_FILE).get(
        "IPPBX_DATABASE_URL"
    )
    if not url:
        raise DbUrlError("缺少 IPPBX_DATABASE_URL（环境变量或 /etc/sysconfig/ippbx-test）")
    return to_sync_url(url)


def review_case(case_id: str, parameters: Any) -> dict[str, Any]:
    """复核单条用例是否可以标记为人工用例（纯函数，不连库）。

    返回 ``{"case_id", "action", "reason", "ok"}``：
    - ``action=mark``：标记为 manual；
    - ``action=skip``：已是 manual（幂等）；
    - ``action=reject``：阻断标记不完整，不能自动标记。
    """
    if not isinstance(parameters, dict):
        return {
            "case_id": case_id,
            "action": "reject",
            "ok": False,
            "reason": "parameters 不是对象，无法判断人工标记",
        }
    reason = str(parameters.get("blocked_reason") or "").strip()
    blocked = parameters.get("blocked") is True
    if parameters.get("case_kind") == CASE_KIND_MANUAL:
        return {
            "case_id": case_id,
            "action": "skip",
            "ok": bool(blocked and reason),
            "reason": reason or "已标记 manual 但缺少 blocked_reason",
        }
    if not blocked:
        return {
            "case_id": case_id,
            "action": "reject",
            "ok": False,
            "reason": "未标注 blocked=true：不属于已确认的人工用例",
        }
    if not reason:
        return {
            "case_id": case_id,
            "action": "reject",
            "ok": False,
            "reason": "blocked=true 但缺少 blocked_reason，需人工补充",
        }
    return {"case_id": case_id, "action": "mark", "ok": True, "reason": reason}


def _connect(url: str):
    import psycopg2
    from psycopg2.extras import RealDictCursor

    try:
        conn = psycopg2.connect(url)
    except Exception as exc:  # noqa: BLE001 - 连接失败按 blocked 处理
        raise DbUrlError(f"数据库不可达：{_redact_text(exc)}") from exc
    conn.autocommit = False
    return conn, RealDictCursor


def _load(conn, cursor_factory, case_ids: set[str] | None) -> list[dict[str, Any]]:
    with conn.cursor(cursor_factory=cursor_factory) as cur:
        cur.execute(TARGET_QUERY)
        rows = cur.fetchall()
    if case_ids:
        rows = [row for row in rows if row["case_id"] in case_ids]
    return list(rows)


def _verify_row(params: Any, expected_reason: str) -> tuple[bool, str]:
    if not isinstance(params, dict):
        return False, "parameters 不是对象"
    if params.get("case_kind") != CASE_KIND_MANUAL:
        return False, "case_kind 未写入"
    if params.get("blocked") is not True:
        return False, "blocked 标记丢失"
    if str(params.get("blocked_reason") or "").strip() != expected_reason:
        return False, "blocked_reason 被改写"
    return True, ""


def run(args: argparse.Namespace) -> int:
    case_ids = {item.strip() for item in (args.case_ids or []) if item.strip()} or None
    if args.command == "verify" and not case_ids:
        case_ids = None

    url = resolve_db_url(args.db_url)
    conn, cursor_factory = _connect(url)
    results: list[dict[str, Any]] = []
    try:
        rows = _load(conn, cursor_factory, case_ids)
        if not rows:
            print("[EMPTY] 没有匹配的待迁移用例")
            return 0
        for row in rows:
            case_id = str(row["case_id"])
            params = row["parameters"]
            decision = review_case(case_id, params)
            if decision["action"] == "reject":
                results.append({**decision, "verified": False})
                continue
            if args.command == "plan" or args.command == "verify":
                results.append(
                    {
                        **decision,
                        "verified": decision["ok"],
                        "action": "would_mark" if decision["action"] == "mark" else "skip",
                    }
                )
                continue

            expected_reason = decision["reason"]
            if decision["action"] == "mark":
                new_params = dict(params)
                new_params["case_kind"] = CASE_KIND_MANUAL
                with conn.cursor() as cur:
                    cur.execute(
                        "update test_cases set parameters = %s where id = %s and steps is null",
                        (json.dumps(new_params, ensure_ascii=False), row["id"]),
                    )
                conn.commit()
            verified, error = _verify_row(
                _reload_parameters(conn, row["id"]), expected_reason
            )
            results.append(
                {
                    **decision,
                    "verified": verified,
                    "error": error,
                }
            )
    finally:
        conn.close()

    for item in results:
        status = "OK" if item.get("verified") else "FAIL"
        print(
            f"[{status}] {item['case_id']}: {item['action']} "
            f"{item.get('error') or item.get('reason') or ''}"
        )

    ok = sum(1 for item in results if item.get("verified"))
    failed = len(results) - ok
    summary = {"total": len(results), "ok": ok, "failed": failed, "command": args.command}
    payload = {"summary": summary, "results": results}
    if args.json:
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if failed == 0 else 1


def _reload_parameters(conn, row_id: int) -> Any:
    with conn.cursor() as cur:
        cur.execute("select parameters from test_cases where id = %s", (row_id,))
        row = cur.fetchone()
    return row[0] if row else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="人工用例标记（默认只读）")
    parser.add_argument("command", choices=("plan", "apply", "verify"))
    parser.add_argument("--case-ids", default="", help="逗号分隔的 case_id；空=全部待迁移")
    parser.add_argument("--json", default="", help="结果写入 JSON 文件")
    parser.add_argument("--db-url", default="", help="覆盖 IPPBX_DATABASE_URL（仅脚本用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.case_ids = [item for item in (args.case_ids or "").split(",") if item.strip()]
    try:
        return run(args)
    except DbUrlError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
