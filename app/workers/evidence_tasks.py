"""R-06 证据对象存储定时 GC 任务（Celery beat，默认关闭 + dry-run）。

安全口径：
- ``IPPBX_EVIDENCE_GC_ENABLED`` 默认 false：未显式开启时任务直接返回 disabled，
  不建立数据库连接、不列举/删除任何对象；
- ``IPPBX_EVIDENCE_GC_DRY_RUN`` 默认 true：即使开启也只统计 ``would_delete``，
  必须显式设为 false/0 才真正调用 ``store.delete``；
- 具体 mark-and-sweep（引用保护/保留期/limit/单对象失败隔离）复用
  ``ResultEvidenceRepository.gc_orphan_objects``；
- 配置非法时返回 ``status=error``，不抛异常打断 beat。

环境变量：
- ``IPPBX_EVIDENCE_GC_ENABLED`` (bool, default false)
- ``IPPBX_EVIDENCE_GC_DRY_RUN`` (bool, default true)
- ``IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS`` (float >= 0, default 7)
- ``IPPBX_EVIDENCE_GC_BATCH_SIZE`` (int >= 1, default 500)
- ``IPPBX_EVIDENCE_GC_LIMIT`` (int >= 1, default 不限制)
- ``IPPBX_EVIDENCE_GC_BACKEND`` (all|local|s3, default all)
"""

from __future__ import annotations

import importlib
import logging
import math
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from app.repositories import Repositories
from app.workers.celery_app import app

logger = logging.getLogger(__name__)

DEFAULT_GC_OLDER_THAN_DAYS = 7.0
DEFAULT_GC_BATCH_SIZE = 500
_GC_SUMMED_FIELDS = (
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
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class EvidenceGCConfig:
    enabled: bool
    dry_run: bool
    older_than_days: float
    batch_size: int
    limit: Optional[int]
    backend: str


def _parse_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} 必须为布尔值（true/false/1/0）")


def _parse_int(
    environ: Mapping[str, str],
    name: str,
    default: Optional[int],
    *,
    minimum: int,
) -> Optional[int]:
    raw = environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"{name} 必须为整数") from exc
    if value < minimum:
        raise ValueError(f"{name} 必须 >= {minimum}")
    return value


def _parse_days(environ: Mapping[str, str]) -> float:
    raw = environ.get("IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS")
    if raw is None or not str(raw).strip():
        return DEFAULT_GC_OLDER_THAN_DAYS
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise ValueError("IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS 必须为非负数") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError("IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS 必须为非负数")
    return value


def load_gc_config(environ: Mapping[str, str] | None = None) -> EvidenceGCConfig:
    """解析 GC 环境配置；非法值抛 ValueError（由任务入口安全捕获）。"""
    env = os.environ if environ is None else environ
    enabled = _parse_bool(env, "IPPBX_EVIDENCE_GC_ENABLED", False)
    dry_run = _parse_bool(env, "IPPBX_EVIDENCE_GC_DRY_RUN", True)
    older_than_days = _parse_days(env)
    batch_size = _parse_int(
        env,
        "IPPBX_EVIDENCE_GC_BATCH_SIZE",
        DEFAULT_GC_BATCH_SIZE,
        minimum=1,
    )
    limit = _parse_int(env, "IPPBX_EVIDENCE_GC_LIMIT", None, minimum=1)
    backend = str(env.get("IPPBX_EVIDENCE_GC_BACKEND") or "all").strip().lower()
    if backend not in ("all", "local", "s3"):
        raise ValueError("IPPBX_EVIDENCE_GC_BACKEND 必须为 all/local/s3")
    return EvidenceGCConfig(
        enabled=enabled,
        dry_run=dry_run,
        older_than_days=older_than_days,
        batch_size=int(batch_size or DEFAULT_GC_BATCH_SIZE),
        limit=limit,
        backend=backend,
    )


def resolve_stores(backend: str = "all") -> tuple[list[Any], list[str]]:
    """按 backend 构造对象存储；S3 未配置时 all 模式跳过并记录。

    layering 规则不允许 workers 静态依赖 app.services；此处仅在任务真正执行时
    动态解析存储实现（与 scripts/evidence_gc.py 相同的选择口径）。
    """
    if backend not in ("all", "local", "s3"):
        raise ValueError(f"未知证据存储后端: {backend!r}")
    service = importlib.import_module("app.services.evidence_store")
    stores: list[Any] = []
    skipped: list[str] = []
    if backend in ("all", "local"):
        stores.append(service.LocalEvidenceStore())
    if backend in ("all", "s3"):
        try:
            stores.append(service.S3EvidenceStore())
        except service.ConfigurationError:
            if backend == "s3":
                raise
            skipped.append("s3")
    return stores, skipped


def merge_gc_summaries(
    store_summaries: list[dict[str, Any]],
    *,
    backend: str,
    older_than_days: float,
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
    for field in _GC_SUMMED_FIELDS:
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


async def _get_db_session() -> Any:
    from app.workers.test_tasks import _get_db_session as _worker_get_db_session

    return await _worker_get_db_session()


def _run_async(coro: Any) -> Any:
    from app.workers.test_tasks import run_async

    return run_async(coro)


async def run_gc(
    *,
    apply: bool,
    older_than_days: float,
    batch_size: int = DEFAULT_GC_BATCH_SIZE,
    limit: Optional[int] = None,
    backend: str = "all",
    stores: list[Any] | None = None,
    skipped_backends: list[str] | None = None,
    repo: Any | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """执行 mark-and-sweep GC（纯异步，可注入 stores/repo 便于离线单测）。"""
    if older_than_days < 0:
        raise ValueError("older_than_days 不能为负数")
    if batch_size < 1:
        raise ValueError("batch_size 必须为正整数")
    if limit is not None and limit < 1:
        raise ValueError("limit 必须为正整数")
    if stores is None:
        active_stores, skipped = resolve_stores(backend)
    else:
        active_stores = list(stores)
        skipped = list(skipped_backends or [])

    owns_session = False
    session = None
    active_repo = repo
    if active_repo is None:
        session = await _get_db_session()
        owns_session = True
        active_repo = Repositories(session).result_evidence

    try:
        summaries: list[dict[str, Any]] = []
        for store in active_stores:
            summary = await active_repo.gc_orphan_objects(
                store,
                apply=apply,
                older_than_days=older_than_days,
                batch_size=batch_size,
                limit=limit,
                now=now,
            )
            summaries.append(summary)
        if owns_session and session is not None:
            commit = getattr(session, "commit", None)
            if callable(commit):
                await commit()
    except Exception:
        if owns_session and session is not None:
            rollback = getattr(session, "rollback", None)
            if callable(rollback):
                try:
                    await rollback()
                except Exception:
                    pass
        raise
    finally:
        if owns_session and session is not None:
            close = getattr(session, "close", None)
            if callable(close):
                await close()

    return merge_gc_summaries(
        summaries,
        backend=backend,
        older_than_days=older_than_days,
        dry_run=not apply,
        skipped_backends=skipped,
    )


def run_gc_from_env(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """任务同步入口：按环境变量门控并执行 run_gc，异常安全返回状态字典。"""
    try:
        config = load_gc_config(environ)
    except ValueError as exc:
        logger.error("Evidence GC config invalid: %s", exc)
        return {"status": "error", "enabled": False, "error": str(exc)}
    if not config.enabled:
        logger.debug("Evidence GC disabled (IPPBX_EVIDENCE_GC_ENABLED not set)")
        return {"status": "disabled", "enabled": False, "dry_run": config.dry_run}
    try:
        summary = _run_async(
            run_gc(
                apply=not config.dry_run,
                older_than_days=config.older_than_days,
                batch_size=config.batch_size,
                limit=config.limit,
                backend=config.backend,
            )
        )
    except Exception as exc:
        logger.exception("Evidence GC task failed")
        return {
            "status": "error",
            "enabled": True,
            "dry_run": config.dry_run,
            "error_type": type(exc).__name__,
        }
    return {
        "status": "ok",
        "enabled": True,
        "dry_run": config.dry_run,
        "summary": summary,
    }


@app.task(name="app.workers.evidence_tasks.gc_evidence_objects")
def gc_evidence_objects() -> dict[str, Any]:
    """Celery beat 定时任务：证据对象存储孤儿清理（默认关闭/dry-run）。"""
    return run_gc_from_env()
