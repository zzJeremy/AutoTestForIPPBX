#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""flow-v1 存量迁移（设计 §7.4 / §7.5）：structured-v1 / 文本用例 → 图。

规则（安全优先，默认只读）：
- ``plan``（默认）：只读连接，按当前格式统计（flow-v1 / case-spec-v2 /
  structured-v1 / text / deprecated），并逐条列出候选的目标动作；
- ``apply``：先备份 ``test_cases``（优先 ``pg_dump -Fc``，无 pg_dump 或非
  PostgreSQL 时退化为 SQLAlchemy SQL 拷贝到 JSON），备份失败拒绝写库；
- 只转换 structured-v1 的 ACTIVE 行（预期 49 条）：``flow_from_structured`` +
  auto 规则 + 编译 + ``test_steps=render_text``，统一 ``spec_review_status=ai_draft``
  且 ``status=评审中``（迁移不得直接激活）；
- 文本用例**仅在显式 ``--case-id`` 时**转换（不批量迁移 461 条文本）；有未映射
  句子也照写，但保持 ``评审中`` 并在报告中给出 unmapped 数量；
- ``case-spec-v2`` 不动（模板确定性，走槽位编辑）；``已废弃`` 除非
  ``--include-deprecated`` 否则不动；已是 flow-v1 的行幂等跳过；
- ``--verify``：核对 ``test_steps == render_text(flow)`` 且
  ``compiled.ir_digest == ir_digest(flow)``，不一致退出码 1。

退出码：0 成功 / 1 失败或核对不一致 / 2 数据库不可达（blocked）/ 3 用法错误。

用法：
    venv/bin/python scripts/flow_migrate.py plan
    venv/bin/python scripts/flow_migrate.py plan --case-id TC-CALL-001
    venv/bin/python scripts/flow_migrate.py apply --limit 10 --verify
    venv/bin/python scripts/flow_migrate.py apply --db-url postgresql+psycopg2://...
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from _scriptlib import read_env_file as _read_env_file  # noqa: E402
from _scriptlib import redact as _redact_text  # noqa: E402
from _scriptlib import to_sync_url  # noqa: E402

FLOW_FORMAT = "flow-v1"
CASE_SPEC_FORMAT = "case-spec-v2"
STRUCTURED_FORMAT = "structured-v1"

FORMAT_FLOW = FLOW_FORMAT
FORMAT_SPEC = CASE_SPEC_FORMAT
FORMAT_STRUCTURED = STRUCTURED_FORMAT
FORMAT_TEXT = "text"
FORMAT_LEGACY_JSON = "legacy-json"
FORMAT_EMPTY = "empty"

STATUS_ACTIVE = "已激活"
STATUS_REVIEW = "评审中"
STATUS_DEPRECATED = "已废弃"

ACTION_STRUCTURED = "convert_structured"
ACTION_TEXT = "convert_text"
ACTION_SKIP = "skip"
ACTION_DEFER = "defer"

DEFAULT_BACKUP_ROOT = Path("data/backups")
ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))

_READ_COLUMNS = (
    "id",
    "case_id",
    "case_name",
    "module",
    "caller_number",
    "callee_number",
    "parameters",
    "steps",
    "test_steps",
    "status",
    "spec_review_status",
)


class DbUrlError(RuntimeError):
    """数据库连接串缺失或不可读（不打印任何凭据）。"""


class BackupError(RuntimeError):
    """备份失败：apply 必须中止。"""


# ---------------------------------------------------------------------------
# 纯函数：格式判定与计划生成（可离线单测，不连库）
# ---------------------------------------------------------------------------

def _status_value(value: Any) -> str:
    """用例状态统一成中文字符串（兼容 SQLAlchemy 枚举）。"""
    return str(getattr(value, "value", value) or "").strip()


def _parse_json(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return None
    return value


def classify_case(steps: Any, test_steps: Any = None) -> str:
    """判定行当前的内容格式（解析优先级见设计 §7.2）。"""
    steps = _parse_json(steps)
    if isinstance(steps, dict):
        fmt = str(steps.get("format") or "")
        if fmt == FLOW_FORMAT:
            return FORMAT_FLOW
        if fmt == CASE_SPEC_FORMAT:
            return FORMAT_SPEC
        if fmt == STRUCTURED_FORMAT:
            return FORMAT_STRUCTURED
        if fmt:
            return fmt
    elif isinstance(steps, list) and steps:
        return FORMAT_LEGACY_JSON
    if isinstance(test_steps, str) and test_steps.strip():
        return FORMAT_TEXT
    return FORMAT_EMPTY


def summarize_formats(rows: list[dict]) -> dict[str, int]:
    """按格式统计（deprecated 单独计入，不重复算格式）。"""
    counts: dict[str, int] = {}
    deprecated = 0
    for row in rows:
        fmt = classify_case(row.get("steps"), row.get("test_steps"))
        counts[fmt] = counts.get(fmt, 0) + 1
        if _status_value(row.get("status")) == STATUS_DEPRECATED:
            deprecated += 1
    counts["deprecated"] = deprecated
    counts["total"] = len(rows)
    return counts


def _skip(case_id: str, fmt: str, reason: str) -> dict:
    return {"case_id": case_id, "current_format": fmt, "action": ACTION_SKIP, "reason": reason}


def build_plan(
    rows: list[dict],
    *,
    include_deprecated: bool = False,
    case_id: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """生成迁移计划：每行给 case_id / 当前格式 / 目标动作。

    ``--case-id`` 显式点名时才允许转换文本用例；``--limit`` 只截断转换候选，
    被截断的标记为 ``defer``（下次批次继续）。
    """
    plan: list[dict] = []
    converted = 0
    for row in rows:
        cid = str(row.get("case_id") or "")
        if case_id and cid != case_id:
            continue
        fmt = classify_case(row.get("steps"), row.get("test_steps"))
        status = _status_value(row.get("status"))

        if fmt == FORMAT_FLOW:
            plan.append(_skip(cid, fmt, "已是 flow-v1（幂等跳过）"))
            continue
        if fmt == FORMAT_SPEC:
            plan.append(_skip(cid, fmt, "case-spec-v2 保持模板确定性，不改"))
            continue
        if fmt == FORMAT_LEGACY_JSON:
            plan.append(_skip(cid, fmt, "旧 JSON 列表不在本次迁移范围"))
            continue
        if fmt == FORMAT_EMPTY:
            plan.append(_skip(cid, fmt, "无 steps 且无 test_steps"))
            continue
        if status == STATUS_DEPRECATED and not include_deprecated:
            plan.append(_skip(cid, fmt, "已废弃（需 --include-deprecated）"))
            continue

        if fmt == FORMAT_STRUCTURED:
            if status != STATUS_ACTIVE and not (status == STATUS_DEPRECATED and include_deprecated):
                plan.append(_skip(cid, fmt, f"structured-v1 非 ACTIVE（{status or '空'}）"))
                continue
            action = ACTION_STRUCTURED
        elif fmt == FORMAT_TEXT:
            if not case_id:
                plan.append(_skip(cid, fmt, "文本用例仅支持 --case-id 显式点名迁移"))
                continue
            if status not in (STATUS_ACTIVE, STATUS_REVIEW):
                plan.append(_skip(cid, fmt, f"文本用例状态 {status or '空'} 不在 ACTIVE/REVIEW"))
                continue
            action = ACTION_TEXT
        else:
            plan.append(_skip(cid, fmt, "未知格式，跳过"))
            continue

        if limit is not None and converted >= limit:
            plan.append({"case_id": cid, "current_format": fmt, "action": ACTION_DEFER, "reason": "--limit 批次外"})
            continue
        converted += 1
        reason = "迁移为 flow-v1（进入 ai_draft/评审中）"
        if status == STATUS_DEPRECATED:
            reason += "；行本身已废弃，状态保持已废弃"
        plan.append({"case_id": cid, "current_format": fmt, "action": action, "reason": reason})
    return plan


def plan_counters(plan: list[dict]) -> dict[str, int]:
    counters = {"convert": 0, "skip": 0, "defer": 0}
    for item in plan:
        if item["action"] in (ACTION_STRUCTURED, ACTION_TEXT):
            counters["convert"] += 1
        elif item["action"] == ACTION_DEFER:
            counters["defer"] += 1
        else:
            counters["skip"] += 1
    return counters


# ---------------------------------------------------------------------------
# 行级转换（纯函数，不写库）
# ---------------------------------------------------------------------------

def _compile_flow(flow: dict, row: dict) -> dict:
    """服务端重编译（变量取行内主被叫与 parameters）。"""
    from app.services.flow_graph import compile_flow

    parameters = row.get("parameters")
    return compile_flow(flow, {
        "caller": row.get("caller_number"),
        "callee": row.get("callee_number"),
        **(parameters if isinstance(parameters, dict) else {}),
    })


def convert_row(row: dict) -> tuple[dict | None, str]:
    """把一行转成 flow-v1 更新集；返回 (updates, error)。error 非空表示跳过该行。"""
    from app.services.flow_graph import flow_from_structured, flow_from_text, ir_digest, render_text
    from app.services.flow_graph.rules import apply_auto_rules

    fmt = classify_case(row.get("steps"), row.get("test_steps"))
    unmapped = 0
    if fmt == FORMAT_STRUCTURED:
        flow = flow_from_structured(row.get("steps"), case=row)
        flow, _applied = apply_auto_rules(flow, case=row)
    elif fmt == FORMAT_TEXT:
        flow = flow_from_text(str(row.get("test_steps") or ""), case=row)
        unmapped = sum(1 for node in flow.get("nodes") or [] if node.get("type") == "unmapped")
    else:
        return None, f"格式 {fmt} 不在迁移范围"

    try:
        flow["compiled"] = _compile_flow(flow, row)
        text = render_text(flow, case=row)
    except Exception as exc:  # noqa: BLE001 单行失败不阻断批次，错误如实上报
        return None, f"{type(exc).__name__}: {exc}"
    if not text.strip():
        return None, "渲染文本为空（没有可执行节点）"

    updates = {
        "steps": flow,
        "test_steps": text,
        # 设计 §7.4：迁移统一进入 ai_draft，评审通过后再激活；已废弃的行保持废弃。
        "status": STATUS_DEPRECATED if _status_value(row.get("status")) == STATUS_DEPRECATED else STATUS_REVIEW,
        "spec_review_status": "ai_draft",
    }
    if flow["compiled"].get("ir_digest") != ir_digest(flow):
        return None, "编译快照 digest 与 IR 不一致"
    if unmapped:
        return updates, f"unmapped={unmapped}"
    return updates, ""


def verify_rows(rows: list[dict]) -> list[dict]:
    """核对 flow 行的 C3/C2：test_steps 等于渲染文本、compiled.ir_digest 一致。"""
    from app.services.flow_graph import ir_digest, render_text

    results: list[dict] = []
    for row in rows:
        steps = _parse_json(row.get("steps"))
        fmt = classify_case(steps, row.get("test_steps"))
        if fmt != FORMAT_FLOW or not isinstance(steps, dict):
            continue
        cid = str(row.get("case_id") or "")
        compiled = steps.get("compiled") if isinstance(steps.get("compiled"), dict) else {}
        expected = ir_digest(steps)
        actual_text = str(row.get("test_steps") or "")
        rendered = render_text(steps, case=row)
        text_ok = _normalize_text(actual_text) == _normalize_text(rendered)
        digest_ok = compiled.get("ir_digest") == expected
        problems = []
        if not text_ok:
            problems.append("test_steps≠render_text")
        if not digest_ok:
            problems.append("compiled.ir_digest≠ir_digest")
        results.append({
            "case_id": cid,
            "ir_digest": expected,
            "text_ok": text_ok,
            "digest_ok": digest_ok,
            "ok": text_ok and digest_ok,
            "detail": "、".join(problems) or "OK",
        })
    return results


def _normalize_text(text: str) -> str:
    return "\n".join(line.strip() for line in str(text or "").splitlines() if line.strip())


# ---------------------------------------------------------------------------
# 数据库访问
# ---------------------------------------------------------------------------

read_env_file = _read_env_file
redact = _redact_text


def resolve_db_url(db_url: str | None = None) -> str:
    """连接串优先级：--db-url → 环境变量 → /etc/sysconfig/ippbx-test。"""
    if db_url:
        return db_url
    env_url = os.environ.get("IPPBX_DATABASE_URL")
    if env_url:
        return env_url
    url = read_env_file(ENV_FILE).get("IPPBX_DATABASE_URL")
    if not url:
        raise DbUrlError("未找到 IPPBX_DATABASE_URL（--db-url / 环境变量 / 环境文件均未提供）")
    return url


def _test_cases_table():
    from app.models.test_case import TestCase

    return TestCase.__table__


def load_rows(engine) -> list[dict]:
    """读取迁移所需列（只读 SELECT）。"""
    from sqlalchemy import select

    table = _test_cases_table()
    columns = [table.c[name] for name in _READ_COLUMNS]
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            from sqlalchemy import text

            # 显式只读事务：plan 阶段绝不可能写库。
            conn.execute(text("SET TRANSACTION READ ONLY"))
        result = conn.execute(select(*columns).order_by(table.c.id)).mappings().all()
    return [_normalize_row(dict(item)) for item in result]


def _normalize_row(row: dict) -> dict:
    normalized = dict(row)
    for key in ("status",):
        normalized[key] = _status_value(normalized.get(key))
    normalized["steps"] = _parse_json(normalized.get("steps"))
    if not isinstance(normalized.get("parameters"), dict):
        normalized["parameters"] = {}
    normalized["module"] = _status_value(normalized.get("module"))
    return normalized


def _backup_via_sqlalchemy(engine, path: Path) -> Path:
    """整表 SQL 拷贝为 JSON（无需 ORM 列定义，任何方言可用）。"""
    from sqlalchemy import text

    with engine.connect() as conn:
        result = conn.execute(text("SELECT * FROM test_cases"))
        keys = list(result.keys())
        rows = [dict(zip(keys, tuple(item), strict=False)) for item in result]
    path.write_text(
        json.dumps(rows, ensure_ascii=False, indent=1, default=str) + "\n",
        encoding="utf-8",
    )
    return path


def _pg_env(engine) -> dict[str, str]:
    """从引擎 URL 拆出 pg 环境变量（凭据只进子进程环境，不进命令行/日志）。"""
    from sqlalchemy.engine import make_url

    url = make_url(str(engine.url))
    env = dict(os.environ)
    if url.host:
        env["PGHOST"] = url.host
    if url.port:
        env["PGPORT"] = str(url.port)
    if url.username:
        env["PGUSER"] = url.username
    if url.password:
        env["PGPASSWORD"] = url.password
    if url.database:
        env["PGDATABASE"] = url.database
    return env


def backup_table(engine, backup_dir: Path) -> Path:
    """备份 test_cases：pg_dump -Fc 优先，不可用/失败时退化为 SQL 拷贝 JSON。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dump_problem = ""
    if engine.dialect.name == "postgresql" and shutil.which("pg_dump"):
        dump_path = backup_dir / f"test_cases-{stamp}.dump"
        try:
            completed = subprocess.run(
                ["pg_dump", "-Fc", "-t", "test_cases", "-f", str(dump_path)],
                env=_pg_env(engine),
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            dump_problem = f"pg_dump 执行失败: {type(exc).__name__}"
        else:
            if completed.returncode == 0 and dump_path.is_file() and dump_path.stat().st_size > 0:
                return dump_path
            dump_problem = f"pg_dump 返回 {completed.returncode}: {redact(completed.stderr or '')}"
    if dump_problem:
        # 备份方式退化不影响“有备份”这一前提，但必须让运维看到原因。
        print(f"[WARN] {dump_problem}；改用 SQL 拷贝备份", file=sys.stderr)
    json_path = backup_dir / f"test_cases-{stamp}.json"
    try:
        _backup_via_sqlalchemy(engine, json_path)
    except Exception as exc:  # noqa: BLE001 备份失败必须让 apply 中止
        raise BackupError(f"SQL 拷贝备份失败: {type(exc).__name__}: {redact(str(exc))}") from exc
    if not json_path.is_file() or json_path.stat().st_size == 0:
        raise BackupError("SQL 拷贝备份为空文件")
    return json_path


def apply_row(engine, row: dict, updates: dict) -> None:
    """按行事务更新单条用例（JSON 列由 ORM 表定义负责序列化）。"""
    from sqlalchemy import update

    table = _test_cases_table()
    with engine.begin() as conn:
        conn.execute(
            update(table)
            .where(table.c.id == row["id"])
            .values(
                steps=updates["steps"],
                test_steps=updates["test_steps"],
                status=updates["status"],
                spec_review_status=updates["spec_review_status"],
            )
        )


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

_ACTION_LABELS = {
    ACTION_STRUCTURED: "structured-v1 → flow-v1",
    ACTION_TEXT: "文本 → flow-v1（保留 unmapped）",
    ACTION_SKIP: "跳过",
    ACTION_DEFER: "延后（--limit）",
}


def print_format_summary(counts: dict[str, int]) -> None:
    print("当前格式分布：")
    for key in (
        FORMAT_FLOW, FORMAT_SPEC, FORMAT_STRUCTURED, FORMAT_TEXT,
        FORMAT_LEGACY_JSON, FORMAT_EMPTY, "deprecated", "total",
    ):
        if key in counts:
            label = "已废弃合计" if key == "deprecated" else ("合计" if key == "total" else key)
            print(f"  {label:<14} {counts[key]}")
    for key, value in counts.items():
        if key not in {
            FORMAT_FLOW, FORMAT_SPEC, FORMAT_STRUCTURED, FORMAT_TEXT,
            FORMAT_LEGACY_JSON, FORMAT_EMPTY, "deprecated", "total",
        }:
            print(f"  {key:<14} {value}")


def print_plan(plan: list[dict]) -> None:
    if not plan:
        print("（无匹配用例）")
        return
    print(f"{'用例ID':<20} {'当前格式':<14} {'目标动作':<28} 说明")
    for item in plan:
        action = _ACTION_LABELS.get(item["action"], item["action"])
        print(f"{item['case_id']:<20} {item['current_format']:<14} {action:<28} {item.get('reason', '')}")


def print_verify(results: list[dict]) -> bool:
    if not results:
        print("核对：没有 flow-v1 行")
        return True
    print(f"{'用例ID':<20} {'文本一致':<8} {'digest一致':<10} 结论")
    all_ok = True
    for item in results:
        all_ok = all_ok and item["ok"]
        print(
            f"{item['case_id']:<20} {'是' if item['text_ok'] else '否':<8} "
            f"{'是' if item['digest_ok'] else '否':<10} {item['detail']}"
        )
    return all_ok


# ---------------------------------------------------------------------------
# 模式实现
# ---------------------------------------------------------------------------

def _select_plan(rows: list[dict], args: argparse.Namespace) -> list[dict]:
    return build_plan(
        rows,
        include_deprecated=args.include_deprecated,
        case_id=args.case_id,
        limit=args.limit,
    )


def run_plan(engine, args: argparse.Namespace) -> int:
    rows = load_rows(engine)
    print_format_summary(summarize_formats(rows))
    plan = _select_plan(rows, args)
    counters = plan_counters(plan)
    print(
        f"\n迁移计划：可转换 {counters['convert']} / 跳过 {counters['skip']} / 延后 {counters['defer']}"
    )
    print_plan(plan)
    if args.verify:
        print("\n一致性核对（C3/C2）：")
        return 0 if print_verify(verify_rows(rows)) else 1
    print("\n[DRY-RUN] 未写库；确认无误后执行 apply（会先备份 test_cases）。")
    return 0


def run_apply(engine, args: argparse.Namespace) -> int:
    rows = load_rows(engine)
    by_case_id = {str(row["case_id"]): row for row in rows}
    plan = _select_plan(rows, args)
    candidates = [item for item in plan if item["action"] in (ACTION_STRUCTURED, ACTION_TEXT)]
    print_format_summary(summarize_formats(rows))
    print(f"\napply：候选 {len(candidates)} 条")
    if not candidates:
        print("[OK] 没有需要迁移的行（幂等：重复执行无二次改动）")
        if args.verify:
            print("\n一致性核对（C3/C2）：")
            return 0 if print_verify(verify_rows(rows)) else 1
        return 0

    backup_dir = Path(args.backup_dir) if args.backup_dir else (
        DEFAULT_BACKUP_ROOT / time.strftime("flow-migration-%Y%m%d-%H%M%S")
    )
    try:
        backup_path = backup_table(engine, backup_dir)
    except BackupError as exc:
        print(f"[FAIL] 备份失败，拒绝写库：{exc}", file=sys.stderr)
        return 1
    print(f"[OK] 已备份 test_cases → {backup_path}")

    applied = 0
    failed = 0
    unmapped_total = 0
    for item in candidates:
        cid = item["case_id"]
        row = by_case_id.get(cid)
        if row is None:
            print(f"  MISS  {cid}: 行数据缺失", file=sys.stderr)
            failed += 1
            continue
        updates, error = convert_row(row)
        if updates is None:
            print(f"  FAIL  {cid}: {error}", file=sys.stderr)
            failed += 1
            continue
        try:
            apply_row(engine, row, updates)
        except Exception as exc:  # noqa: BLE001 单行失败不影响其它行
            print(f"  FAIL  {cid}: {type(exc).__name__}: {redact(str(exc))}", file=sys.stderr)
            failed += 1
            continue
        applied += 1
        match = re.match(r"unmapped=(\d+)", error or "")
        if match:
            unmapped_total += int(match.group(1))
            print(f"  OK    {cid} (unmapped={match.group(1)}，保持评审中)")
        else:
            print(f"  OK    {cid}")
    print(
        f"\nAPPLY 完成：计划 {len(candidates)} 条，写入 {applied} 条，失败 {failed} 条；"
        f"unmapped 合计 {unmapped_total}；备份 {backup_path}"
    )
    if args.verify:
        print("\n一致性核对（C3/C2）：")
        ok = print_verify(verify_rows(load_rows(engine)))
        if not ok:
            print("[FAIL] 核对不一致（见上表）", file=sys.stderr)
            return 1
    return 0 if failed == 0 else 1


def build_engine(db_url: str):
    from sqlalchemy import create_engine

    return create_engine(to_sync_url(db_url), pool_pre_ping=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="flow-v1 存量迁移（默认 plan 只读；apply 前强制备份）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "mode", nargs="?", default="plan", choices=["plan", "apply"],
        help="plan=只读预演（默认）；apply=迁移写库",
    )
    parser.add_argument(
        "--db-url",
        help="数据库连接串（缺省读 IPPBX_DATABASE_URL 或 /etc/sysconfig/ippbx-test）",
    )
    parser.add_argument("--case-id", help="只处理指定用例（文本用例迁移必须显式点名）")
    parser.add_argument(
        "--include-deprecated", action="store_true",
        help="连已废弃用例一起迁移（默认不动）",
    )
    parser.add_argument(
        "--backup-dir",
        help="备份目录（默认 data/backups/flow-migration-YYYYmmdd-HHMMSS）",
    )
    parser.add_argument("--limit", type=int, help="本次最多转换 N 条（分批）")
    parser.add_argument(
        "--verify", action="store_true",
        help="核对 test_steps==render_text 与 compiled.ir_digest==ir_digest，不一致退出 1",
    )
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit 必须为正整数")
    return args


def main(argv: list[str] | None = None, *, engine=None) -> int:
    """脚本入口；``engine`` 仅测试注入（生产从 --db-url/环境解析）。"""
    args = parse_args(argv)
    if engine is None:
        try:
            db_url = resolve_db_url(args.db_url)
        except DbUrlError as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2
        try:
            engine = build_engine(db_url)
        except Exception as exc:  # noqa: BLE001 连接串非法同属环境问题
            print(f"[BLOCKED] 数据库连接串不可用: {type(exc).__name__}: {redact(str(exc))}", file=sys.stderr)
            return 2

    try:
        if args.mode == "apply":
            return run_apply(engine, args)
        return run_plan(engine, args)
    except Exception as exc:  # noqa: BLE001 连不上库属于 blocked，不能崩栈
        from sqlalchemy.exc import SQLAlchemyError

        if isinstance(exc, SQLAlchemyError):
            print(f"[BLOCKED] 数据库不可达: {type(exc).__name__}: {redact(str(exc))}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
