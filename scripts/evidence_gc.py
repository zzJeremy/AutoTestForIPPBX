#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-06 证据对象存储 GC（mark-and-sweep，默认 dry-run）。

用法：
    venv/bin/python scripts/evidence_gc.py --dry-run
    venv/bin/python scripts/evidence_gc.py --apply --older-than-days 30
    venv/bin/python scripts/evidence_gc.py --apply --backend local --limit 100

行为：
- mark：读取 ``result_evidence`` 中所有带 ``uri`` 的行作为受保护引用；
- sweep：列举对象存储（local/s3），只删除 **未被引用** 且修改时间早于
  ``now - older_than_days*86400`` 的对象；
- 默认 dry-run 不调用删除；``--apply`` 才实际删除；``--limit`` 限制本轮最多
  删除/报告的对象数；``--batch-size`` 控制删除分块；
- 引用保护优先于保留期/limit；时间缺失（last_modified 无法解析）的对象保守跳过；
- import 本模块不建立数据库连接、不发起网络请求。

退出码：0 成功 / 1 存在单对象删除失败 / 2 数据库或对象存储不可达 / 3 用法或配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.services.evidence_store import (  # noqa: E402
    ConfigurationError,
    LocalEvidenceStore,
    S3EvidenceStore,
)

ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))
_SUMMED_FIELDS = (
    "scanned",
    "references",
    "referenced_objects",
    "orphans",
    "recent",
    "unknown_age",
    "eligible",
    "limit_skipped",
    "selected",
    "deleted",
    "would_delete",
    "failed",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="清理证据对象存储中未被 result_evidence 引用的过期对象（默认 dry-run）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅统计不删除（默认）")
    mode.add_argument("--apply", action="store_true", help="实际删除孤儿对象")
    parser.add_argument(
        "--older-than-days",
        type=int,
        default=30,
        help="保留期天数；只清理早于该时间的对象（0 表示清理全部非未来对象）",
    )
    parser.add_argument("--batch-size", type=int, default=500, help="删除分块大小")
    parser.add_argument("--limit", type=int, default=None, help="本轮最多删除/报告的对象数")
    parser.add_argument(
        "--backend",
        choices=("all", "local", "s3"),
        default="all",
        help="清理的后端（all 时未配置的 S3 自动跳过）",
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


def resolve_stores(backend: str) -> tuple[list[Any], list[str]]:
    """按 --backend 构造存储实例；all 模式下 S3 未配置则跳过并记录。"""
    stores: list[Any] = []
    skipped: list[str] = []
    if backend in ("all", "local"):
        stores.append(LocalEvidenceStore())
    if backend in ("all", "s3"):
        try:
            stores.append(S3EvidenceStore())
        except ConfigurationError:
            if backend == "s3":
                raise
            skipped.append("s3")
    return stores, skipped


def merge_summaries(
    store_summaries: list[dict[str, Any]],
    *,
    backend: str,
    older_than_days: int,
    dry_run: bool,
    skipped_backends: list[str] | None = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "dry_run": dry_run,
        "backend": backend,
        "older_than_days": older_than_days,
        "skipped_backends": list(skipped_backends or []),
        "stores": store_summaries,
    }
    for field in _SUMMED_FIELDS:
        merged[field] = sum(int(item.get(field, 0) or 0) for item in store_summaries)
    merged["deleted_uris"] = [
        uri for item in store_summaries for uri in (item.get("deleted_uris") or [])
    ]
    merged["would_delete_uris"] = [
        uri for item in store_summaries for uri in (item.get("would_delete_uris") or [])
    ]
    merged["errors"] = [
        error for item in store_summaries for error in (item.get("errors") or [])
    ]
    if store_summaries:
        merged["cutoff"] = store_summaries[0].get("cutoff")
        merged["generated_at"] = store_summaries[0].get("generated_at")
    return merged


def format_summary(summary: dict[str, Any]) -> str:
    mode = "DRY-RUN" if summary.get("dry_run", True) else "APPLY"
    lines = [
        f"[{mode}] backend={summary.get('backend', 'all')} "
        f"older_than_days={summary.get('older_than_days', 0)} "
        f"scanned={summary.get('scanned', 0)} "
        f"referenced_objects={summary.get('referenced_objects', 0)} "
        f"orphans={summary.get('orphans', 0)} "
        f"recent={summary.get('recent', 0)} "
        f"eligible={summary.get('eligible', 0)} "
        f"deleted={summary.get('deleted', 0)} "
        f"would_delete={summary.get('would_delete', 0)} "
        f"failed={summary.get('failed', 0)}",
    ]
    for store in summary.get("stores", []):
        lines.append(
            f"  [{store.get('backend', 'unknown')}] scanned={store.get('scanned', 0)} "
            f"referenced_objects={store.get('referenced_objects', 0)} "
            f"orphans={store.get('orphans', 0)} recent={store.get('recent', 0)} "
            f"unknown_age={store.get('unknown_age', 0)} eligible={store.get('eligible', 0)} "
            f"limit_skipped={store.get('limit_skipped', 0)} "
            f"deleted={store.get('deleted', 0)} would_delete={store.get('would_delete', 0)} "
            f"failed={store.get('failed', 0)}"
        )
    for skipped in summary.get("skipped_backends", []):
        lines.append(f"  skipped: {skipped}（未配置）")
    for error in summary.get("errors", [])[:10]:
        lines.append(f"  error: {error}")
    return "\n".join(lines)


async def run_async(args: argparse.Namespace) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.repositories.result_evidence_repo import ResultEvidenceRepository

    url = _resolve_db_url(args.db_url)
    if not url:
        raise FileNotFoundError("database_url 未配置（IPPBX_DATABASE_URL）")
    stores, skipped = resolve_stores(args.backend)
    now = datetime.now(timezone.utc)
    engine = create_async_engine(_to_async_url(url), pool_pre_ping=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            repo = ResultEvidenceRepository(session)
            summaries: list[dict[str, Any]] = []
            for store in stores:
                summary = await repo.gc_orphan_objects(
                    store,
                    apply=bool(args.apply),
                    older_than_days=args.older_than_days,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    now=now,
                )
                summaries.append(summary)
    finally:
        await engine.dispose()
    return merge_summaries(
        summaries,
        backend=args.backend,
        older_than_days=args.older_than_days,
        dry_run=not bool(args.apply),
        skipped_backends=skipped,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0
    if args.older_than_days < 0:
        print("--older-than-days 不能为负数", file=sys.stderr)
        return 3
    if args.batch_size < 1:
        print("--batch-size 必须为正整数", file=sys.stderr)
        return 3
    if args.limit is not None and args.limit < 1:
        print("--limit 必须为正整数", file=sys.stderr)
        return 3

    try:
        summary = asyncio.run(run_async(args))
    except FileNotFoundError as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 3
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # DB 连接失败/对象存储不可达等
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
    return 1 if summary.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
