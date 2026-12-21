"""Offline tests for the RTP live acceptance wrapper (no device/API side effects)."""

from __future__ import annotations

import copy
import importlib.util
import json
import stat
import sys
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "verify_rtp_assertion_live.py"
SPEC = importlib.util.spec_from_file_location("verify_rtp_assertion_live", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
rtp_live = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = rtp_live
SPEC.loader.exec_module(rtp_live)


def _args(tmp_path: Path, *extra: str):
    return rtp_live.parse_args(
        [
            "--device-id",
            "1",
            "--device-ip",
            "198.51.100.6",
            "--lease-agent",
            "rtp-assertion-live",
            "--output-dir",
            str(tmp_path),
            "--interval",
            "0.001",
            *extra,
        ]
    )


def _slots():
    return {
        "caller": {"number": "489999", "account": "489999"},
        "callee": {"number": "489995", "account": "489995"},
        "talk_duration": 8,
    }


def _source_case():
    return {
        "id": 630,
        "case_id": "TC-SCN-001",
        "case_name": "IP 用户 A→B 基本通话 5 秒",
        "module": "基本呼叫",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "caller_interface": "IP用户(SIP)",
        "callee_interface": "IP用户(SIP)",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "caller_number": "489999",
        "callee_number": "489995",
        "caller_device_id": None,
        "callee_device_id": None,
        "timeout_sec": 60,
        "retry_count": 1,
        "is_concurrent": "否",
        "need_capture": "是",
        "status": "已激活",
        "scenario_id": "call.ip_to_ip",
    }


def _source_spec():
    return {
        "format": "case-spec-v2",
        "scenario_id": "call.ip_to_ip",
        "scenario_version": 1,
        "slots": _slots(),
    }


def _evidence_item(
    stats: dict | None,
    *,
    evidence_id: int = 71,
    result_id: int = 951,
    execution_id: int = 123,
    test_case_id: int = 901,
    status: str = "passed",
):
    payload = {
        "verifier": "rtp",
        "status": status,
        "message": "RTP verifier result",
        **(stats or {}),
    }
    return {
        "id": evidence_id,
        "result_id": result_id,
        "execution_id": execution_id,
        "test_case_id": test_case_id,
        "assertion_id": "rtp",
        "assertion_type": "rtp",
        "status": status,
        "source": "verifier",
        "payload": payload,
    }


def _report_detail(result_status: str = "passed"):
    return {
        "success": True,
        "data": {
            "summary": {"status": "passed" if result_status == "passed" else "failed"},
            "results": [
                {
                    "id": 950,
                    "execution_id": 123,
                    "test_case_id": 901,
                    "case_id": "TC-RTP-000000000901",
                    "status": "failed",
                    "error_message": "earlier retry",
                },
                {
                    "id": 951,
                    "execution_id": 123,
                    "test_case_id": 901,
                    "case_id": "TC-RTP-000000000901",
                    "status": result_status,
                    "error_message": None if result_status == "passed" else "final failure",
                },
            ],
        },
    }


def test_parse_args_defaults_and_thresholds(tmp_path):
    args = _args(tmp_path, "--talk-duration", "12", "--max-loss-ratio", "0.02")
    assert args.mode == "live"
    assert args.source_case_id == "TC-SCN-001"
    assert args.talk_duration == 12
    assert args.min_packets_sent == 1
    assert args.min_packets_received == 1
    assert args.max_loss_ratio == 0.02
    assert args.device_ip == "198.51.100.6"


@pytest.mark.parametrize(
    "extra",
    [
        ("--device-id", "0"),
        ("--device-ip", "not-an-ip"),
        ("--base-url", "http://user:ExampleUrlsecret007@example.test"),
        ("--max-loss-ratio", "1.1"),
        ("--min-packets-sent", "0"),
        ("--talk-duration", "0"),
        ("--output-dir", str(ROOT)),
    ],
)
def test_parse_args_rejects_invalid_values(tmp_path, extra):
    with pytest.raises(SystemExit) as exc:
        _args(tmp_path, *extra)
    assert exc.value.code == 2


def test_parse_args_mode_requirements(tmp_path):
    with pytest.raises(SystemExit):
        rtp_live.parse_args(["--mode", "live", "--output-dir", str(tmp_path)])
    with pytest.raises(SystemExit):
        rtp_live.parse_args(["--mode", "evidence-only", "--output-dir", str(tmp_path)])
    args = rtp_live.parse_args(
        [
            "--mode",
            "evidence-only",
            "--execution-id",
            "123",
            "--result-id",
            "951",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert args.device_id is None
    assert args.execution_id == 123


def test_build_acceptance_spec_is_in_memory_required_rtp(tmp_path):
    args = _args(tmp_path, "--max-loss-ratio", "0.03")
    spec = rtp_live._build_acceptance_spec(args, _slots(), "TC-RTP-000000000901")
    assert spec["format"] == "case-spec-v2"
    assert spec["scenario_id"] == "call.ip_to_ip"
    assert spec["evidence"] == {"required": ["rtp_acceptance"], "optional": []}
    assertion = spec["assertions"][0]
    assert assertion == {
        "id": "rtp_acceptance",
        "type": "rtp",
        "require": {
            "min_packets_sent": 1,
            "min_packets_received": 1,
            "bidirectional": True,
            "max_loss_ratio": 0.03,
        },
    }
    actions = [step["action"] for step in spec["compiled"]["steps"]]
    assert actions == ["register", "register", "off_hook", "call", "wait", "answer", "wait", "hangup", "hangup"]
    assert spec["compiled"]["steps"][6]["params"]["duration"] == "8"


def test_create_payload_uses_source_numbers_and_enables_rtp_without_secrets(tmp_path):
    args = _args(tmp_path)
    source = _source_case()
    original = copy.deepcopy(source)
    spec = rtp_live._build_acceptance_spec(args, _slots(), "TC-RTP-000000000901")
    payload = rtp_live._create_case_payload(args, source, spec, "run-123")
    assert source == original
    assert payload["case_id"] == "TC-RTP-000000000901"
    assert payload["caller_number"] == "489999"
    assert payload["callee_number"] == "489995"
    assert all("plugin" not in step for step in payload["steps_structured"])
    assert [step["action"] for step in payload["steps_structured"]] == [
        step["action"] for step in spec["compiled"]["steps"]
    ]
    assert "RTP媒体" in payload["verify_method"]
    assert payload["status"] == "已激活"
    assert payload["retry_count"] == 0
    assert payload["is_concurrent"] == "否"
    assert payload["need_capture"] == "是"
    assert "run_id=run-123" in payload["remark"]
    serialized = json.dumps(payload).lower()
    assert "password" not in serialized
    assert "access_token" not in serialized


@pytest.mark.asyncio
async def test_auth_headers_prefer_env_token(monkeypatch):
    monkeypatch.setenv("IPPBX_AUTH_TOKEN", "env-token")
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(500, json={"detail": "must not login"})

    async with httpx.AsyncClient(base_url="http://example.test", transport=httpx.MockTransport(handler)) as client:
        headers = await rtp_live._auth_headers(client)
    assert headers == {"Authorization": "Bearer env-token"}
    assert calls == []


@pytest.mark.asyncio
async def test_auth_headers_login_payload(monkeypatch):
    monkeypatch.delenv("IPPBX_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("IPPBX_AUTH_USERNAME", "tester")
    monkeypatch.setenv("IPPBX_AUTH_PASSWORD", "env-pass")
    seen = []

    async def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"access_token": "login-token"}})

    async with httpx.AsyncClient(base_url="http://example.test", transport=httpx.MockTransport(handler)) as client:
        headers = await rtp_live._auth_headers(client)
    assert seen == [{"username": "tester", "password": "env-pass"}]
    assert headers == {"Authorization": "Bearer login-token"}


@pytest.mark.asyncio
async def test_live_run_api_payload_evidence_cleanup_and_permissions(tmp_path, monkeypatch):
    args = _args(tmp_path)
    source = _source_case()
    requests = []
    created_body = {}
    run_body = {}
    temp_case_id = 901
    temp_business_id = ""
    run_id = ""

    monkeypatch.setattr(
        rtp_live,
        "require_device_lease",
        lambda device, agent: {"device": device, "agent": agent, "expires_iso": "2099-01-01T00:00:00+00:00"},
    )

    async def handler(request):
        nonlocal run_id, temp_business_id
        path = request.url.path
        method = request.method
        requests.append((method, path))
        assert method != "PUT", "script must not update existing cases/devices"
        if method == "GET" and path == "/api/device/detail/1":
            return httpx.Response(200, json={"success": True, "data": {"id": 1, "ip_address": "198.51.100.6"}})
        if method == "GET" and path == "/api/case/by-case-id/TC-SCN-001":
            return httpx.Response(200, json={"success": True, "data": source})
        if method == "GET" and path == "/api/case/630/spec":
            return httpx.Response(200, json={"success": True, "data": {"spec": _source_spec()}})
        if method == "POST" and path == "/api/case/create":
            created_body.update(json.loads(request.content))
            temp_business_id = created_body["case_id"]
            run_id = created_body["remark"].split("run_id=", 1)[1].split(";", 1)[0]
            return httpx.Response(
                200, json={"success": True, "data": {"id": temp_case_id, "case_id": temp_business_id}}
            )
        if method == "POST" and path == "/api/test/run":
            run_body.update(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"execution_id": 123, "batch_id": "EXEC-RTP-1", "total_cases": 1},
                },
            )
        if method == "GET" and path == "/api/test/status/123":
            return httpx.Response(404, json={"detail": "numeric route unsupported"})
        if method == "GET" and path == "/api/test/status/EXEC-RTP-1":
            return httpx.Response(200, json={"success": True, "data": {"status": "passed", "batch_id": "EXEC-RTP-1"}})
        if method == "GET" and path == "/api/report/detail/123":
            return httpx.Response(200, json=_report_detail())
        if method == "GET" and path == "/api/report/evidence/123":
            assert request.url.params.get("result_id") == "951"
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        _evidence_item(
                            {
                                "packets_sent": 320,
                                "packets_received": 318,
                                "packets_lost": 2,
                                "bytes_sent": 51200,
                                "bytes_received": 50880,
                            }
                        )
                    ],
                },
            )
        if method == "DELETE" and path == "/api/test/delete/EXEC-RTP-1":
            return httpx.Response(200, json={"success": True, "data": {"deleted_execution": True}})
        if method == "GET" and path == f"/api/case/detail/{temp_case_id}":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "id": temp_case_id,
                        "case_id": temp_business_id,
                        "designer": "rtp-assertion-live",
                        "remark": f"owner=rtp-assertion-live; run_id={run_id}; source=TC-SCN-001",
                    },
                },
            )
        if method == "DELETE" and path == f"/api/case/delete/{temp_case_id}":
            return httpx.Response(200, json={"success": True, "data": None})
        return httpx.Response(500, json={"detail": f"unexpected {method} {path}"})

    exit_code = await rtp_live.run(args, transport=httpx.MockTransport(handler))
    assert exit_code == 0
    assert created_body["steps_structured"][3]["action"] == "call"
    assert created_body["verify_method"] == "话机状态,SIP信令,RTP媒体"
    assert run_body == {
        "test_case_ids": [901],
        "device_id": 1,
        "triggered_by": "rtp-assertion-live",
        "notes": ("RTP assertion live; run_id=" + run_id + "; source=TC-SCN-001; talk_duration=8; max_loss_ratio=0.05"),
    }
    assert ("DELETE", "/api/test/delete/EXEC-RTP-1") in requests
    assert ("DELETE", "/api/case/delete/901") in requests
    assert requests.index(("GET", "/api/report/evidence/123")) < requests.index(
        ("DELETE", "/api/test/delete/EXEC-RTP-1")
    )
    run_dirs = list(tmp_path.iterdir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["verdict"] == "passed"
    assert summary["cleanup_status"] == "purged"
    assert summary["rtp"]["assertion_status"] == "passed"
    assert summary["rtp"]["loss_ratio"] == pytest.approx(0.00625)
    assert stat.S_IMODE((run_dir / "summary.json").stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_live_run_missing_rtp_evidence_is_not_passed(tmp_path, monkeypatch):
    args = _args(tmp_path, "--keep-platform-records")
    source = _source_case()
    monkeypatch.setattr(rtp_live, "require_device_lease", lambda *_: {"agent": "rtp-assertion-live"})

    async def handler(request):
        path = request.url.path
        if path == "/api/device/detail/1":
            data = {"id": 1, "ip_address": "198.51.100.6"}
        elif path == "/api/case/by-case-id/TC-SCN-001":
            data = source
        elif path == "/api/case/630/spec":
            data = {"spec": _source_spec()}
        elif path == "/api/case/create":
            data = {"id": 901, "case_id": json.loads(request.content)["case_id"]}
        elif path == "/api/test/run":
            data = {"execution_id": 123, "batch_id": "EXEC-RTP-1", "total_cases": 1}
        elif path == "/api/test/status/123":
            return httpx.Response(404, json={})
        elif path == "/api/test/status/EXEC-RTP-1":
            data = {"status": "passed", "batch_id": "EXEC-RTP-1"}
        elif path == "/api/report/detail/123":
            return httpx.Response(200, json=_report_detail())
        elif path == "/api/report/evidence/123":
            return httpx.Response(200, json={"success": True, "data": []})
        else:
            return httpx.Response(500, json={})
        return httpx.Response(200, json={"success": True, "data": data})

    exit_code = await rtp_live.run(args, transport=httpx.MockTransport(handler))
    assert exit_code == 1
    run_dir = next(tmp_path.iterdir())
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["rtp"]["assertion_status"] == "inconclusive"
    assert summary["cleanup_status"] == "retained_by_request"


@pytest.mark.parametrize(
    ("stats", "expected"),
    [
        ({"packets_sent": 100, "packets_received": 98, "packets_lost": 2}, "passed"),
        ({"packets_sent": 100, "packets_received": 98, "packets_lost": 6}, "failed"),
        ({"packets_sent": 0, "packets_received": 98, "packets_lost": 0}, "failed"),
        ({"packets_sent": 100, "packets_received": 0, "packets_lost": 0}, "failed"),
        ({"packets_sent": 0, "packets_received": 0, "packets_lost": 0}, "failed"),
        ({"packets_sent": True, "packets_received": 98, "packets_lost": 0}, "inconclusive"),
    ],
)
def test_rtp_assertion_rejects_missing_single_direction_zero_and_high_loss(tmp_path, stats, expected):
    args = _args(tmp_path, "--max-loss-ratio", "0.05")
    evidence = {"success": True, "data": [_evidence_item(stats)]}
    extracted = rtp_live._extract_rtp_evidence(
        evidence,
        execution_id=123,
        result_id=951,
        test_case_id=901,
    )
    result = rtp_live._evaluate_rtp(args, _slots(), "TC-RTP-000000000901", extracted)
    assert result["assertion_status"] == expected
    assert rtp_live._verdict("passed", {"status": "passed"}, result, "purged")[0] == (0 if expected == "passed" else 1)


def test_rtp_loss_threshold_is_inclusive(tmp_path):
    args = _args(tmp_path, "--max-loss-ratio", "0.05")
    evidence = {
        "success": True,
        "data": [
            _evidence_item(
                {
                    "packets_sent": 20,
                    "packets_received": 19,
                    "packets_lost": 1,
                }
            )
        ],
    }
    extracted = rtp_live._extract_rtp_evidence(evidence, execution_id=123, result_id=951, test_case_id=901)
    result = rtp_live._evaluate_rtp(args, _slots(), "TC-RTP-000000000901", extracted)
    assert result["assertion_status"] == "passed"
    assert result["loss_ratio"] == 0.05


def test_missing_rtp_evidence_is_inconclusive(tmp_path):
    extracted = rtp_live._extract_rtp_evidence(
        {"success": True, "data": []},
        execution_id=123,
        result_id=951,
        test_case_id=901,
    )
    assert extracted["rtp_stats"] is None
    assert extracted["assertion_status"] == "inconclusive"
    assert rtp_live._verdict("passed", {"status": "passed"}, extracted, "purged")[0] == 1


def test_evidence_from_other_result_is_rejected():
    with pytest.raises(rtp_live.ScriptError, match="result_id"):
        rtp_live._extract_rtp_evidence(
            {
                "success": True,
                "data": [_evidence_item({"packets_sent": 1, "packets_received": 1, "packets_lost": 0}, result_id=999)],
            },
            execution_id=123,
            result_id=951,
            test_case_id=901,
        )


def test_verifier_status_is_part_of_pass_gate(tmp_path):
    args = _args(tmp_path)
    evidence = {
        "success": True,
        "data": [
            _evidence_item(
                {"packets_sent": 10, "packets_received": 10, "packets_lost": 0},
                status="skipped",
            )
        ],
    }
    extracted = rtp_live._extract_rtp_evidence(evidence, execution_id=123, result_id=951, test_case_id=901)
    result = rtp_live._evaluate_rtp(args, _slots(), "TC-RTP-000000000901", extracted)
    assert result["assertion_status"] == "passed"
    assert rtp_live._verdict("passed", {"status": "passed"}, result, "purged")[0] == 1


@pytest.mark.parametrize(
    ("execution_status", "case_status", "cleanup", "expected"),
    [
        ("passed", "passed", "purged", 0),
        ("failed", "passed", "purged", 1),
        ("passed", "inconclusive", "purged", 1),
        ("passed", "skipped", "purged", 1),
        ("error", "passed", "purged", 2),
        ("cancelled", "passed", "purged", 2),
        ("timeout", "passed", "purged", 2),
        ("passed", "error", "purged", 2),
        ("passed", "passed", "failed", 2),
    ],
)
def test_exit_code_matrix(execution_status, case_status, cleanup, expected):
    rtp = {"verifier_status": "passed", "assertion_status": "passed"}
    assert rtp_live._verdict(execution_status, {"status": case_status}, rtp, cleanup)[0] == expected


@pytest.mark.asyncio
async def test_evidence_only_reads_report_without_lease_or_write_calls(tmp_path, monkeypatch):
    args = rtp_live.parse_args(
        [
            "--mode",
            "evidence-only",
            "--execution-id",
            "123",
            "--result-id",
            "951",
            "--output-dir",
            str(tmp_path),
        ]
    )
    calls = []

    def forbidden_lease(*_):
        raise AssertionError("evidence-only must not check or acquire a lease")

    monkeypatch.setattr(rtp_live, "require_device_lease", forbidden_lease)

    async def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/report/detail/123":
            return httpx.Response(200, json=_report_detail())
        if request.url.path == "/api/report/evidence/123":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        _evidence_item(
                            {
                                "packets_sent": 10,
                                "packets_received": 10,
                                "packets_lost": 0,
                            }
                        )
                    ],
                },
            )
        return httpx.Response(500, json={})

    exit_code = await rtp_live.run(args, transport=httpx.MockTransport(handler))
    assert exit_code == 0
    assert calls == [("GET", "/api/report/detail/123"), ("GET", "/api/report/evidence/123")]


@pytest.mark.asyncio
async def test_cleanup_refuses_case_without_matching_owner():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "case_id": "TC-RTP-000000000901",
                    "designer": "someone-else",
                    "remark": "owner=someone-else",
                },
            },
        )

    async with httpx.AsyncClient(base_url="http://example.test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(rtp_live.ScriptError, match="所有权"):
            await rtp_live._cleanup_case_only(
                client, {}, {"id": 901, "case_id": "TC-RTP-000000000901", "run_id": "abc"}
            )
    assert calls == [("GET", "/api/case/detail/901")]


@pytest.mark.asyncio
async def test_poll_timeout_preserves_submitted_temp_records(tmp_path, monkeypatch):
    args = _args(tmp_path, "--timeout", "0.01")
    source = _source_case()
    calls = []
    monkeypatch.setattr(rtp_live, "require_device_lease", lambda *_: {"agent": "rtp-assertion-live"})

    async def handler(request):
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/device/detail/1":
            data = {"id": 1, "ip_address": "198.51.100.6"}
        elif path == "/api/case/by-case-id/TC-SCN-001":
            data = source
        elif path == "/api/case/630/spec":
            data = {"spec": _source_spec()}
        elif path == "/api/case/create":
            data = {"id": 901, "case_id": json.loads(request.content)["case_id"]}
        elif path == "/api/test/run":
            data = {"execution_id": 123, "batch_id": "EXEC-RTP-1", "total_cases": 1}
        elif path == "/api/test/status/123":
            return httpx.Response(404, json={})
        elif path == "/api/test/status/EXEC-RTP-1":
            data = {"status": "running", "batch_id": "EXEC-RTP-1"}
        else:
            return httpx.Response(500, json={})
        return httpx.Response(200, json={"success": True, "data": data})

    with pytest.raises(rtp_live.ScriptError, match="轮询超时"):
        await rtp_live.run(args, transport=httpx.MockTransport(handler))
    assert not any(method == "DELETE" for method, _ in calls)
    run_dir = next(tmp_path.iterdir())
    assert (run_dir / "status-last.json").exists()
