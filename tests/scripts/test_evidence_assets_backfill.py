"""evidence_assets_backfill 脚本单元测试（离线，不连接数据库/对象存储）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _load_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "evidence_assets_backfill.py"
    spec = importlib.util.spec_from_file_location("evidence_assets_backfill_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _summary(**overrides):
    base = {
        "dry_run": True,
        "backend": None,
        "kinds": ["screenshot", "pcap", "pbx_log_archive", "sipp_log", "other"],
        "scanned": 0,
        "recorded": 0,
        "would_record": 0,
        "skipped": 0,
        "missing": 0,
        "errors": 0,
        "bytes_scanned": 0,
        "error_details": [],
    }
    base.update(overrides)
    return base


def test_script_imports_without_db_and_defaults_to_dry_run():
    mod = _load_script()
    parser = mod.build_parser()
    args = parser.parse_args([])
    assert args.apply is False
    assert args.dry_run is False
    assert args.limit is None
    assert args.kinds == ""
    assert args.backend is None
    assert args.json is False
    assert args.discover_local is False
    assert args.execution_id is None

    apply_args = parser.parse_args(
        ["--apply", "--limit", "5", "--kinds", "screenshot,pbx_log_archive", "--backend", "s3", "--json"]
    )
    assert apply_args.apply is True
    assert apply_args.limit == 5
    assert apply_args.kinds == "screenshot,pbx_log_archive"
    assert apply_args.backend == "s3"
    assert apply_args.json is True
    assert apply_args.discover_local is False
    assert apply_args.execution_id is None

    discover_args = parser.parse_args(
        ["--discover-local", "--execution-id", "17", "--kinds", "pcap,sipp_log"]
    )
    assert discover_args.discover_local is True
    assert discover_args.execution_id == 17
    assert discover_args.kinds == "pcap,sipp_log"


def test_parse_kinds_valid_empty_and_invalid():
    mod = _load_script()
    assert mod.parse_kinds("") is None
    assert mod.parse_kinds("  ") is None
    assert mod.parse_kinds("screenshot, pcap ,screenshot") == ["screenshot", "pcap"]
    with pytest.raises(ValueError):
        mod.parse_kinds("screenshot,bogus")


def test_main_rejects_invalid_options_without_connecting(monkeypatch):
    mod = _load_script()
    called = {"run": False}

    def fake_run(coro):
        called["run"] = True
        coro.close()
        return None

    monkeypatch.setattr(mod.asyncio, "run", fake_run)
    assert mod.main(["--limit", "0"]) == 3
    assert mod.main(["--kinds", "bogus"]) == 3
    assert mod.main(["--execution-id", "5"]) == 3
    assert mod.main(["--execution-id", "0", "--discover-local"]) == 3
    assert mod.main(["--execution-id", "abc", "--discover-local"]) == 3
    assert called["run"] is False


def test_main_runs_dry_run_by_default_and_passes_arguments(monkeypatch, capsys):
    mod = _load_script()
    captured = {}

    async def fake_run_async(args):
        captured["args"] = args
        return _summary(dry_run=not args.apply, scanned=2, would_record=2, bytes_scanned=128)

    monkeypatch.setattr(mod, "run_async", fake_run_async)
    code = mod.main(["--limit", "2", "--kinds", "screenshot"])
    assert code == 0
    out = capsys.readouterr().out
    assert "[DRY-RUN]" in out
    assert "scanned=2" in out
    assert "would_record=2" in out
    assert captured["args"].apply is False
    assert captured["args"].limit == 2
    assert captured["args"].kinds == "screenshot"


def test_main_apply_json_summary_and_error_exit_codes(monkeypatch, capsys):
    mod = _load_script()

    async def ok_run_async(args):
        return _summary(
            dry_run=False,
            backend="local",
            scanned=3,
            recorded=2,
            skipped=1,
            errors=0,
            bytes_scanned=64,
        )

    monkeypatch.setattr(mod, "run_async", ok_run_async)
    assert mod.main(["--apply", "--backend", "local", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["recorded"] == 2
    assert payload["dry_run"] is False

    async def err_run_async(args):
        return _summary(dry_run=False, recorded=0, errors=1, error_details=["bad: ValueError"])

    monkeypatch.setattr(mod, "run_async", err_run_async)
    assert mod.main(["--apply"]) == 1
    out = capsys.readouterr().out
    assert "[APPLY]" in out
    assert "bad: ValueError" in out


def test_main_maps_blocked_and_masked_db_errors(monkeypatch, capsys):
    mod = _load_script()

    async def missing_url(args):
        raise FileNotFoundError("database_url 未配置（IPPBX_DATABASE_URL）")

    monkeypatch.setattr(mod, "run_async", missing_url)
    assert mod.main([]) == 3
    assert "blocked:" in capsys.readouterr().err

    async def db_fail(args):
        raise RuntimeError("connect failed for postgresql://user:ExampleUrlsecret011@db:5432/x")

    monkeypatch.setattr(mod, "run_async", db_fail)
    assert mod.main(["--apply"]) == 2
    err = capsys.readouterr().err
    assert "secret" not in err
    assert "error:" in err


async def test_run_async_requires_database_url_without_connecting(monkeypatch):
    mod = _load_script()
    monkeypatch.delenv("IPPBX_DATABASE_URL", raising=False)
    monkeypatch.setattr(mod, "ENV_FILE", Path("/nonexistent/ippbx-env-file"))
    args = mod.build_parser().parse_args([])
    with pytest.raises(FileNotFoundError):
        await mod.run_async(args)
    assert mod._to_async_url("postgresql://u:ExampleUrlsecret012@h/db").startswith("postgresql+asyncpg://")
    assert mod._to_async_url("postgres://u:ExampleUrlsecret012@h/db").startswith("postgresql+asyncpg://")
    assert mod._to_async_url("sqlite://") == "sqlite://"


def test_format_summary_contains_mode_and_error_details():
    mod = _load_script()
    text = mod.format_summary(
        _summary(
            dry_run=False,
            scanned=5,
            recorded=4,
            skipped=1,
            errors=1,
            error_details=["x"],
            discover_local=True,
            discovered=3,
            discovered_matched=1,
            ambiguous=1,
            unmatched=1,
            ambiguous_details=["pcap:a.pcap: executions=[1, 2]"],
            unmatched_details=["pcap:b.pcap: ts=..."],
        )
    )
    assert "[APPLY]" in text
    assert "recorded=4" in text
    assert "errors=1" in text
    assert "error: x" in text
    assert "discover_local=true" in text
    assert "discovered=3" in text
    assert "discovered_matched=1" in text
    assert "ambiguous=1" in text
    assert "unmatched=1" in text
    assert "ambiguous: pcap:a.pcap" in text
    assert "unmatched: pcap:b.pcap" in text


def _install_fake_async_engine(monkeypatch, mod, rows):
    """为 run_async 注入假 AsyncEngine/AsyncSession（不连接数据库）。"""
    from sqlalchemy.ext import asyncio as sa_async

    captured = {"session_execute_calls": 0, "store_called": False}

    class _FakeResult:
        def __init__(self, result_rows):
            self._rows = result_rows

        def all(self):
            return list(self._rows)

    class _FakeSession:
        def __init__(self, engine, expire_on_commit=False):
            self.engine = engine
            self.committed = False
            self.rolled_back = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def execute(self, statement, *args, **kwargs):
            captured["session_execute_calls"] += 1
            return _FakeResult(rows)

        async def commit(self):
            self.committed = True

        async def rollback(self):
            self.rolled_back = True

    class _FakeEngine:
        async def dispose(self):
            return None

    class _FakeRepo:
        calls = []

        def __init__(self, session):
            self.session = session

        async def backfill_from_legacy(self, store, **kwargs):
            _FakeRepo.calls.append({"store": store, **kwargs})
            return _summary(
                dry_run=kwargs["dry_run"],
                discover_local=kwargs["discover_local"],
                discovered=1,
                discovered_matched=1,
            )

    monkeypatch.setattr(
        sa_async,
        "create_async_engine",
        lambda *args, **kwargs: _FakeEngine(),
    )
    monkeypatch.setattr(sa_async, "AsyncSession", _FakeSession)
    import app.repositories.evidence_asset_repo as repo_module

    monkeypatch.setattr(repo_module, "EvidenceAssetRepository", _FakeRepo)
    monkeypatch.setenv("IPPBX_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(mod, "ENV_FILE", Path("/nonexistent/ippbx-env-file"))
    _FakeRepo.calls = []
    return captured, _FakeRepo


async def test_run_async_discover_local_queries_windows_and_passes_flags(
    monkeypatch,
):
    mod = _load_script()
    rows = [(7, "2026-12-01T09:59:00Z", "2026-12-01T10:05:00Z")]
    captured, fake_repo = _install_fake_async_engine(monkeypatch, mod, rows)

    def forbidden_store(*args, **kwargs):
        raise AssertionError("dry-run 不应初始化 EvidenceStore")

    monkeypatch.setattr(mod, "default_store", forbidden_store)
    args = mod.build_parser().parse_args(
        ["--dry-run", "--discover-local", "--kinds", "pcap"]
    )
    summary = await mod.run_async(args)
    assert summary["discover_local"] is True
    assert captured["session_execute_calls"] == 1
    call = fake_repo.calls[0]
    assert call["store"] is None
    assert call["dry_run"] is True
    assert call["discover_local"] is True
    assert call["execution_windows"] == rows
    assert call["execution_id"] is None


async def test_run_async_execution_id_override_skips_window_query(monkeypatch):
    mod = _load_script()
    captured, fake_repo = _install_fake_async_engine(monkeypatch, mod, [])

    args = mod.build_parser().parse_args(
        ["--dry-run", "--discover-local", "--execution-id", "42"]
    )
    await mod.run_async(args)
    assert captured["session_execute_calls"] == 0
    call = fake_repo.calls[0]
    assert call["discover_local"] is True
    assert call["execution_windows"] is None
    assert call["execution_id"] == 42


async def test_run_async_rejects_invalid_execution_id_without_connecting(monkeypatch):
    mod = _load_script()
    monkeypatch.setenv("IPPBX_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(mod, "ENV_FILE", Path("/nonexistent/ippbx-env-file"))
    args = mod.build_parser().parse_args(
        ["--discover-local", "--execution-id", "0"]
    )
    with pytest.raises(ValueError):
        await mod.run_async(args)
    args_without_discover = mod.build_parser().parse_args(["--execution-id", "7"])
    with pytest.raises(ValueError):
        await mod.run_async(args_without_discover)
