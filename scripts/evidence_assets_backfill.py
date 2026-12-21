#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-06 follow-up 证据资产（evidence_assets）回填脚本（默认 dry-run）。

用法：
    venv/bin/python scripts/evidence_assets_backfill.py --dry-run
    venv/bin/python scripts/evidence_assets_backfill.py --apply --limit 100
    venv/bin/python scripts/evidence_assets_backfill.py --apply --kinds screenshot,pbx_log_archive
    venv/bin/python scripts/evidence_assets_backfill.py --apply --backend local
    venv/bin/python scripts/evidence_assets_backfill.py --dry-run --discover-local --kinds pcap,sipp_log
    venv/bin/python scripts/evidence_assets_backfill.py --apply --discover-local --execution-id 123 --kinds pcap

行为：
- 扫描旧表引用路径：``test_results.screenshot_path``、``pbx_log_sessions.archive_path``；
- ``--discover-local``（显式 opt-in）额外发现 ``data/pcap`` 与 ``data/sipp_logs`` 白名单本地
  文件，按文件名时间戳（或 mtime，UTC）关联唯一执行窗口；多窗口/无窗口跳过不猜测；
  ``--execution-id N`` 可显式覆盖所有发现文件的 execution_id（有误关联风险，需谨慎）；
- 逐个安全解析路径（拒绝 ../ 与目录逃逸）、读取哈希/大小，写入 EvidenceStore 并登记
  ``evidence_assets``；
- 默认 dry-run：不写对象存储、不改数据库；``--apply`` 才落库；
- 幂等：按 (kind, sha256, execution_id) 查重跳过已登记资产；不删除本地原件；
- import 本模块不建立数据库连接、不发起网络请求。

退出码：0 成功 / 1 存在单项错误 / 2 数据库或对象存储不可达 / 3 用法或配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.models.evidence_asset import ASSET_KINDS  # noqa: E402
from app.services.evidence_store import default_store  # noqa: E402

ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="回填非判据证据资产登记表 evidence_assets（默认 dry-run）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="仅统计不写入（默认）",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="实际写对象存储并登记数据库",
    )
    parser.add_argument("--limit", type=int, default=None, help="最多处理候选条目数")
    parser.add_argument(
        "--kinds",
        default="",
        help="逗号分隔的资产类型（screenshot,pcap,pbx_log_archive,sipp_log,other）；空=全部",
    )
    parser.add_argument(
        "--backend",
        choices=("local", "s3"),
        default=None,
        help="显式指定 EvidenceStore 后端（默认读 IPPBX_EVIDENCE_BACKEND 或 local）",
    )
    parser.add_argument("--db-url", default="", help="显式数据库 URL（默认读环境/sysconfig）")
    parser.add_argument(
        "--discover-local",
        action="store_true",
        help="额外发现本地 PCAP/SIPp 日志并按执行时间窗确定性关联（默认关闭）",
    )
    parser.add_argument(
        "--execution-id",
        type=int,
        default=None,
        help="仅为 --discover-local 使用：将所有发现文件显式关联到该 execution_id（跳过时间窗匹配；有误关联风险）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    return parser


def parse_kinds(value: str | None) -> list[str] | None:
    """解析并校验 --kinds；空返回 None（全部类型）。"""
    raw = (value or "").strip()
    if not raw:
        return None
    kinds: list[str] = []
    for part in raw.split(","):
        normalized = part.strip().lower()
        if not normalized:
            continue
        if normalized not in ASSET_KINDS:
            raise ValueError(
                f"不支持的资产类型: {normalized!r}（可选: {','.join(ASSET_KINDS)}）"
            )
        if normalized not in kinds:
            kinds.append(normalized)
    return kinds or None


def _resolve_db_url(explicit: str = "") -> str:
    raw = (explicit or os.environ.get("IPPBX_DATABASE_URL") or "").strip()
    if not raw and ENV_FILE.is_file():
        try:
            for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == "IPPBX_DATABASE_URL":
                    raw = value.strip().strip('"').strip("'")
                    break
        except OSError:
            raw = ""
    return raw


def _to_async_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://"):]
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://"):]
    return url


def format_summary(summary: dict[str, Any]) -> str:
    mode = "DRY-RUN" if summary.get("dry_run", True) else "APPLY"
    lines = [
        f"[{mode}] backend={summary.get('backend') or 'default'} "
        f"scanned={summary.get('scanned', 0)} recorded={summary.get('recorded', 0)} "
        f"would_record={summary.get('would_record', 0)} "
        f"skipped={summary.get('skipped', 0)} missing={summary.get('missing', 0)} "
        f"errors={summary.get('errors', 0)}",
        f"bytes_scanned={summary.get('bytes_scanned', 0)}",
        f"discover_local={str(bool(summary.get('discover_local', False))).lower()} "
        f"discovered={summary.get('discovered', 0)} "
        f"discovered_matched={summary.get('discovered_matched', 0)} "
        f"ambiguous={summary.get('ambiguous', 0)} "
        f"unmatched={summary.get('unmatched', 0)}",
    ]
    for detail in summary.get("error_details", [])[:10]:
        lines.append(f"  error: {detail}")
    for detail in summary.get("ambiguous_details", [])[:10]:
        lines.append(f"  ambiguous: {detail}")
    for detail in summary.get("unmatched_details", [])[:10]:
        lines.append(f"  unmatched: {detail}")
    return "\n".join(lines)


async def _load_execution_windows(session: Any) -> list[tuple[Any, Any, Any]]:
    """查询已关闭执行（start_time/end_time 均非空）的时间窗口。"""
    from sqlalchemy import select

    from app.models.test_execution import TestExecution

    result = await session.execute(
        select(
            TestExecution.id,
            TestExecution.start_time,
            TestExecution.end_time,
        )
        .where(
            TestExecution.start_time.is_not(None),
            TestExecution.end_time.is_not(None),
        )
        .order_by(TestExecution.id.asc())
    )
    return [(row[0], row[1], row[2]) for row in result.all()]


async def run_async(args: argparse.Namespace) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.repositories.evidence_asset_repo import EvidenceAssetRepository

    url = _resolve_db_url(args.db_url)
    if not url:
        raise FileNotFoundError("database_url 未配置（IPPBX_DATABASE_URL）")
    kinds = parse_kinds(args.kinds)
    discover_local = bool(getattr(args, "discover_local", False))
    override_execution_id = getattr(args, "execution_id", None)
    if override_execution_id is not None:
        if (
            isinstance(override_execution_id, bool)
            or not isinstance(override_execution_id, int)
            or override_execution_id < 1
        ):
            raise ValueError("--execution-id 必须为正整数")
        if not discover_local:
            raise ValueError("--execution-id 需与 --discover-local 同时使用")
    store = None
    if args.apply:
        store = default_store(args.backend) if args.backend else default_store()
    engine = create_async_engine(_to_async_url(url), pool_pre_ping=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            repo = EvidenceAssetRepository(session)
            execution_windows = None
            if discover_local and override_execution_id is None:
                execution_windows = await _load_execution_windows(session)
            summary = await repo.backfill_from_legacy(
                store,
                dry_run=not args.apply,
                limit=args.limit,
                kinds=kinds,
                discover_local=discover_local,
                execution_windows=execution_windows,
                execution_id=override_execution_id,
            )
            if args.apply:
                await session.commit()
            else:
                await session.rollback()
            return summary
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0
    if args.limit is not None and args.limit < 1:
        print("--limit 必须为正整数", file=sys.stderr)
        return 3
    if args.execution_id is not None:
        if args.execution_id < 1:
            print("--execution-id 必须为正整数", file=sys.stderr)
            return 3
        if not args.discover_local:
            print("--execution-id 需与 --discover-local 同时使用", file=sys.stderr)
            return 3
    try:
        parse_kinds(args.kinds)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 3

    try:
        summary = asyncio.run(run_async(args))
    except FileNotFoundError as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"invalid: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # DB 连接失败/后端配置错误
        message = str(exc)
        # 避免回显连接串中的口令
        if "://" in message and "@" in message:
            message = type(exc).__name__
        print(f"error: {type(exc).__name__}: {message}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        print(format_summary(summary))
    return 1 if summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
