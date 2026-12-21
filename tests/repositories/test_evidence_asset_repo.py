"""EvidenceAssetRepository / EvidenceAsset 模型与迁移单元测试（SQLite 内存库）。"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.evidence_asset import ASSET_KINDS, EvidenceAsset
from app.models.test_result import ResultStatus, TestResult
from app.models.pbx_log import UgLogSession
from app.repositories.evidence_asset_repo import EvidenceAssetRepository
from app.services.evidence_store import InMemoryEvidenceStore, LocalEvidenceStore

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

    async def delete(self, instance):
        self._session.delete(instance)


@pytest.fixture
def session_and_repo():
    engine = create_engine("sqlite:///:memory:")
    TestResult.__table__.create(engine)
    UgLogSession.__table__.create(engine)
    EvidenceAsset.__table__.create(engine)
    session = Session(engine)
    repo = EvidenceAssetRepository(_AsyncSessionAdapter(session))
    try:
        yield session, repo
    finally:
        session.close()
        engine.dispose()


def _asset(**overrides):
    kwargs = dict(
        execution_id=10,
        kind="screenshot",
        result_id=None,
        test_case_id=20,
    )
    kwargs.update(overrides)
    return kwargs


# ---------------------------------------------------------------------------
# 模型 / 迁移静态一致性
# ---------------------------------------------------------------------------

def test_model_columns_comments_and_indexes():
    table = EvidenceAsset.__table__
    expected_columns = {
        "id",
        "execution_id",
        "result_id",
        "test_case_id",
        "kind",
        "storage",
        "uri",
        "sha256",
        "size_bytes",
        "mime_type",
        "original_path",
        "created_at",
        "updated_at",
    }
    assert set(table.c.keys()) == expected_columns
    assert table.c["kind"].nullable is False
    assert table.c["kind"].type.length == 32
    assert table.c["storage"].nullable is False
    assert table.c["storage"].type.length == 16
    assert table.c["storage"].server_default is not None
    assert table.c["storage"].server_default.arg == "local"
    for name, length in (("uri", 500), ("sha256", 64), ("mime_type", 100), ("original_path", 500)):
        col = table.c[name]
        assert col.nullable is True
        assert col.type.length == length
    for col in table.c:
        if col.name not in ("id", "created_at", "updated_at"):
            assert col.comment, f"缺少列注释: {col.name}"
    fk = list(table.c["result_id"].foreign_keys)
    assert len(fk) == 1
    assert fk[0].target_fullname == "test_results.id"
    assert fk[0].ondelete == "SET NULL"

    declared = {idx.name: tuple(c.name for c in idx.columns) for idx in table.indexes}
    assert declared == {
        "ix_evidence_assets_execution_id": ("execution_id",),
        "ix_evidence_assets_result_id": ("result_id",),
        "ix_evidence_assets_test_case_id": ("test_case_id",),
        "ix_evidence_assets_kind": ("kind",),
        "ix_evidence_assets_sha256": ("sha256",),
    }
    assert ASSET_KINDS == ("screenshot", "pcap", "pbx_log_archive", "sipp_log", "other")


def _load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "f3c4d5e6a7b8_add_evidence_assets.py"
    )
    assert path.is_file()
    spec = importlib.util.spec_from_file_location("evidence_assets_migration", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_and_upgrade_downgrade(monkeypatch):
    migration = _load_migration()
    assert migration.revision == "f3c4d5e6a7b8"
    assert migration.down_revision == "e1f2a3b4c5d6"

    op = MagicMock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()

    assert op.create_table.call_count == 1
    table_name = op.create_table.call_args.args[0]
    assert table_name == "evidence_assets"
    columns = {
        item.name: item
        for item in op.create_table.call_args.args
        if item.__class__.__name__ == "Column"
    }
    assert set(columns) == set(EvidenceAsset.__table__.c.keys())
    model_table = EvidenceAsset.__table__
    for name, column in columns.items():
        assert column.comment == model_table.c[name].comment
    assert columns["storage"].server_default.arg == "local"
    assert columns["storage"].nullable is False
    assert columns["kind"].nullable is False
    assert columns["uri"].nullable is True
    index_calls = [call.args for call in op.create_index.call_args_list]
    assert {args[0] for args in index_calls} == {
        "ix_evidence_assets_execution_id",
        "ix_evidence_assets_result_id",
        "ix_evidence_assets_test_case_id",
        "ix_evidence_assets_kind",
        "ix_evidence_assets_sha256",
    }
    assert all(args[1] == "evidence_assets" for args in index_calls)

    op.reset_mock()
    migration.downgrade()
    dropped_indexes = [call.args[0] for call in op.drop_index.call_args_list]
    assert dropped_indexes == [
        "ix_evidence_assets_sha256",
        "ix_evidence_assets_kind",
        "ix_evidence_assets_test_case_id",
        "ix_evidence_assets_result_id",
        "ix_evidence_assets_execution_id",
    ]
    op.drop_table.assert_called_once_with("evidence_assets")


def test_single_alembic_head_for_evidence_assets_chain():
    versions = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    revisions: set[str] = set()
    parents: set[str] = set()
    for path in versions.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        revision = parent = None
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name = node.target.id
                value = node.value
            elif isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                name = names[0] if len(names) == 1 else None
                value = node.value
            else:
                continue
            if name == "revision" and isinstance(value, ast.Constant):
                revision = value.value
            elif name == "down_revision" and isinstance(value, ast.Constant):
                parent = value.value
        if revision:
            revisions.add(revision)
            if parent:
                parents.add(parent)
    heads = revisions - parents
    assert heads == {"f3c4d5e6a7b8"}


# ---------------------------------------------------------------------------
# record / 查询 / 删除
# ---------------------------------------------------------------------------

async def test_record_bytes_writes_store_and_metadata(session_and_repo, tmp_path):
    _session, repo = session_and_repo
    store = LocalEvidenceStore(tmp_path)
    data = b"\x89PNG\r\n\x1a\nfake"

    row = await repo.record(data=data, store=store, **_asset())

    expected_sha = hashlib.sha256(data).hexdigest()
    assert row.id is not None
    assert row.execution_id == 10
    assert row.kind == "screenshot"
    assert row.test_case_id == 20
    assert row.result_id is None
    assert row.storage == "local"
    assert row.uri == f"{expected_sha[:2]}/{expected_sha}"
    assert row.sha256 == expected_sha
    assert row.size_bytes == len(data)
    assert row.mime_type == "image/png"
    assert store.get(row.uri) == data


async def test_record_explicit_metadata_and_validation(session_and_repo):
    _session, repo = session_and_repo
    data = b"pcap-bytes"
    sha = hashlib.sha256(data).hexdigest()
    store = InMemoryEvidenceStore()
    stored = store.put("k", data, mime_type="application/vnd.tcpdump.pcap")

    row = await repo.record(
        uri=stored.uri,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        store=store,
        storage="local",
        **_asset(kind="pcap", result_id=3),
    )
    assert row.kind == "pcap"
    assert row.uri == stored.uri
    assert row.sha256 == sha
    assert row.mime_type == "application/vnd.tcpdump.pcap"
    assert row.result_id == 3

    with pytest.raises(ValueError):
        await repo.record(uri=stored.uri, sha256=stored.sha256, size_bytes=1, store=store, **_asset(kind="unknown"))
    with pytest.raises(ValueError):
        await repo.record(uri=stored.uri, sha256=stored.sha256, size_bytes=1, storage="inline", **_asset())
    with pytest.raises(ValueError):
        await repo.record(uri=stored.uri, sha256="0" * 64, size_bytes=1, **_asset())
    with pytest.raises(ValueError):
        await repo.record(uri=stored.uri, sha256="nothex", size_bytes=1, **_asset())
    with pytest.raises(ValueError):
        await repo.record(data=b"x", **_asset())  # 缺 store
    with pytest.raises(ValueError):
        await repo.record(data=b"x", store=store, sha256="0" * 64, **_asset())
    with pytest.raises(ValueError):
        await repo.record(data=b"x", store=store, storage="ftp", **_asset())
    with pytest.raises(ValueError):
        await repo.record(data=b"x", store=store, key="../evil", **_asset())


async def test_list_filters_count_duplicate_and_delete(session_and_repo):
    _session, repo = session_and_repo
    store = InMemoryEvidenceStore()
    first = await repo.record(data=b"same", store=store, **_asset(execution_id=10, kind="screenshot"))
    await repo.record(data=b"same", store=store, **_asset(execution_id=11, kind="screenshot"))
    await repo.record(data=b"other", store=store, **_asset(execution_id=10, kind="pcap"))

    listed = await repo.list_by_execution(10)
    assert [row.id for row in listed] == [first.id, first.id + 2]
    only_pcap = await repo.list_by_execution(10, kind="pcap")
    assert [row.kind for row in only_pcap] == ["pcap"]
    limited = await repo.list_by_execution(10, limit=1)
    assert len(limited) == 1
    assert [row.kind for row in await repo.list_by_kind("screenshot")] == ["screenshot", "screenshot"]

    by_sha = await repo.get_by_sha256(first.sha256)
    assert len(by_sha) == 2
    assert await repo.find_duplicate_sha(first.sha256, kind="screenshot", execution_id=10) is not None
    assert await repo.find_duplicate_sha(first.sha256, kind="screenshot", execution_id=99) is None
    assert await repo.count_by_kind("screenshot") == 2
    assert await repo.count_by_kind("screenshot", execution_id=10) == 1
    assert await repo.count_by_execution(10) == 2
    refs = await repo.list_storage_references()
    assert len(refs) == 3
    assert all(storage == "local" and uri for storage, uri in refs)

    assert await repo.delete_asset(first.id) is True
    assert await repo.delete_asset(first.id) is False
    assert await repo.count_by_kind("screenshot") == 1
    with pytest.raises(ValueError):
        await repo.list_by_execution(10, kind="bad")
    with pytest.raises(ValueError):
        await repo.count_by_kind("bad")
    with pytest.raises(ValueError):
        await repo.delete_asset(0)


# ---------------------------------------------------------------------------
# record_existing_file / 路径安全
# ---------------------------------------------------------------------------

async def test_record_existing_file_dry_run_and_apply(tmp_path, session_and_repo):
    _session, repo = session_and_repo
    root = tmp_path / "shots"
    root.mkdir()
    target = root / "step1.png"
    payload = b"png-data" * 100
    target.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    store = LocalEvidenceStore(tmp_path / "store")

    preview = await repo.record_existing_file(
        target, "screenshot", execution_id=10, test_case_id=20, base_dir=root,
        store=store, dry_run=True,
    )
    assert preview["dry_run"] is True
    assert preview["would_record"] is True
    assert preview["sha256"] == sha
    assert preview["size_bytes"] == len(payload)
    assert preview["original_path"] == str(target)
    assert await repo.count_by_execution(10) == 0

    row = await repo.record_existing_file(
        "step1.png", "screenshot", execution_id=10, result_id=None, test_case_id=20,
        base_dir=root, store=store,
    )
    assert isinstance(row, EvidenceAsset)
    assert row.sha256 == sha
    assert row.uri == f"{sha[:2]}/{sha}"
    assert row.original_path == "step1.png"
    assert store.get(row.uri) == payload


async def test_record_existing_file_rejects_path_escape_and_missing(tmp_path, session_and_repo):
    _session, repo = session_and_repo
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"secret")
    (root / "inside.txt").write_text("ok", encoding="utf-8")
    link = root / "link.txt"
    link.symlink_to(outside)
    store = InMemoryEvidenceStore()

    for bad in ("../secret.txt", str(outside), "/etc/passwd", "link.txt"):
        with pytest.raises(ValueError):
            await repo.record_existing_file(
                bad, "other", execution_id=10, base_dir=root, store=store, dry_run=True
            )
    with pytest.raises(FileNotFoundError):
        await repo.record_existing_file(
            "missing.txt", "other", execution_id=10, base_dir=root, store=store, dry_run=True
        )
    with pytest.raises(ValueError):
        await repo.record_existing_file(
            "inside.txt", "badkind", execution_id=10, base_dir=root, store=store, dry_run=True
        )
    with pytest.raises(ValueError):
        await repo.record_existing_file(
            "inside.txt", "other", execution_id=10, base_dir=root, store=None
        )


# ---------------------------------------------------------------------------
# backfill_from_legacy
# ---------------------------------------------------------------------------

def _seed_legacy(session: Session, tmp_path: Path):
    shots = tmp_path / "shots"
    pbx_logs = tmp_path / "pbx"
    (pbx_logs / "evidence").mkdir(parents=True)
    shots.mkdir(parents=True)
    shot1 = shots / "a.png"
    shot1.write_bytes(b"shot-a")
    shot2 = shots / "b.png"
    shot2.write_bytes(b"shot-b")
    archive = pbx_logs / "evidence" / "s1.jsonl.gz"
    archive.write_bytes(b"gz-data")

    r1 = TestResult(
        execution_id=7,
        test_case_id=21,
        status=ResultStatus.PASSED,
        screenshot_path=str(shot1),
    )
    r2 = TestResult(
        execution_id=8,
        test_case_id=22,
        status=ResultStatus.FAILED,
        screenshot_path=str(shot2),
    )
    r3 = TestResult(
        execution_id=9,
        test_case_id=23,
        status=ResultStatus.PASSED,
        screenshot_path=str(tmp_path / "outside.png"),
    )
    r4 = TestResult(
        execution_id=10,
        test_case_id=24,
        status=ResultStatus.PASSED,
        screenshot_path=str(shots / "missing.png"),
    )
    session.add_all([r1, r2, r3, r4])
    session.flush()
    pbx_session = UgLogSession(
        session_key="sess1",
        execution_id=7,
        test_case_id=21,
        result_id=r1.id,
        status="finalized",
        source_mode="network",
        started_at=datetime.now(timezone.utc),
        archive_path="evidence/s1.jsonl.gz",
    )
    session.add(pbx_session)
    session.commit()
    return {"screenshot": shots, "pbx_log_archive": pbx_logs}, {
        "shot1": shot1,
        "shot2": shot2,
        "archive": archive,
        "r1": r1,
        "r2": r2,
        "pbx_session": pbx_session,
    }


async def test_backfill_dry_run_apply_idempotent_and_filters(tmp_path, session_and_repo):
    session, repo = session_and_repo
    roots, seeded = _seed_legacy(session, tmp_path)
    store = LocalEvidenceStore(tmp_path / "store")

    dry = await repo.backfill_from_legacy(store, dry_run=True, roots=roots)
    assert dry["dry_run"] is True
    assert dry["scanned"] == 5  # 4 screenshot rows (1 outside, 1 missing) + 1 pbx archive
    assert dry["would_record"] == 3
    assert dry["recorded"] == 0
    assert dry["missing"] == 1
    assert dry["errors"] == 1  # path escape outside root
    assert await repo.count_by_execution(7) == 0

    applied = await repo.backfill_from_legacy(store, dry_run=False, roots=roots)
    assert applied["recorded"] == 3
    assert applied["would_record"] == 0
    assert applied["missing"] == 1
    assert applied["errors"] == 1
    assert await repo.count_by_execution(7) == 2
    assert await repo.count_by_kind("screenshot") == 2
    assert await repo.count_by_kind("pbx_log_archive") == 1
    shot_sha = hashlib.sha256(seeded["shot1"].read_bytes()).hexdigest()
    asset = await repo.find_duplicate_sha(shot_sha, kind="screenshot", execution_id=7)
    assert asset is not None
    assert asset.original_path == str(seeded["shot1"])
    assert store.get(asset.uri) == seeded["shot1"].read_bytes()
    pbx_asset = await repo.find_duplicate_sha(
        hashlib.sha256(seeded["archive"].read_bytes()).hexdigest(),
        kind="pbx_log_archive",
        execution_id=7,
    )
    assert pbx_asset is not None
    assert pbx_asset.result_id == seeded["r1"].id

    again = await repo.backfill_from_legacy(store, dry_run=False, roots=roots)
    assert again["recorded"] == 0
    assert again["skipped"] == 3
    assert await repo.count_by_kind("screenshot") == 2

    limited = await repo.backfill_from_legacy(
        store, dry_run=True, roots=roots, kinds=["pbx_log_archive"], limit=1
    )
    assert limited["scanned"] == 1
    assert limited["skipped"] == 1

    shots_only = await repo.backfill_from_legacy(
        store, dry_run=True, roots=roots, kinds=["screenshot"]
    )
    assert shots_only["scanned"] == 4
    assert shots_only["skipped"] == 2
    assert shots_only["would_record"] == 0

    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(store, dry_run=True, roots=roots, kinds=["bogus"])
    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(None, dry_run=False, roots=roots)
    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(store, dry_run=True, roots=roots, limit=0)


async def test_backfill_supports_extra_items(tmp_path, session_and_repo):
    _session, repo = session_and_repo
    roots = {"pcap": tmp_path}
    pcap = tmp_path / "capture.pcap"
    pcap.write_bytes(b"pcap-data")
    store = InMemoryEvidenceStore()

    summary = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap"],
        roots=roots,
        extra_items=[
            {
                "kind": "pcap",
                "path": "capture.pcap",
                "execution_id": 5,
                "result_id": None,
                "test_case_id": 3,
            }
        ],
    )
    assert summary["recorded"] == 1
    row = await repo.find_duplicate_sha(
        hashlib.sha256(b"pcap-data").hexdigest(), kind="pcap", execution_id=5
    )
    assert row is not None
    assert row.mime_type == "application/vnd.tcpdump.pcap"
    assert row.original_path == "capture.pcap"


def _utc(year, month, day, hour, minute, second=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


async def test_backfill_discovery_off_by_default_ignores_local_files(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    pcap_root = tmp_path / "pcap"
    sipp_root = tmp_path / "sipp"
    pcap_root.mkdir()
    sipp_root.mkdir()
    (pcap_root / "capture_20261201_100000.pcap").write_bytes(b"pcap")
    (sipp_root / "sip_register_20261201_100000_messages.log").write_text(
        "msg", encoding="utf-8"
    )
    roots = {"pcap": pcap_root, "sipp_log": sipp_root}
    store = InMemoryEvidenceStore()

    summary = await repo.backfill_from_legacy(store, dry_run=True, roots=roots)
    assert summary["discover_local"] is False
    assert summary["discovered"] == 0
    assert summary["discovered_matched"] == 0
    assert summary["ambiguous"] == 0
    assert summary["unmatched"] == 0
    assert summary["discovered_by_kind"] == {}
    assert summary["scanned"] == 0
    assert summary["would_record"] == 0

    applied = await repo.backfill_from_legacy(store, dry_run=False, roots=roots)
    assert applied["recorded"] == 0
    assert await repo.count_by_execution(7) == 0


async def test_backfill_discover_local_pcap_sipp_filename_ts_apply_idempotent(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    pcap_root = tmp_path / "pcap"
    sipp_root = tmp_path / "sipp"
    outside = tmp_path / "outside"
    pcap_root.mkdir()
    sipp_root.mkdir()
    outside.mkdir()

    pcap = pcap_root / "capture_20261201_100000.pcap"
    pcap.write_bytes(b"pcap-data")
    pcapng = pcap_root / "capture_20261201_100001_123456.pcapng"
    pcapng.write_bytes(b"pcapng-data")
    messages = sipp_root / "sip_register_20261201_100002_messages.log"
    messages.write_text("messages", encoding="utf-8")
    stats = sipp_root / "sip_register_20261201_100002_stats.csv"
    stats.write_text("stats", encoding="utf-8")

    # 非白名单/竞态/目录/符号链接逃逸都必须被静默忽略。
    (pcap_root / "notes.txt").write_text("ignore", encoding="utf-8")
    (pcap_root / ".hidden_20261201_100000.pcap").write_bytes(b"hidden")
    (pcap_root / "dir_20261201_100000.pcap").mkdir()
    (sipp_root / "other.log").write_text("ignore", encoding="utf-8")
    (sipp_root / "random_20261201_100000_log.txt").write_text(
        "ignore", encoding="utf-8"
    )
    secret = outside / "secret_20261201_100000.pcap"
    secret.write_bytes(b"secret")
    (pcap_root / "escape_20261201_100000.pcap").symlink_to(secret)
    (sipp_root / "sip_escape_20261201_100000_messages.log").symlink_to(secret)
    (pcap_root / "linkdir").symlink_to(outside, target_is_directory=True)

    roots = {"pcap": pcap_root, "sipp_log": sipp_root}
    discovered = repo.discover_local_files(kinds=["pcap", "sipp_log"], roots=roots)
    assert {item["filename"] for item in discovered} == {
        "capture_20261201_100000.pcap",
        "capture_20261201_100001_123456.pcapng",
        "sip_register_20261201_100002_messages.log",
        "sip_register_20261201_100002_stats.csv",
    }
    assert all(item["timestamp_source"] == "filename" for item in discovered)
    assert all("\x00" not in item["path"] for item in discovered)
    assert discovered == sorted(discovered, key=lambda item: (item["kind"], item["path"]))

    windows = [
        (
            7,
            _utc(2026, 12, 1, 9, 59),
            _utc(2026, 12, 1, 10, 5),
        )
    ]
    store = LocalEvidenceStore(tmp_path / "store")

    dry = await repo.backfill_from_legacy(
        store,
        dry_run=True,
        kinds=["pcap", "sipp_log"],
        roots=roots,
        discover_local=True,
        execution_windows=windows,
    )
    assert dry["discover_local"] is True
    assert dry["discovered"] == 4
    assert dry["discovered_by_kind"] == {"pcap": 2, "sipp_log": 2}
    assert dry["discovered_matched"] == 4
    assert dry["ambiguous"] == 0
    assert dry["unmatched"] == 0
    assert dry["scanned"] == 4
    assert dry["would_record"] == 4
    assert dry["recorded"] == 0
    assert dry["errors"] == 0
    assert await repo.count_by_execution(7) == 0

    applied = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap", "sipp_log"],
        roots=roots,
        discover_local=True,
        execution_windows=[{"execution_id": 7, "start_time": "2026-12-01T09:59:00Z", "end_time": "2026-12-01T10:05:00Z"}],
    )
    assert applied["recorded"] == 4
    assert applied["would_record"] == 0
    assert await repo.count_by_execution(7) == 4
    assert await repo.count_by_kind("pcap") == 2
    assert await repo.count_by_kind("sipp_log") == 2
    pcap_asset = await repo.find_duplicate_sha(
        hashlib.sha256(b"pcap-data").hexdigest(), kind="pcap", execution_id=7
    )
    assert pcap_asset is not None
    assert pcap_asset.mime_type == "application/vnd.tcpdump.pcap"
    assert pcap_asset.original_path == str(pcap.resolve())
    assert store.get(pcap_asset.uri) == b"pcap-data"

    again = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap", "sipp_log"],
        roots=roots,
        discover_local=True,
        execution_windows=windows,
    )
    assert again["discovered"] == 4
    assert again["discovered_matched"] == 4
    assert again["recorded"] == 0
    assert again["skipped"] == 4
    assert await repo.count_by_execution(7) == 4


async def test_backfill_discover_local_mtime_fallback_and_since_filter(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    root = tmp_path / "pcap"
    root.mkdir()
    target = root / "no_timestamp.pcap"
    target.write_bytes(b"mtime-pcap")
    ts = _utc(2026, 12, 1, 10, 2)
    os.utime(target, (ts.timestamp(), ts.timestamp()))
    roots = {"pcap": root}

    files = repo.discover_local_files(kinds=["pcap"], roots=roots)
    assert len(files) == 1
    assert files[0]["timestamp"] == ts
    assert files[0]["timestamp_source"] == "mtime"

    store = InMemoryEvidenceStore()
    summary = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows={
            8: (_utc(2026, 12, 1, 9, 59), _utc(2026, 12, 1, 10, 5))
        },
    )
    assert summary["discovered"] == 1
    assert summary["discovered_matched"] == 1
    assert summary["recorded"] == 1
    assert await repo.count_by_execution(8) == 1

    filtered_files = repo.discover_local_files(
        kinds=["pcap"],
        roots=roots,
        discover_since=_utc(2026, 12, 1, 10, 3),
    )
    assert filtered_files == []
    filtered = await repo.backfill_from_legacy(
        store,
        dry_run=True,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows={8: (_utc(2026, 12, 1, 9, 59), _utc(2026, 12, 1, 10, 5))},
        discover_since=_utc(2026, 12, 1, 10, 3),
    )
    assert filtered["discovered"] == 0
    assert filtered["scanned"] == 0


async def test_backfill_discover_local_ambiguous_and_unmatched_skipped(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    root = tmp_path / "pcap"
    root.mkdir()
    ambiguous_file = root / "capture_20261201_100000.pcap"
    ambiguous_file.write_bytes(b"ambiguous")
    unmatched_file = root / "capture_20261201_120000.pcap"
    unmatched_file.write_bytes(b"unmatched")
    roots = {"pcap": root}
    windows = [
        (1, _utc(2026, 12, 1, 9, 59), _utc(2026, 12, 1, 10, 5)),
        (2, _utc(2026, 12, 1, 9, 58), _utc(2026, 12, 1, 10, 2)),
    ]
    store = InMemoryEvidenceStore()

    dry = await repo.backfill_from_legacy(
        store,
        dry_run=True,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows=windows,
    )
    assert dry["discovered"] == 2
    assert dry["discovered_matched"] == 0
    assert dry["ambiguous"] == 1
    assert dry["unmatched"] == 1
    assert dry["scanned"] == 0
    assert dry["would_record"] == 0
    assert dry["errors"] == 0
    assert len(dry["ambiguous_details"]) == 1
    assert "capture_20261201_100000.pcap" in dry["ambiguous_details"][0]
    assert "executions=[1, 2]" in dry["ambiguous_details"][0]
    assert len(dry["unmatched_details"]) == 1
    assert "capture_20261201_120000.pcap" in dry["unmatched_details"][0]

    applied = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows=windows,
    )
    assert applied["recorded"] == 0
    assert applied["ambiguous"] == 1
    assert applied["unmatched"] == 1
    assert await repo.count_by_execution(1) == 0
    assert await repo.count_by_execution(2) == 0


async def test_backfill_discover_local_explicit_execution_id_override(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    root = tmp_path / "pcap"
    root.mkdir()
    target = root / "capture_20000101_000000.pcap"
    target.write_bytes(b"override")
    roots = {"pcap": root}
    store = InMemoryEvidenceStore()

    dry = await repo.backfill_from_legacy(
        store,
        dry_run=True,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_id=42,
    )
    assert dry["discovered"] == 1
    assert dry["discovered_matched"] == 1
    assert dry["ambiguous"] == 0
    assert dry["unmatched"] == 0
    assert dry["would_record"] == 1
    assert await repo.count_by_execution(42) == 0

    applied = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows=[
            (1, _utc(2000, 1, 1, 0, 0), _utc(2000, 1, 1, 0, 1)),
            (2, _utc(2000, 1, 1, 0, 0), _utc(2000, 1, 1, 0, 1)),
        ],
        execution_id=42,
    )
    assert applied["recorded"] == 1
    assert applied["ambiguous"] == 0
    assert await repo.count_by_execution(42) == 1

    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(
            store, dry_run=True, roots=roots, discover_local=False, execution_id=42
        )
    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(
            store, dry_run=True, roots=roots, discover_local=True, execution_id=0
        )


async def test_backfill_discover_local_extra_items_take_precedence(
    tmp_path, session_and_repo
):
    _session, repo = session_and_repo
    root = tmp_path / "pcap"
    root.mkdir()
    target = root / "capture_20261201_100000.pcap"
    target.write_bytes(b"explicit-wins")
    roots = {"pcap": root}
    store = InMemoryEvidenceStore()

    summary = await repo.backfill_from_legacy(
        store,
        dry_run=False,
        kinds=["pcap"],
        roots=roots,
        discover_local=True,
        execution_windows=[
            (7, _utc(2026, 12, 1, 9, 59), _utc(2026, 12, 1, 10, 5))
        ],
        extra_items=[
            {
                "kind": "pcap",
                "path": "capture_20261201_100000.pcap",
                "execution_id": 99,
                "result_id": None,
                "test_case_id": 3,
            }
        ],
    )
    assert summary["discovered"] == 0
    assert summary["discovered_matched"] == 0
    assert summary["scanned"] == 1
    assert summary["recorded"] == 1
    assert await repo.count_by_execution(99) == 1
    assert await repo.count_by_execution(7) == 0


async def test_backfill_discover_local_queries_execution_windows_from_db(
    tmp_path, session_and_repo
):
    session, _repo = session_and_repo

    class _FakeWindowResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return list(self._rows)

    class _WindowSessionAdapter(_AsyncSessionAdapter):
        def __init__(self, inner_session, rows):
            super().__init__(inner_session)
            self.rows = rows
            self.window_queries = 0

        async def execute(self, statement, *args, **kwargs):
            if "test_executions" in str(statement):
                self.window_queries += 1
                return _FakeWindowResult(self.rows)
            return await super().execute(statement, *args, **kwargs)

    root = tmp_path / "pcap"
    root.mkdir()
    (root / "capture_20261201_100000.pcap").write_bytes(b"db-window")
    adapter = _WindowSessionAdapter(
        session,
        [(7, datetime(2026, 12, 1, 9, 59), datetime(2026, 12, 1, 10, 5))],
    )
    repo = EvidenceAssetRepository(adapter)
    summary = await repo.backfill_from_legacy(
        InMemoryEvidenceStore(),
        dry_run=True,
        kinds=["pcap"],
        roots={"pcap": root},
        discover_local=True,
    )
    assert adapter.window_queries == 1
    assert summary["discovered_matched"] == 1
    assert summary["would_record"] == 1
    assert summary["ambiguous"] == 0
    assert summary["unmatched"] == 0

    # execution_windows 显式提供时不得再查询数据库窗口。
    await repo.backfill_from_legacy(
        InMemoryEvidenceStore(),
        dry_run=True,
        kinds=["pcap"],
        roots={"pcap": root},
        discover_local=True,
        execution_windows=[
            (7, _utc(2026, 12, 1, 9, 59), _utc(2026, 12, 1, 10, 5))
        ],
    )
    assert adapter.window_queries == 1

    with pytest.raises(ValueError):
        await repo.backfill_from_legacy(
            InMemoryEvidenceStore(),
            dry_run=True,
            kinds=["pcap"],
            roots={"pcap": root},
            discover_local=True,
            execution_windows=[
                (7, _utc(2026, 12, 1, 10, 5), _utc(2026, 12, 1, 9, 59))
            ],
        )


async def test_gc_orphan_objects_protects_evidence_asset_references(tmp_path):
    """evidence_assets 登记的 URI 必须被 GC mark 阶段保护，不得当作孤儿删除。"""
    import os

    from app.models.result_evidence import ResultEvidence
    from app.repositories.result_evidence_repo import ResultEvidenceRepository

    engine = create_engine("sqlite:///:memory:")
    TestResult.__table__.create(engine)
    UgLogSession.__table__.create(engine)
    EvidenceAsset.__table__.create(engine)
    ResultEvidence.__table__.create(engine)
    session = Session(engine)
    adapter = _AsyncSessionAdapter(session)
    asset_repo = EvidenceAssetRepository(adapter)
    evidence_repo = ResultEvidenceRepository(adapter)
    store = LocalEvidenceStore(tmp_path)
    try:
        row = await asset_repo.record(data=b"pcap-bytes", store=store, **_asset(kind="pcap"))
        # 把对象时间调旧，验证旧对象仍因被资产引用而受保护
        target = tmp_path / row.uri
        old_ts = 1_700_000_000.0
        os.utime(target, (old_ts, old_ts))
        summary = await evidence_repo.gc_orphan_objects(
            store, apply=True, older_than_days=0
        )
        assert summary["references"] == 1
        assert summary["referenced_objects"] == 1
        assert summary["deleted"] == 0
        assert target.is_file()
    finally:
        session.close()
        engine.dispose()
