"""R-06 证据 GC 脚本单元测试（离线，不连接数据库/对象存储）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.services.evidence_store import ConfigurationError

pytestmark = pytest.mark.unit


def _load_gc_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "evidence_gc.py"
    spec = importlib.util.spec_from_file_location("evidence_gc_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gc_script_imports_without_db_and_defaults_to_dry_run():
    mod = _load_gc_script()
    parser = mod.build_parser()
    args = parser.parse_args([])
    assert args.apply is False
    assert args.dry_run is False
    assert args.older_than_days == 30
    assert args.batch_size == 500
    assert args.limit is None
    assert args.backend == "all"

    apply_args = parser.parse_args(
        ["--apply", "--older-than-days", "0", "--limit", "5", "--batch-size", "2", "--backend", "s3"]
    )
    assert apply_args.apply is True
    assert apply_args.older_than_days == 0
    assert apply_args.limit == 5
    assert apply_args.batch_size == 2
    assert apply_args.backend == "s3"


def test_gc_script_rejects_invalid_options_without_running(monkeypatch):
    mod = _load_gc_script()
    called = {"run": False}

    def fake_run(coro):
        called["run"] = True
        coro.close()
        return {}

    monkeypatch.setattr(mod.asyncio, "run", fake_run)
    assert mod.main(["--older-than-days", "-1"]) == 3
    assert mod.main(["--batch-size", "0"]) == 3
    assert mod.main(["--limit", "0"]) == 3
    assert mod.main(["--backend", "ftp"]) == 3
    assert called["run"] is False
    assert mod._to_async_url("postgresql://u:ExampleUrlsecret012@h/db").startswith("postgresql+asyncpg://")


def _summary(**overrides):
    base = {
        "dry_run": True,
        "backend": "all",
        "older_than_days": 30,
        "skipped_backends": [],
        "stores": [],
        "scanned": 0,
        "deleted": 0,
        "would_delete": 0,
        "failed": 0,
        "deleted_uris": [],
        "would_delete_uris": [],
        "errors": [],
    }
    base.update(overrides)
    return base


def test_gc_script_merge_summaries_aggregates_counts_and_uris():
    mod = _load_gc_script()
    local = {
        "dry_run": False,
        "backend": "local",
        "cutoff": "2026-11-15T00:00:00Z",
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
        "dry_run": False,
        "backend": "s3",
        "cutoff": "2026-11-15T00:00:00Z",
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
        "errors": ["s3://bucket/evidence/bb/x: EvidenceStoreError: fail"],
    }
    merged = mod.merge_summaries(
        [local, s3], backend="all", older_than_days=30, dry_run=False, skipped_backends=["x"]
    )
    assert merged["scanned"] == 5
    assert merged["referenced_objects"] == 2
    assert merged["orphans"] == 3
    assert merged["recent"] == 1
    assert merged["deleted"] == 1
    assert merged["failed"] == 1
    assert merged["deleted_uris"] == local["deleted_uris"]
    assert merged["errors"] == s3["errors"]
    assert merged["skipped_backends"] == ["x"]
    assert merged["cutoff"] == "2026-11-15T00:00:00Z"
    assert len(merged["stores"]) == 2


def test_gc_script_format_summary_marks_dry_run_and_apply():
    mod = _load_gc_script()
    dry = _summary(
        dry_run=True,
        scanned=4,
        referenced_objects=1,
        orphans=3,
        recent=1,
        eligible=2,
        would_delete=2,
        stores=[
            {
                "backend": "local",
                "scanned": 4,
                "referenced_objects": 1,
                "orphans": 3,
                "recent": 1,
                "unknown_age": 0,
                "eligible": 2,
                "limit_skipped": 0,
                "deleted": 0,
                "would_delete": 2,
                "failed": 0,
            }
        ],
        errors=["x: boom"],
        skipped_backends=["s3"],
    )
    text = mod.format_summary(dry)
    assert "[DRY-RUN]" in text
    assert "scanned=4" in text
    assert "would_delete=2" in text
    assert "[local]" in text
    assert "skipped: s3" in text
    assert "error: x: boom" in text

    apply_text = mod.format_summary(_summary(dry_run=False, deleted=2, stores=[]))
    assert "[APPLY]" in apply_text


def test_gc_script_resolve_stores_backend_selection(monkeypatch):
    mod = _load_gc_script()
    local = object()
    s3 = object()
    monkeypatch.setattr(mod, "LocalEvidenceStore", lambda: local)
    monkeypatch.setattr(mod, "S3EvidenceStore", lambda: s3)

    stores, skipped = mod.resolve_stores("local")
    assert stores == [local] and skipped == []
    stores, skipped = mod.resolve_stores("s3")
    assert stores == [s3] and skipped == []
    stores, skipped = mod.resolve_stores("all")
    assert stores == [local, s3] and skipped == []

    def missing_config():
        raise ConfigurationError("IPPBX_EVIDENCE_S3_ENDPOINT missing")

    monkeypatch.setattr(mod, "S3EvidenceStore", missing_config)
    stores, skipped = mod.resolve_stores("all")
    assert stores == [local]
    assert skipped == ["s3"]
    with pytest.raises(ConfigurationError):
        mod.resolve_stores("s3")


def test_gc_script_main_outputs_json_and_exit_codes(monkeypatch, capsys):
    mod = _load_gc_script()
    summary = _summary(dry_run=True, would_delete=2, stores=[])

    def fake_run(coro):
        coro.close()
        return summary

    monkeypatch.setattr(mod.asyncio, "run", fake_run)
    assert mod.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["would_delete"] == 2

    failed = _summary(dry_run=False, deleted=0, failed=1, errors=["x: boom"])
    assert mod.main(["--apply", "--json"]) == 0  # summary still returned by monkeypatch
    # 重新用失败摘要验证退出码 1
    def fake_run_fail(coro):
        coro.close()
        return failed

    monkeypatch.setattr(mod.asyncio, "run", fake_run_fail)
    assert mod.main(["--apply", "--json"]) == 1


def test_gc_script_main_maps_missing_db_and_config_and_runtime_errors(monkeypatch, capsys):
    mod = _load_gc_script()

    def fake_run_exc(exc):
        def _run(coro):
            coro.close()
            raise exc

        return _run

    monkeypatch.setattr(mod.asyncio, "run", fake_run_exc(FileNotFoundError("no db url")))
    assert mod.main([]) == 3

    monkeypatch.setattr(mod.asyncio, "run", fake_run_exc(ConfigurationError("missing s3")))
    assert mod.main(["--backend", "s3"]) == 3

    monkeypatch.setattr(
        mod.asyncio,
        "run",
        fake_run_exc(RuntimeError("postgresql://user:ExampleUrlsecret013@127.0.0.1/db refused")),
    )
    capsys.readouterr()
    assert mod.main([]) == 2
    err = capsys.readouterr().err
    assert "supersecret" not in err
    assert "error:" in err
