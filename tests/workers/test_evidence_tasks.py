"""R-06 证据 GC 定时任务单元测试（离线，mock 会话/仓库/对象存储）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.evidence_store import ConfigurationError, LocalEvidenceStore
from app.workers import evidence_tasks
from app.workers.celery_app import app as celery_app

pytestmark = pytest.mark.unit


def test_load_gc_config_defaults_are_safe():
    config = evidence_tasks.load_gc_config({})
    assert config.enabled is False
    assert config.dry_run is True
    assert config.older_than_days == 7.0
    assert config.batch_size == 500
    assert config.limit is None
    assert config.backend == "all"


def test_load_gc_config_reads_env_overrides():
    config = evidence_tasks.load_gc_config(
        {
            "IPPBX_EVIDENCE_GC_ENABLED": "yes",
            "IPPBX_EVIDENCE_GC_DRY_RUN": "0",
            "IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS": "30.5",
            "IPPBX_EVIDENCE_GC_BATCH_SIZE": "25",
            "IPPBX_EVIDENCE_GC_LIMIT": "10",
            "IPPBX_EVIDENCE_GC_BACKEND": "S3",
        }
    )
    assert config.enabled is True
    assert config.dry_run is False
    assert config.older_than_days == 30.5
    assert config.batch_size == 25
    assert config.limit == 10
    assert config.backend == "s3"


@pytest.mark.parametrize(
    "env",
    [
        {"IPPBX_EVIDENCE_GC_ENABLED": "maybe"},
        {"IPPBX_EVIDENCE_GC_DRY_RUN": "nope"},
        {"IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS": "-1"},
        {"IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS": "nan"},
        {"IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS": "abc"},
        {"IPPBX_EVIDENCE_GC_BATCH_SIZE": "0"},
        {"IPPBX_EVIDENCE_GC_LIMIT": "0"},
        {"IPPBX_EVIDENCE_GC_BACKEND": "ftp"},
    ],
)
def test_load_gc_config_rejects_invalid_env(env):
    with pytest.raises(ValueError):
        evidence_tasks.load_gc_config(env)


def test_merge_gc_summaries_aggregates_counts_and_errors():
    local = {
        "backend": "local",
        "cutoff": "2026-12-08T00:00:00Z",
        "generated_at": "2026-12-15T00:00:00Z",
        "references": 2,
        "scanned": 3,
        "referenced_objects": 1,
        "orphans": 2,
        "recent": 1,
        "unknown_age": 0,
        "eligible": 1,
        "limit_skipped": 0,
        "selected": 1,
        "deleted": 1,
        "would_delete": 0,
        "deleted_uris": ["aa/" + "aa" + "0" * 62],
        "would_delete_uris": [],
        "failed": 0,
        "errors": [],
    }
    s3 = {
        "backend": "s3",
        "cutoff": "2026-12-08T00:00:00Z",
        "generated_at": "2026-12-15T00:00:00Z",
        "references": 2,
        "scanned": 2,
        "referenced_objects": 1,
        "orphans": 1,
        "recent": 0,
        "unknown_age": 0,
        "eligible": 1,
        "limit_skipped": 0,
        "selected": 1,
        "deleted": 0,
        "would_delete": 0,
        "deleted_uris": [],
        "would_delete_uris": [],
        "failed": 1,
        "errors": ["s3://bucket/evidence/bb/x: fail"],
    }
    merged = evidence_tasks.merge_gc_summaries(
        [local, s3],
        backend="all",
        older_than_days=7,
        dry_run=False,
        skipped_backends=["x"],
    )
    assert merged["scanned"] == 5
    assert merged["deleted"] == 1
    assert merged["failed"] == 1
    assert merged["deleted_uris"] == local["deleted_uris"]
    assert merged["errors"] == s3["errors"]
    assert merged["skipped_backends"] == ["x"]
    assert merged["cutoff"] == "2026-12-08T00:00:00Z"
    assert len(merged["stores"]) == 2


class _FakeRepo:
    def __init__(self, *, fail: bool = False):
        self.calls = []
        self.fail = fail

    async def gc_orphan_objects(self, store, **kwargs):
        self.calls.append((store, dict(kwargs)))
        if self.fail:
            raise RuntimeError("gc failed")
        return {
            "backend": store.storage_name,
            "cutoff": "2026-12-08T00:00:00Z",
            "generated_at": "2026-12-15T00:00:00Z",
            "references": 1,
            "scanned": 2,
            "referenced_objects": 1,
            "orphans": 1,
            "recent": 0,
            "unknown_age": 0,
            "eligible": 1,
            "limit_skipped": 0,
            "selected": 1,
            "deleted": 1 if kwargs["apply"] else 0,
            "would_delete": 0 if kwargs["apply"] else 1,
            "deleted_uris": ["aa/" + "aa" + "0" * 62] if kwargs["apply"] else [],
            "would_delete_uris": [] if kwargs["apply"] else ["aa/" + "aa" + "0" * 62],
            "failed": 0,
            "errors": [],
        }


async def test_run_gc_uses_injected_repo_and_stores_dry_run_and_apply():
    repo = _FakeRepo()
    stores = [SimpleNamespace(storage_name="local"), SimpleNamespace(storage_name="s3")]
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    dry = await evidence_tasks.run_gc(
        apply=False,
        older_than_days=7,
        batch_size=25,
        limit=10,
        backend="all",
        stores=stores,
        skipped_backends=["x"],
        repo=repo,
        now=now,
    )

    assert dry["dry_run"] is True
    assert dry["backend"] == "all"
    assert dry["older_than_days"] == 7
    assert dry["scanned"] == 4
    assert dry["would_delete"] == 2
    assert dry["deleted"] == 0
    assert dry["skipped_backends"] == ["x"]
    assert len(repo.calls) == 2
    for store, kwargs in repo.calls:
        assert store in stores
        assert kwargs["apply"] is False
        assert kwargs["older_than_days"] == 7
        assert kwargs["batch_size"] == 25
        assert kwargs["limit"] == 10
        assert kwargs["now"] is now

    applied = await evidence_tasks.run_gc(
        apply=True,
        older_than_days=0,
        backend="local",
        stores=stores[:1],
        repo=repo,
    )
    assert applied["dry_run"] is False
    assert applied["deleted"] == 1
    assert applied["would_delete"] == 0


async def test_run_gc_acquires_worker_session_and_closes(monkeypatch):
    repo = _FakeRepo()
    session = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()
    monkeypatch.setattr(evidence_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(
        evidence_tasks,
        "Repositories",
        MagicMock(return_value=SimpleNamespace(result_evidence=repo)),
    )
    store = SimpleNamespace(storage_name="local")

    summary = await evidence_tasks.run_gc(
        apply=False,
        older_than_days=7,
        stores=[store],
        backend="local",
    )

    assert summary["deleted"] == 0
    assert len(repo.calls) == 1
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()
    session.close.assert_awaited_once()


async def test_run_gc_rolls_back_and_closes_on_failure(monkeypatch):
    repo = _FakeRepo(fail=True)
    session = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()
    monkeypatch.setattr(evidence_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(
        evidence_tasks,
        "Repositories",
        MagicMock(return_value=SimpleNamespace(result_evidence=repo)),
    )
    with pytest.raises(RuntimeError):
        await evidence_tasks.run_gc(
            apply=False,
            older_than_days=7,
            stores=[SimpleNamespace(storage_name="local")],
        )
    session.commit.assert_not_awaited()
    session.rollback.assert_awaited_once()
    session.close.assert_awaited_once()


async def test_run_gc_rejects_invalid_arguments():
    repo = _FakeRepo()
    for kwargs in (
        {"older_than_days": -1},
        {"older_than_days": 1, "batch_size": 0},
        {"older_than_days": 1, "limit": 0},
    ):
        with pytest.raises(ValueError):
            await evidence_tasks.run_gc(apply=False, stores=[], repo=repo, **kwargs)


def test_resolve_stores_backend_selection(monkeypatch, tmp_path):
    monkeypatch.setenv("IPPBX_EVIDENCE_DIR", str(tmp_path / "ev"))
    for name in (
        "IPPBX_EVIDENCE_S3_ENDPOINT",
        "IPPBX_EVIDENCE_S3_BUCKET",
        "IPPBX_EVIDENCE_S3_ACCESS_KEY",
        "IPPBX_EVIDENCE_S3_SECRET_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    stores, skipped = evidence_tasks.resolve_stores("local")
    assert len(stores) == 1
    assert isinstance(stores[0], LocalEvidenceStore)
    assert skipped == []

    stores, skipped = evidence_tasks.resolve_stores("all")
    assert len(stores) == 1
    assert skipped == ["s3"]

    with pytest.raises(ConfigurationError):
        evidence_tasks.resolve_stores("s3")
    with pytest.raises(ValueError):
        evidence_tasks.resolve_stores("ftp")


def test_run_gc_from_env_disabled_by_default_does_not_run():
    def boom(coro):
        coro.close()
        raise AssertionError("disabled GC must not execute")

    original = evidence_tasks._run_async
    evidence_tasks._run_async = boom
    try:
        result = evidence_tasks.run_gc_from_env({})
    finally:
        evidence_tasks._run_async = original
    assert result == {"status": "disabled", "enabled": False, "dry_run": True}


def test_run_gc_from_env_dry_run_default_and_apply_override(monkeypatch):
    calls = []

    async def fake_run_gc(**kwargs):
        calls.append(kwargs)
        return {"dry_run": not kwargs["apply"], "deleted": 0, "would_delete": 3}

    monkeypatch.setattr(evidence_tasks, "run_gc", fake_run_gc)
    monkeypatch.setattr(evidence_tasks, "_run_async", lambda coro: asyncio.run(coro))

    dry = evidence_tasks.run_gc_from_env({"IPPBX_EVIDENCE_GC_ENABLED": "true"})
    assert dry["status"] == "ok"
    assert dry["dry_run"] is True
    assert calls[-1]["apply"] is False
    assert calls[-1]["older_than_days"] == 7.0
    assert calls[-1]["batch_size"] == 500
    assert calls[-1]["limit"] is None
    assert calls[-1]["backend"] == "all"

    applied = evidence_tasks.run_gc_from_env(
        {
            "IPPBX_EVIDENCE_GC_ENABLED": "1",
            "IPPBX_EVIDENCE_GC_DRY_RUN": "false",
            "IPPBX_EVIDENCE_GC_OLDER_THAN_DAYS": "3",
            "IPPBX_EVIDENCE_GC_LIMIT": "4",
            "IPPBX_EVIDENCE_GC_BACKEND": "local",
        }
    )
    assert applied["status"] == "ok"
    assert applied["dry_run"] is False
    assert calls[-1]["apply"] is True
    assert calls[-1]["older_than_days"] == 3.0
    assert calls[-1]["limit"] == 4
    assert calls[-1]["backend"] == "local"


def test_run_gc_from_env_swallows_config_and_runtime_errors(monkeypatch):
    invalid = evidence_tasks.run_gc_from_env({"IPPBX_EVIDENCE_GC_ENABLED": "true", "IPPBX_EVIDENCE_GC_LIMIT": "0"})
    assert invalid["status"] == "error"
    assert "IPPBX_EVIDENCE_GC_LIMIT" in invalid["error"]

    async def boom(**kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(evidence_tasks, "run_gc", boom)
    monkeypatch.setattr(evidence_tasks, "_run_async", lambda coro: asyncio.run(coro))
    failed = evidence_tasks.run_gc_from_env({"IPPBX_EVIDENCE_GC_ENABLED": "true"})
    assert failed["status"] == "error"
    assert failed["error_type"] == "RuntimeError"


def test_celery_beat_schedule_and_task_registration():
    entry = celery_app.conf.beat_schedule["evidence-gc"]
    assert entry["task"] == "app.workers.evidence_tasks.gc_evidence_objects"
    assert entry["schedule"] > 0
    assert evidence_tasks.gc_evidence_objects.name == entry["task"]
    assert "app.workers.evidence_tasks" in list(celery_app.conf.include or [])
    assert callable(evidence_tasks.gc_evidence_objects)


def test_celery_visibility_timeout_covers_long_execution_batches():
    # 全量 ACTIVE 批次可达 90+ 分钟；可见性超时低于任务时长会被 Redis 重复投递。
    timeout = celery_app.conf.broker_transport_options["visibility_timeout"]
    assert timeout >= 7200
