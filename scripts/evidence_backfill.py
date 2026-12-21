#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-06 result_evidence 元数据回填脚本（默认 dry-run）。

用法：
    venv/bin/python scripts/evidence_backfill.py --dry-run
    venv/bin/python scripts/evidence_backfill.py --apply --limit 100
    venv/bin/python scripts/evidence_backfill.py --apply --offload --batch-size 200

行为：
- 为既有行补齐 sha256/size_bytes/mime_type/digest（默认保留内联 payload）；
- ``--offload`` 时超过阈值的 payload 写入本地 EvidenceStore 并清空内联 payload；
- 默认 dry-run，不写对象存储也不改数据库；``--apply`` 才落库；
- 按 id 游标分批（``--after-id`` 可断点续跑），幂等重跑；
- import 本模块不建立数据库连接。

退出码：0 成功 / 1 存在单行错误 / 2 数据库不可达 / 3 用法或配置错误。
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

from app.services.evidence_store import default_store  # noqa: E402

ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="回填 result_evidence 存储元数据（默认 dry-run）"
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
        help="实际写入数据库/对象存储",
    )
    parser.add_argument("--limit", type=int, default=None, help="最多扫描行数")
    parser.add_argument("--batch-size", type=int, default=200, help="每批行数")
    parser.add_argument("--after-id", type=int, default=0, help="从该 id 之后继续（断点续跑）")
    parser.add_argument(
        "--offload",
        action="store_true",
        help="将超过阈值的内联 payload 迁入 EvidenceStore 并清空 payload",
    )
    parser.add_argument(
        "--inline-max-bytes",
        type=int,
        default=None,
        help="内联阈值字节数（默认读取 IPPBX_EVIDENCE_INLINE_MAX_BYTES 或 8192）",
    )
    parser.add_argument("--db-url", default="", help="显式数据库 URL（默认读环境/sysconfig）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    return parser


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
        f"[{mode}] scanned={summary.get('scanned', 0)} updated={summary.get('updated', 0)} "
        f"skipped={summary.get('skipped', 0)} missing_payload={summary.get('missing_payload', 0)} "
        f"errors={summary.get('errors', 0)}",
        f"would_update={summary.get('would_update', 0)} "
        f"would_offload={summary.get('would_offload', 0)} "
        f"offloaded={summary.get('offloaded', 0)} "
        f"bytes_scanned={summary.get('bytes_scanned', 0)} "
        f"offload_bytes={summary.get('offload_bytes', 0)}",
    ]
    for detail in summary.get("error_details", [])[:10]:
        lines.append(f"  error: {detail}")
    return "\n".join(lines)


async def run_async(args: argparse.Namespace) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.repositories.result_evidence_repo import ResultEvidenceRepository

    url = _resolve_db_url(args.db_url)
    if not url:
        raise FileNotFoundError("database_url 未配置（IPPBX_DATABASE_URL）")
    store = None
    if args.apply and args.offload:
        store = default_store()
    engine = create_async_engine(_to_async_url(url), pool_pre_ping=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            repo = ResultEvidenceRepository(session)
            summary = await repo.backfill_metadata(
                store,
                dry_run=not args.apply,
                batch_size=args.batch_size,
                offload=bool(args.offload),
                inline_max_bytes=args.inline_max_bytes,
                limit=args.limit,
                after_id=args.after_id,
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
    if args.batch_size < 1:
        print("--batch-size 必须为正整数", file=sys.stderr)
        return 3
    if args.after_id < 0:
        print("--after-id 不能为负数", file=sys.stderr)
        return 3

    try:
        summary = asyncio.run(run_async(args))
    except FileNotFoundError as exc:
        print(f"blocked: {exc}", file=sys.stderr)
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
