"""ResultEvidenceRepository R-06 写入/读取/回填单元测试（SQLite 内存库，无真实 DB）。"""

from __future__ import annotations

import ast
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.result_evidence import ResultEvidence
from app.repositories.result_evidence_repo import (
    ResultEvidenceRepository,
    _canonical_json_bytes,
)
from app.services.evidence_store import (
    EvidenceCorruptError,
    EvidenceNotFoundError,
    EvidenceTooLargeError,
    LocalEvidenceStore,
    StoredEvidence,
)

pytestmark = pytest.mark.unit


class _AsyncSessionAdapter:
    """把同步 Session 的少量方法包装成异步接口，仅供仓库测试。"""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)

    def add(self, instance):
        self._session.add(instance)


@pytest.fixture
def session_and_repo(tmp_path):
    engine = create_engine("sqlite:///:memory:")
    ResultEvidence.__table__.create(engine)
    session = Session(engine)
    repo = ResultEvidenceRepository(_AsyncSessionAdapter(session))
    try:
        yield session, repo
    finally:
        session.close()
        engine.dispose()


def _common(**overrides):
    kwargs = dict(
        execution_id=10,
        test_case_id=20,
        result_id=None,
        assertion_id="call_state",
        assertion_type="sip_signal",
        status="pass",
        source="verifier",
        step_index=1,
    )
    kwargs.update(overrides)
    return kwargs


# ---------------------------------------------------------------------------
# record / store_payload
# ---------------------------------------------------------------------------

async def test_record_small_payload_inline_fills_metadata(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    payload = {"signal": "200", "detail": "OK"}

    row = await repo.record(payload=payload, store=store, **_common())

    assert row.id is not None
    assert row.storage == "inline"
    assert row.payload == payload
    assert row.uri is None
    assert row.mime_type == "application/json"
    expected = _canonical_json_bytes(payload)
    assert row.sha256 == hashlib.sha256(expected).hexdigest()
    assert row.digest == row.sha256
    assert row.size_bytes == len(expected)
    # inline 不写本地对象
    assert not (tmp_path / row.sha256[:2]).exists()


async def test_record_store_payload_alias(session_and_repo):
    _session, repo = session_and_repo
    row = await repo.store_payload(payload={"a": 1}, **_common())
    assert row.storage == "inline"
    assert row.sha256


async def test_record_large_payload_offloads_to_local_store(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    payload = {"blob": "x" * 9000}

    row = await repo.record(payload=payload, store=store, **_common())

    assert row.storage == "local"
    assert row.payload is None
    assert row.uri == f"{row.sha256[:2]}/{row.sha256}"
    assert row.sha256 == hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
    assert row.size_bytes == len(_canonical_json_bytes(payload))
    assert row.mime_type == "application/json"
    assert store.get(row.uri) == _canonical_json_bytes(payload)


async def test_record_explicit_local_small_payload(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    row = await repo.record(
        payload={"a": 1}, store=store, storage="local", mime_type="application/json", **_common()
    )
    assert row.storage == "local"
    assert row.payload is None
    assert row.uri is not None


async def test_record_large_without_store_rejected(session_and_repo):
    _session, repo = session_and_repo
    with pytest.raises(ValueError):
        await repo.record(payload={"blob": "x" * 9000}, **_common())


async def test_record_storage_override_threshold(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    row = await repo.record(
        payload={"a": 1}, store=store, inline_max_bytes=2, **_common()
    )
    assert row.storage == "local"


# ---------------------------------------------------------------------------
# read_bytes / get_content
# ---------------------------------------------------------------------------

async def test_read_bytes_inline_and_get_content(session_and_repo):
    _session, repo = session_and_repo
    payload = {"k": "值"}
    row = await repo.record(payload=payload, **_common())
    expected = _canonical_json_bytes(payload)

    assert repo.read_bytes(row) == expected
    assert await repo.get_content(row.id) == expected
    assert await repo.get_content(99999) is None


async def test_read_bytes_inline_corrupt_metadata_raises(session_and_repo):
    _session, repo = session_and_repo
    row = await repo.record(payload={"a": 1}, **_common())
    row.sha256 = "0" * 64
    with pytest.raises(ValueError):
        repo.read_bytes(row)
    row.sha256 = None
    row.payload = None
    with pytest.raises(ValueError):
        repo.read_bytes(row)


async def test_read_bytes_local_roundtrip_and_errors(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    payload = {"blob": "y" * 9000}
    row = await repo.record(payload=payload, store=store, **_common())

    assert repo.read_bytes(row, store) == _canonical_json_bytes(payload)
    assert await repo.get_content(row.id, store) == _canonical_json_bytes(payload)

    # sha 元数据不匹配
    original_sha = row.sha256
    row.sha256 = "0" * 64
    with pytest.raises(ValueError):
        repo.read_bytes(row, store)
    row.sha256 = original_sha

    # 文件缺失
    target = tmp_path / row.uri
    target.unlink()
    with pytest.raises(EvidenceNotFoundError):
        repo.read_bytes(row, store)

    # 文件篡改
    target.write_bytes(b"corrupt")
    with pytest.raises(EvidenceCorruptError):
        repo.read_bytes(row, store)

    # 未提供 store
    with pytest.raises(ValueError):
        repo.read_bytes(row)


# ---------------------------------------------------------------------------
# backfill_metadata
# ---------------------------------------------------------------------------

async def test_backfill_dry_run_does_not_mutate_or_write(session_and_repo, tmp_path):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    row = await repo.create(payload={"blob": "z" * 9000}, **_common())
    assert row.sha256 is None

    summary = await repo.backfill_metadata(store, dry_run=True, offload=True, inline_max_bytes=100)

    assert summary["dry_run"] is True
    assert summary["scanned"] == 1
    assert summary["would_update"] == 1
    assert summary["would_offload"] == 1
    assert summary["updated"] == 0
    assert summary["offloaded"] == 0
    assert summary["offload_bytes"] > 9000
    assert row.storage == "inline"
    assert row.payload is not None
    assert row.sha256 is None
    assert list(tmp_path.rglob("*")) == []


async def test_backfill_apply_fills_metadata_keeping_payload_and_is_idempotent(session_and_repo):
    session, repo = session_and_repo
    payload = {"a": 1, "b": "中文"}
    row = await repo.create(payload=payload, **_common())
    expected = _canonical_json_bytes(payload)
    digest = hashlib.sha256(expected).hexdigest()

    summary = await repo.backfill_metadata(None, dry_run=False, offload=False)
    assert summary["updated"] == 1
    assert summary["errors"] == 0

    session.expire_all()
    refreshed = session.execute(select(ResultEvidence).where(ResultEvidence.id == row.id)).scalar_one()
    assert refreshed.payload == payload
    assert refreshed.sha256 == digest
    assert refreshed.size_bytes == len(expected)
    assert refreshed.digest == digest
    assert refreshed.mime_type == "application/json"
    assert refreshed.storage == "inline"

    again = await repo.backfill_metadata(None, dry_run=False, offload=False)
    assert again["updated"] == 0
    assert again["skipped"] == 1


async def test_backfill_offload_moves_large_payload_and_clears_inline(session_and_repo, tmp_path):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    payload = {"blob": "w" * 5000}
    row = await repo.create(payload=payload, **_common())
    expected = _canonical_json_bytes(payload)

    summary = await repo.backfill_metadata(
        store, dry_run=False, offload=True, inline_max_bytes=100
    )
    assert summary["updated"] == 1
    assert summary["offloaded"] == 1
    assert summary["errors"] == 0

    session.expire_all()
    refreshed = session.execute(select(ResultEvidence).where(ResultEvidence.id == row.id)).scalar_one()
    assert refreshed.storage == "local"
    assert refreshed.payload is None
    assert refreshed.uri == f"{refreshed.sha256[:2]}/{refreshed.sha256}"
    assert refreshed.sha256 == hashlib.sha256(expected).hexdigest()
    assert store.get(refreshed.uri) == expected
    assert repo.read_bytes(refreshed, store) == expected

    again = await repo.backfill_metadata(
        store, dry_run=False, offload=True, inline_max_bytes=100
    )
    assert again["updated"] == 0
    assert again["skipped"] == 1


async def test_backfill_offload_keeps_small_payload_inline(session_and_repo, tmp_path):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    row = await repo.create(payload={"a": 1}, **_common())

    summary = await repo.backfill_metadata(
        store, dry_run=False, offload=True, inline_max_bytes=8192
    )
    assert summary["updated"] == 1
    assert summary["offloaded"] == 0

    session.expire_all()
    refreshed = session.execute(select(ResultEvidence).where(ResultEvidence.id == row.id)).scalar_one()
    assert refreshed.storage == "inline"
    assert refreshed.payload == {"a": 1}
    assert refreshed.sha256 is not None


async def test_backfill_skips_missing_payload_and_honors_limit_cursor(session_and_repo):
    session, repo = session_and_repo
    empty = await repo.create(payload=None, **_common(assertion_id="empty"))
    first = await repo.create(payload={"n": 1}, **_common(assertion_id="a"))
    second = await repo.create(payload={"n": 2}, **_common(assertion_id="b"))

    summary = await repo.backfill_metadata(None, dry_run=True)
    assert summary["scanned"] == 3
    assert summary["missing_payload"] == 1
    assert summary["would_update"] == 2

    limited = await repo.backfill_metadata(
        None, dry_run=True, limit=1, after_id=empty.id
    )
    assert limited["scanned"] == 1
    cursor_summary = await repo.backfill_metadata(
        None, dry_run=True, after_id=first.id
    )
    assert cursor_summary["scanned"] == 1
    assert second.id > first.id


async def test_backfill_records_error_when_offload_store_missing(session_and_repo):
    session, repo = session_and_repo
    await repo.create(payload={"blob": "q" * 5000}, **_common())

    summary = await repo.backfill_metadata(
        None, dry_run=False, offload=True, inline_max_bytes=100
    )
    assert summary["errors"] == 1
    assert summary["updated"] == 0
    assert "EvidenceStore" in summary["error_details"][0]


# ---------------------------------------------------------------------------
# S3 storage 支持（鸭子类型 store）
# ---------------------------------------------------------------------------

class _FakeS3Store:
    storage_name = "s3"

    def __init__(self):
        self.objects = {}

    def put(self, key, data, *, mime_type="application/json"):
        digest = hashlib.sha256(data).hexdigest()
        uri = f"s3://bucket/evidence/{digest[:2]}/{digest}"
        self.objects[uri] = bytes(data)
        return StoredEvidence(uri=uri, sha256=digest, size_bytes=len(data))

    def get(self, uri):
        return self.objects[uri]


async def test_record_and_read_bytes_with_s3_store(session_and_repo):
    _session, repo = session_and_repo
    store = _FakeS3Store()
    payload = {"blob": "s" * 9000}
    row = await repo.record(payload=payload, store=store, storage="s3", **_common())

    assert row.storage == "s3"
    assert row.uri.startswith("s3://bucket/evidence/")
    assert row.payload is None
    assert row.sha256 == hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
    assert repo.read_bytes(row, store) == _canonical_json_bytes(payload)
    assert await repo.get_content(row.id, store) == _canonical_json_bytes(payload)

    row.sha256 = "0" * 64
    with pytest.raises(ValueError):
        repo.read_bytes(row, store)


# ---------------------------------------------------------------------------
# GC：mark-and-sweep 引用保护 / 保留期 / dry-run / 幂等
# ---------------------------------------------------------------------------

def _write_local_object(store: LocalEvidenceStore, payload: bytes, mtime: datetime) -> str:
    stored = store.put("k", payload)
    path = store.base_dir / stored.uri
    ts = mtime.timestamp()
    os.utime(path, (ts, ts))
    return stored.uri


async def test_list_storage_references_returns_uri_rows(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    local_store = LocalEvidenceStore(tmp_path)
    local_row = await repo.record(
        payload={"blob": "l" * 9000}, store=local_store, storage="local", **_common(assertion_id="a")
    )
    s3_store = _FakeS3Store()
    s3_row = await repo.record(
        payload={"blob": "s" * 9000}, store=s3_store, storage="s3", **_common(assertion_id="b")
    )
    await repo.record(payload={"small": 1}, **_common(assertion_id="c"))

    refs = await repo.list_storage_references()
    assert ("local", local_row.uri) in refs
    assert ("s3", s3_row.uri) in refs
    assert len(refs) == 2


async def test_gc_orphan_objects_dry_run_protects_referenced_and_recent(
    session_and_repo, tmp_path
):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    old = datetime(2026, 11, 1, 0, 0, 0, tzinfo=timezone.utc)
    recent = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)

    # 被引用对象（很旧）绝不删除
    referenced = await repo.record(
        payload={"blob": "r" * 9000}, store=store, storage="local", **_common(assertion_id="ref")
    )
    os.utime(
        tmp_path / referenced.uri,
        (old.timestamp(), old.timestamp()),
    )
    orphan_old_uri = _write_local_object(store, b'{"orphan":1}', old)
    recent_uri = _write_local_object(store, b'{"orphan":2}', recent)

    summary = await repo.gc_orphan_objects(
        store, apply=False, older_than_days=30, now=now
    )
    assert summary["dry_run"] is True
    assert summary["backend"] == "local"
    assert summary["scanned"] == 3
    assert summary["references"] == 1
    assert summary["referenced_objects"] == 1
    assert summary["orphans"] == 2
    assert summary["recent"] == 1
    assert summary["eligible"] == 1
    assert summary["would_delete"] == 1
    assert summary["would_delete_uris"] == [orphan_old_uri]
    assert summary["deleted"] == 0
    assert summary["deleted_uris"] == []
    assert summary["failed"] == 0
    # dry-run 不产生任何文件删除
    assert (tmp_path / referenced.uri).is_file()
    assert (tmp_path / orphan_old_uri).is_file()
    assert (tmp_path / recent_uri).is_file()


async def test_gc_orphan_objects_apply_deletes_only_old_orphans_and_is_idempotent(
    session_and_repo, tmp_path
):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    old = datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc)
    recent = datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc)

    referenced = await repo.record(
        payload={"blob": "r" * 9000}, store=store, storage="local", **_common(assertion_id="ref")
    )
    os.utime(tmp_path / referenced.uri, (old.timestamp(), old.timestamp()))
    orphan_a = _write_local_object(store, b'{"orphan":"a"}', old)
    orphan_b = _write_local_object(store, b'{"orphan":"b"}', old)
    recent_uri = _write_local_object(store, b'{"recent":1}', recent)

    summary = await repo.gc_orphan_objects(
        store, apply=True, older_than_days=30, batch_size=1, now=now
    )
    assert summary["dry_run"] is False
    assert summary["deleted"] == 2
    assert sorted(summary["deleted_uris"]) == sorted([orphan_a, orphan_b])
    assert summary["would_delete"] == 0
    assert summary["failed"] == 0
    assert (tmp_path / referenced.uri).is_file()
    assert (tmp_path / recent_uri).is_file()
    assert not (tmp_path / orphan_a).exists()
    assert not (tmp_path / orphan_b).exists()

    again = await repo.gc_orphan_objects(store, apply=True, older_than_days=30, now=now)
    assert again["deleted"] == 0
    assert again["referenced_objects"] == 1
    assert again["recent"] == 1
    assert again["eligible"] == 0


async def test_gc_older_than_zero_and_limit_and_unknown_age(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    old = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
    first = _write_local_object(store, b'{"n":1}', old)
    second = _write_local_object(store, b'{"n":2}', old)
    third = _write_local_object(store, b'{"n":3}', old)

    limited = await repo.gc_orphan_objects(
        store, apply=True, older_than_days=0, limit=2, now=now
    )
    assert limited["eligible"] == 3
    assert limited["limit_skipped"] == 1
    assert limited["deleted"] == 2
    assert len(limited["deleted_uris"]) == 2
    remaining = [uri for uri in (first, second, third) if (tmp_path / uri).exists()]
    assert len(remaining) == 1

    rest = await repo.gc_orphan_objects(store, apply=True, older_than_days=0, now=now)
    assert rest["deleted"] == 1
    assert rest["deleted_uris"] == remaining

    # 无 last_modified 的未知年龄对象保守跳过
    class UnknownAgeStore:
        storage_name = "memory"

        def list_objects(self):
            return [SimpleNamespace(uri="aa/" + "ab" + "0" * 62, last_modified=None)]

        def delete(self, uri):
            raise AssertionError("unknown age must not be deleted")

    skipped = await repo.gc_orphan_objects(
        UnknownAgeStore(), apply=True, older_than_days=0, now=now
    )
    assert skipped["deleted"] == 0
    assert skipped["unknown_age"] == 1
    assert skipped["eligible"] == 0


async def test_gc_reports_per_object_delete_failure_and_continues(session_and_repo):
    _session, repo = session_and_repo
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    old = datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc)
    good = SimpleNamespace(uri="aa/" + "aa" + "0" * 62, last_modified=old)
    bad = SimpleNamespace(uri="bb/" + "bb" + "0" * 62, last_modified=old)
    deleted = []

    class FlakyStore:
        storage_name = "local"

        def list_objects(self):
            return [good, bad]

        def delete(self, uri):
            if uri == bad.uri:
                raise RuntimeError("permission denied")
            deleted.append(uri)

    summary = await repo.gc_orphan_objects(FlakyStore(), apply=True, older_than_days=0, now=now)
    assert deleted == [good.uri]
    assert summary["deleted"] == 1
    assert summary["failed"] == 1
    assert "permission denied" in summary["errors"][0]


async def test_gc_rejects_invalid_arguments(session_and_repo):
    _session, repo = session_and_repo
    store = LocalEvidenceStore()
    with pytest.raises(ValueError):
        await repo.gc_orphan_objects(store, older_than_days=-1)
    with pytest.raises(ValueError):
        await repo.gc_orphan_objects(store, batch_size=0)
    with pytest.raises(ValueError):
        await repo.gc_orphan_objects(store, limit=0)


# ---------------------------------------------------------------------------
# 模型 / 迁移静态一致性
# ---------------------------------------------------------------------------

def test_model_has_storage_metadata_columns_with_comments():
    table = ResultEvidence.__table__
    expected = {
        "storage": (16, True),
        "uri": (500, True),
        "sha256": (64, True),
        "size_bytes": (None, True),
        "mime_type": (100, True),
    }
    for name, (max_length, nullable) in expected.items():
        col = table.c[name]
        assert col.nullable is nullable
        assert col.comment
        if max_length is not None:
            assert col.type.length == max_length
    assert table.c["storage"].server_default is not None
    assert table.c["storage"].server_default.arg == "inline"


def _find_migration_for_parent(parent_revision: str) -> Path:
    versions = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    for path in versions.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
                value = node.value
            else:
                continue
            if (
                "down_revision" in names
                and isinstance(value, ast.Constant)
                and value.value == parent_revision
            ):
                return path
    raise AssertionError(f"找不到 down_revision={parent_revision} 的迁移")


def test_migration_adds_and_drops_columns_matching_model():
    path = _find_migration_for_parent("d0e1f2a3c4b5")
    source = path.read_text(encoding="utf-8")
    assert 'revision: str = "e1f2a3b4c5d6"' in source
    for column in ("storage", "uri", "sha256", "size_bytes", "mime_type"):
        assert f'"{column}"' in source
    # 模型列注释必须与迁移完全一致
    table = ResultEvidence.__table__
    for node in ast.parse(source).body:
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "Column":
            if node.args and isinstance(node.args[0], ast.Constant):
                name = node.args[0].value
                if name in table.c:
                    for kw in node.keywords:
                        if kw.arg == "comment" and isinstance(kw.value, ast.Constant):
                            assert table.c[name].comment == kw.value.value


# ---------------------------------------------------------------------------
# 流式写入 / record_stored
# ---------------------------------------------------------------------------

async def test_record_stored_from_put_stream_persists_metadata(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    data = b"raw-stream-bytes"
    stored = store.put_stream("k", [b"raw-", b"stream-bytes"], mime_type="image/png")

    row = await repo.record_stored(
        stored=stored,
        storage="local",
        mime_type="image/png",
        **_common(assertion_type="web"),
    )

    assert row.storage == "local"
    assert row.uri == stored.uri
    assert row.sha256 == stored.sha256 == hashlib.sha256(data).hexdigest()
    assert row.digest == row.sha256
    assert row.size_bytes == len(data)
    assert row.mime_type == "image/png"
    assert row.payload is None
    assert repo.read_bytes(row, store) == data
    assert await repo.get_content(row.id, store) == data


async def test_record_stream_writes_store_and_row(session_and_repo, tmp_path):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    data = b"streamed-payload"
    row = await repo.record_stream(
        chunks=[b"streamed", b"-payload"],
        store=store,
        mime_type="text/plain",
        **_common(assertion_type="web"),
    )
    assert row.storage == "local"
    assert row.sha256 == hashlib.sha256(data).hexdigest()
    assert row.size_bytes == len(data)
    assert row.mime_type == "text/plain"
    assert row.payload is None
    assert store.get(row.uri) == data
    assert await repo.get_content(row.id, store) == data


async def test_record_stream_limit_and_missing_store_rejected_without_row(session_and_repo, tmp_path):
    session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    with pytest.raises(EvidenceTooLargeError):
        await repo.record_stream(
            chunks=[b"abcdef"],
            store=store,
            max_bytes=4,
            **_common(assertion_type="web"),
        )
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    with pytest.raises(ValueError):
        await repo.record_stream(chunks=[b"x"], store=object(), **_common())
    with pytest.raises(ValueError):
        await repo.record_stream(chunks=[b"x"], store=store, storage="inline", **_common())
    assert session.query(ResultEvidence).count() == 0


async def test_record_stored_validates_invariants(session_and_repo):
    _session, repo = session_and_repo
    sha = "a" * 64
    good = StoredEvidence(uri=f"aa/{sha}", sha256=sha, size_bytes=3)
    kwargs = dict(
        storage="local",
        execution_id=10,
        test_case_id=20,
        assertion_id="a",
        assertion_type="web",
        status="pass",
    )
    for stored, storage in (
        (SimpleNamespace(uri="", sha256=sha, size_bytes=3), "local"),
        (SimpleNamespace(uri=f"aa/{sha}", sha256="bad", size_bytes=3), "local"),
        (SimpleNamespace(uri=f"aa/{sha}", sha256=sha, size_bytes=-1), "local"),
        (SimpleNamespace(uri="aa/" + "b" * 64, sha256=sha, size_bytes=3), "local"),
        (good, "inline"),
    ):
        with pytest.raises(ValueError):
            await repo.record_stored(stored=stored, **{**kwargs, "storage": storage})
