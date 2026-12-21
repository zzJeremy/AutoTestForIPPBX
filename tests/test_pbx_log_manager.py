"""UgLogSessionManager：spool / 文件来源 → 事件/结论/归档（内存 Repository）。"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.models.pbx_log import UgLogFinding, UgLogSession
from app.repositories import Repositories
from app.repositories.pbx_log_repo import UgLogSessionRepository
from app.services.pbx_log.parser import parse_raw_lines
from app.services.pbx_log.session import UgLogSessionManager

pytestmark = pytest.mark.unit


class _FakeSessionRepo:
    def __init__(self):
        self.rows: dict[int, UgLogSession] = {}
        self._next = 1

    async def create(self, **kwargs):
        row = UgLogSession(**kwargs)
        row.id = self._next
        self._next += 1
        self.rows[row.id] = row
        return row

    async def get_by(self, **filters):
        key = filters.get("session_key")
        for row in self.rows.values():
            if row.session_key == key:
                return row
        return None

    async def update(self, id, **kwargs):
        row = self.rows[id]
        for key, value in kwargs.items():
            setattr(row, key, value)
        return row


class _FakeFindingRepo:
    def __init__(self, session):
        self.session = session

    async def list(self, **kwargs):
        rows = [row for row in self.session.added if isinstance(row, UgLogFinding)]
        return rows, len(rows)


class _FakeDbSession:
    def __init__(self):
        self.added = []

    def add_all(self, rows):
        self.added.extend(rows)

    async def flush(self):
        return None

    async def refresh(self, obj):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None


class _FakeRepos:
    def __init__(self):
        self.session = _FakeDbSession()
        self.pbx_log_session = _FakeSessionRepo()
        self.pbx_log_finding = _FakeFindingRepo(self.session)


def test_repositories_exposes_pbx_log_containers():
    repos = Repositories(session=None)
    assert isinstance(repos.pbx_log_session, UgLogSessionRepository)
    assert repos.pbx_log_event.model.__tablename__ == "pbx_log_events"
    assert repos.pbx_log_finding.model.__tablename__ == "pbx_log_findings"
    assert repos.pbx_log_board.model.__tablename__ == "pbx_log_boards"


def _manager(tmp_path: Path) -> UgLogSessionManager:
    spool = tmp_path / "spool"
    spool.mkdir(exist_ok=True)
    return UgLogSessionManager(
        _FakeRepos(),
        pbx_log_dir=tmp_path,
        spool_dir=spool,
        tz=ZoneInfo("Asia/Shanghai"),
        window_slack_sec=30,
        max_events=100,
    )


@pytest.mark.asyncio
async def test_finalize_builds_events_findings_and_archive(tmp_path: Path):
    now = datetime.now(timezone.utc)
    spool = tmp_path / "spool"
    spool.mkdir()
    uid = "A100000000000001"
    lines = [
        f"[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] scm_remote_invite#",
        f"[0929 10:00:01'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] local send status_code #200",
        f"[0929 10:00:02'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] local recv bye, status_code #200",
    ]
    payloads = []
    for index, line in enumerate(lines, start=1):
        payloads.append(
            {
                "received_at": now.isoformat(),
                "ts": (now - timedelta(seconds=10 - index)).isoformat(),
                "line": line,
                "raw": line,
                "board_ip": "198.51.100.16",
                "protocol": "sip",
                "packet_id": "p1",
                "packet_line": index,
                "parsed": {},
            }
        )
    (spool / f"{now.date().isoformat()}.jsonl").write_text(
        "\n".join(json.dumps(item) for item in payloads) + "\n", encoding="utf-8"
    )

    manager = _manager(tmp_path)
    session = await manager.start_session(
        execution_id=1,
        test_case_id=2,
        device_id=None,
        case_code="TC-TEST-001",
        boards=["csu_master"],
        board_map={"198.51.100.16": {"name": "csu_master"}},
        match_keys=["1001"],
        profile="normal",
        started_at=now - timedelta(seconds=20),
    )
    summary = await manager.finalize_session(session.session_key, ended_at=now)

    assert summary["ok"] is True
    assert summary["status"] == "finalized"
    assert summary["event_count"] == 3
    assert summary["finding_count"] >= 1
    assert any(item["rule_id"] == "SIP_FLOW_OK" for item in summary["findings"])
    archive = tmp_path / summary["archive_path"]
    assert archive.exists()
    assert summary["archive_sha256"]
    assert len([row for row in manager.repos.session.added if hasattr(row, "seq")]) == 3


@pytest.mark.asyncio
async def test_finalize_no_data_marks_blocked_with_reason(tmp_path: Path):
    """回归：0 事件不能标 finalized（绿色）——应 blocked 并给出原因与接收端快照。"""
    now = datetime.now(timezone.utc)
    state_file = tmp_path / "receiver_state.json"
    state_file.write_text(
        json.dumps(
            {
                "ok": True,
                "pid": 1,
                "packets": 0,
                "lines": 0,
                "bytes": 0,
                "last_received_at": None,
            }
        ),
        encoding="utf-8",
    )
    manager = _manager(tmp_path)
    session = await manager.start_session(
        execution_id=1,
        test_case_id=2,
        device_id=None,
        case_code="TC-NODATA-001",
        boards=["csu_master"],
        board_map={},
        match_keys=[],
        profile="normal",
        started_at=now - timedelta(seconds=20),
        details={"receiver_state_file": str(state_file), "receiver_alive": True},
    )
    summary = await manager.finalize_session(session.session_key, ended_at=now)

    assert summary["status"] == "blocked"
    assert summary["event_count"] == 0
    assert "未采集到日志" in summary["error"]
    assert "packets=0" in summary["error"]
    row = manager.repos.pbx_log_session.rows[session.id]
    assert row.details["receiver"]["packets"] == 0
    assert row.details["receiver"]["ok"] is False


@pytest.mark.asyncio
async def test_finalize_no_events_with_healthy_receiver_is_partial(tmp_path: Path):
    """接收端仍在收包、只是窗口内无事件 → partial（不是 blocked，也不绿色）。"""
    now = datetime.now(timezone.utc)
    state_file = tmp_path / "receiver_state.json"
    state_file.write_text(
        json.dumps(
            {
                "ok": True,
                "packets": 10,
                "lines": 20,
                "bytes": 300,
                "last_received_at": (now - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    manager = _manager(tmp_path)
    session = await manager.start_session(
        execution_id=1,
        test_case_id=2,
        device_id=None,
        case_code="TC-NODATA-002",
        boards=["csu_master"],
        board_map={},
        match_keys=[],
        profile="normal",
        started_at=now - timedelta(seconds=20),
        details={"receiver_state_file": str(state_file)},
    )
    summary = await manager.finalize_session(session.session_key, ended_at=now)
    assert summary["status"] == "partial"


@pytest.mark.asyncio
async def test_finalize_accepts_file_source_records(tmp_path: Path):
    now = datetime.now(timezone.utc)
    uid = "A100000000000009"
    records = parse_raw_lines(
        [
            f"[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] scm_local_invite#",
            f"[0929 10:00:01'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] scm_local_respond# code #200",
            f"[0929 10:00:02'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]uuid #[{uid}] scm_local_bye# re_cause:16",
        ],
        now=now,
        tz=ZoneInfo("Asia/Shanghai"),
        packet_id="file:test",
    )
    for index, record in enumerate(records, start=1):
        record.ts = now - timedelta(seconds=10 - index)

    manager = _manager(tmp_path)
    session = await manager.start_session(
        execution_id=1,
        test_case_id=2,
        device_id=None,
        case_code="TC-FILE-001",
        boards=["csu_master"],
        board_map={"198.51.100.16": {"name": "csu_master"}},
        match_keys=[],
        profile="normal",
        started_at=now - timedelta(seconds=20),
    )
    summary = await manager.finalize_session(
        session.session_key, ended_at=now, extra_records=records
    )

    assert summary["ok"] is True
    assert summary["event_count"] == 3
    assert any(item["rule_id"] == "SIP_FLOW_OK" for item in summary["findings"])
    assert summary["analysis"]["file_events"] == 3
