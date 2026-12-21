"""模拟线路测试台（Analog Rig）配置/独占/判定单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.analog_loop.config import (
    get_rig_config,
    is_reserved,
    load_rig_config,
    reserved_numbers,
)
from app.services.case_number_autofill import _pick_number
from app.services.verifiers.analog_line import AnalogLineVerifier

REPO_ROOT = Path(__file__).resolve().parents[2]
CASE_LIBRARIES = sorted((REPO_ROOT / "testcase_template").glob("cases*.json"))
# 环回测试台自己的用例库是保留号码的合法使用者
RIG_CASE_LIBRARY = "cases_analog_rig.json"


def test_topology_mapping_is_consistent():
    cfg = get_rig_config()
    ports = cfg.ports()
    assert len(ports) == cfg.port_count == 10
    for port in ports:
        assert port.fxs_line == cfg.fxs_line_start + port.index
        assert port.fxo_line == cfg.fxo_line_start + port.index
        assert port.fxs_number == str(cfg.fxs_number_start + port.index)
        assert port.answer_number == str(cfg.answer_number_start + port.index)
        # fxs_port = (board-1)*128 + line
        assert port.fxs_port == (cfg.board - 1) * 128 + port.fxs_line
        assert port.station in (16, 254)
        assert port.prefix and port.gateway


def test_port_station_and_prefix_cover_wiring():
    cfg = get_rig_config()
    ports = {p.index: p for p in cfg.ports()}
    # 现场接线：FXO 0-7 -> 局向 16（76@），8-9 -> 局向 254（79@）
    assert {p.index: p.station for p in ports.values() if p.index <= 7} == {i: 16 for i in range(8)}
    assert ports[8].station == 254 and ports[9].station == 254
    assert ports[0].prefix == "76" and ports[8].prefix == "79"
    assert ports[0].gateway == "GW16" and ports[8].gateway == "huanlu_2"


def test_reserved_numbers_are_exclusive():
    cfg = get_rig_config()
    reserved = reserved_numbers()
    assert isinstance(reserved, frozenset) and len(reserved) >= 20
    # 拓扑用到的号码必须全部在保留集合内
    for port in cfg.ports():
        assert port.fxs_number in reserved
        assert port.answer_number in reserved
    assert cfg.caller_number in reserved
    assert is_reserved(cfg.ports()[0].fxs_number)
    assert not is_reserved("489999")


def test_reserved_numbers_never_used_by_case_libraries():
    """独占门禁：用例库不得引用测试台保留号码。"""

    reserved = reserved_numbers()
    offenders: dict[str, list[str]] = {}
    for path in CASE_LIBRARIES:
        if path.name == RIG_CASE_LIBRARY:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        text = json.dumps(data, ensure_ascii=False)
        hits = sorted(number for number in reserved if number in text)
        if hits:
            offenders[path.name] = hits
    assert not offenders, f"用例库引用了保留号码: {offenders}"


def test_autofill_pick_skips_reserved():
    cfg = get_rig_config()
    reserved = list(cfg.reserved_numbers)
    pool = reserved + ["480001", "480002"]
    picked = _pick_number(pool, used=set(reserved), taken=set())
    assert picked == "480001"


def test_config_path_override(tmp_path):
    source = get_rig_config().source
    data = Path(source).read_text(encoding="utf-8").replace("port_count: 10", "port_count: 2")
    target = tmp_path / "rig.yaml"
    target.write_text(data, encoding="utf-8")
    cfg = load_rig_config(target)
    assert len(cfg.ports()) == 2
    assert cfg.ports()[1].fxs_number == str(cfg.fxs_number_start + 1)


@pytest.mark.asyncio
async def test_verifier_passes_on_valid_sequence():
    evidence = {
        "scenario": "fxs_inbound_answer",
        "port": 0,
        "error": "",
        "checks": [{"name": "fxs_ringing", "ok": True, "detail": ""}],
        "evidence": {
            "fxs_line": 16,
            "fxo_line": 0,
            "transitions": {
                "16": [[0, 0], [0.7, 2], [4.7, 3], [8.0, 0]],
                "0": [[0, 0], [0.7, 2], [4.7, 3], [8.0, 0]],
            },
            "audio_uplink": {"ratio": 0.52},
            "audio_downlink": {"ratio": 0.48},
        },
    }
    result = await AnalogLineVerifier().verify({"analog_line": [evidence]})
    assert result.passed, result.message


@pytest.mark.asyncio
async def test_verifier_fails_when_state_sequence_missing():
    evidence = {
        "scenario": "fxs_inbound_answer",
        "port": 0,
        "error": "",
        "checks": [],
        "evidence": {
            "fxs_line": 16,
            "fxo_line": 0,
            "transitions": {
                "16": [[0, 0], [0.7, 2], [8.0, 0]],
                "0": [[0, 0], [8.0, 0]],
            },
        },
    }
    result = await AnalogLineVerifier().verify({"analog_line": [evidence]})
    assert not result.passed
    assert "未包含期望" in result.message


@pytest.mark.asyncio
async def test_verifier_fails_on_low_tone_energy():
    evidence = {
        "scenario": "fxs_outbound_dial",
        "port": 1,
        "error": "",
        "checks": [],
        "evidence": {
            "fxs_line": 17,
            "fxo_line": 1,
            "transitions": {
                "17": [[0, 0], [2, 1], [5, 3], [9, 0]],
                "1": [[0, 0], [2, 1], [5, 3], [9, 0]],
            },
            "audio_uplink": {"ratio": 0.05},
        },
    }
    result = await AnalogLineVerifier().verify({"analog_line": [evidence]})
    assert not result.passed
    assert "能量占比" in result.message


@pytest.mark.asyncio
async def test_verifier_preserves_phase_timings_for_evidence_only_scenario():
    """FWD/T-000 段级耗时需穿透验证器明细，供 result_evidence 落库查询（门 D）。"""
    evidence = {
        "scenario": "call_forward",
        "port": 0,
        "error": "",
        "checks": [{"name": "forward_configured", "ok": True, "detail": ""}],
        "evidence": {
            "phase_timings": {
                "forward_open": 1.25,
                "cleanup": 0.8,
                "cdr": 0.4,
                "total": 3.9,
            },
        },
    }
    result = await AnalogLineVerifier().verify({"analog_line": [evidence]})
    assert result.passed, result.message
    items = result.details["results"]
    assert items[0]["phase_timings"]["forward_open"] == 1.25
    assert items[0]["phase_timings"]["total"] == 3.9


@pytest.mark.asyncio
async def test_verifier_skips_without_evidence():
    result = await AnalogLineVerifier().verify({})
    assert result.status == "skipped"


@pytest.mark.asyncio
async def test_executor_analog_case_writes_evidence_and_verifier_passes(monkeypatch):
    """执行器 analog_case 动作 → device_config["analog_line"] → 验证器通过。"""

    from types import SimpleNamespace

    from app.engine.executor import TestExecutor
    from app.services.analog_loop.rig import RigResult

    class FakeRig:
        async def run_scenario(self, scenario, port, **kwargs):
            result = RigResult(scenario=scenario, port=port)
            result.add("fxs_ringing", True)
            result.add("fxs_answered", True)
            result.evidence.update(
                {
                    "fxs_line": 16,
                    "fxo_line": 0,
                    "transitions": {
                        "16": [[0, 0], [0.5, 2], [3.0, 3], [6.0, 0]],
                        "0": [[0, 0], [0.5, 2], [3.0, 3], [6.0, 0]],
                    },
                }
            )
            result.ok = True
            return result

        async def stop(self):
            return None

    async def fake_build_rig(**kwargs):
        assert kwargs.get("credentials"), "credentials must be resolved by caller"
        return FakeRig()

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)

    class FakeDeviceRepo:
        async def get(self, device_id):
            return SimpleNamespace(
                id=device_id,
                name="IPPBX-6U-198.51.100.6",
                ssh_ip=None,
                ip=None,
            )

        async def list(self, **kwargs):
            return ([], 0)

        def decrypt_credentials(self, device, **kwargs):
            return {"ssh_password": "x", "db_password": "x", "web_password": "x"}

    context = SimpleNamespace(
        repos=SimpleNamespace(device=FakeDeviceRepo()),
        device_config={"device_id": 1},
    )
    test_case = SimpleNamespace(test_steps="", timeout_sec=60)

    async def noop_log(*args, **kwargs):
        return None

    executor = object.__new__(TestExecutor)
    monkeypatch.setattr(TestExecutor, "_push_operation_log", noop_log)

    await TestExecutor._builtin_analog_case(
        executor,
        "analog_case",
        {"scenario": "fxs_inbound_answer", "port": 0, "audio": False},
        test_case,
        context,
        context.device_config,
    )
    evidence = context.device_config["analog_line"]
    assert len(evidence) == 1 and evidence[0]["scenario"] == "fxs_inbound_answer"
    verify = await AnalogLineVerifier().verify({"device_config": context.device_config})
    assert verify.passed, verify.message
    from app.engine.builtin_actions import cleanup_shared_rigs

    await cleanup_shared_rigs()


def test_analyze_tones_detects_only_expected_frequency(tmp_path):
    import math
    import struct
    import wave

    from app.services.analog_loop.audio import analyze_tones

    rate = 8000
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 1200 * i / rate)))
            for i in range(rate)
        )
        wav.writeframes(frames)
    result = analyze_tones(path, (1000, 1200, 1400))
    assert result["ratios"]["1200"] > 0.2
    assert result["ratios"]["1000"] < 0.05
    assert result["ratios"]["1400"] < 0.05


def test_line_test_verdict_mapping():
    from app.services.analog_loop.line_test import _verdict

    assert _verdict("板位:6 线路:16 外线测试---线路断线") == "disconnected"
    assert _verdict("板位:6 线路:16 外线测试---线路繁忙") == "busy"
    assert _verdict("板位:6 线路:16 外线测试---正常") == "normal"
    assert _verdict("something else") == "unknown"


@pytest.mark.asyncio
async def test_verifier_concurrent_passes_and_detects_crosstalk():
    def evidence(leak_ok=True):
        return {
            "scenario": "concurrent_talk",
            "port": -1,
            "error": "",
            "checks": [],
            "evidence": {
                "ports": [
                    {"index": 0, "fxs_line": 16, "fxo_line": 0},
                    {"index": 1, "fxs_line": 17, "fxo_line": 1},
                ],
                "simultaneous": {"fxs": {"16": 3, "17": 3}, "fxo": {"0": 3, "1": 3}},
                "transitions": {
                    "16": [[0, 0], [1, 2], [4, 3], [9, 0]],
                    "0": [[0, 0], [1, 2], [4, 3], [9, 0]],
                    "17": [[0, 0], [2, 2], [5, 3], [9, 0]],
                    "1": [[0, 0], [2, 2], [5, 3], [9, 0]],
                },
                "crosstalk": [
                    {"port": 0, "expected_freq": 1000, "expected_ratio": 0.45, "leak_ratio": 0.0, "ok": True},
                    {"port": 1, "expected_freq": 1200, "expected_ratio": 0.40, "leak_ratio": 0.01 if leak_ok else 0.5, "ok": leak_ok},
                ],
            },
        }

    ok = await AnalogLineVerifier().verify({"analog_line": [evidence()]})
    assert ok.passed, ok.message
    bad = await AnalogLineVerifier().verify({"analog_line": [evidence(leak_ok=False)]})
    assert not bad.passed
    assert "串音" in bad.message


@pytest.mark.asyncio
async def test_verifier_blocked_is_skipped():
    blocked = {
        "scenario": "dtmf_probe",
        "port": 0,
        "blocked": True,
        "blocked_reason": "device unsupported",
        "checks": [],
        "evidence": {},
    }
    result = await AnalogLineVerifier().verify({"analog_line": [blocked]})
    assert result.status == "skipped"


@pytest.mark.asyncio
async def test_verifier_precheck_checks_only():
    good = {
        "scenario": "precheck",
        "port": -1,
        "checks": [{"name": "no_active_channels", "ok": True, "detail": "0 total."}],
        "evidence": {},
    }
    assert (await AnalogLineVerifier().verify({"analog_line": [good]})).passed
    bad = {
        "scenario": "precheck",
        "port": -1,
        "checks": [{"name": "port_0_idle", "ok": False, "detail": "fxs=3"}],
        "evidence": {},
    }
    failed = await AnalogLineVerifier().verify({"analog_line": [bad]})
    assert not failed.passed and "port_0_idle" in failed.message


# ------------------------------------------------------------------ 中继扩展（PRI/SIP 出入局）


def test_trunks_loaded_from_config():
    cfg = get_rig_config()
    names = set(cfg.trunk_names())
    assert {"sip_out", "sip_in", "pri_out", "pri_in"} <= names
    sip_out = cfg.trunk("sip_out")
    assert sip_out.kind == "sip" and sip_out.direction == "out"
    assert sip_out.prefix == "87" and sip_out.gateway == "AST_1181_15082"
    assert sip_out.peer_host == "198.51.100.9" and sip_out.peer_port == 15082
    assert sip_out.test_number
    pri_out = cfg.trunk("pri_out")
    assert pri_out.kind == "pri" and pri_out.station == 104 and pri_out.prefix == "25"
    assert pri_out.peer_host == "198.51.100.13"
    pri_in = cfg.trunk("pri_in")
    assert pri_in.kind == "pri" and pri_in.direction == "in" and pri_in.station == 197
    sip_in = cfg.trunk("sip_in")
    assert sip_in.kind == "sip" and sip_in.direction == "in" and sip_in.listen
    with pytest.raises(KeyError):
        cfg.trunk("nope")


def test_sip_uac_pure_helpers():
    from app.services.analog_loop.sip_uac import (
        build_invite,
        build_sdp,
        extract_tag,
        parse_headers,
        parse_status,
    )

    sdp = build_sdp("198.51.100.9", 40000)
    assert "m=audio 40000 RTP/AVP" in sdp and "PCMA" in sdp
    invite = build_invite(
        local_ip="198.51.100.9", local_port=5099, remote_host="198.51.100.20",
        remote_port=5090, callee="486016", caller="489992", call_id="x@y",
        branch="z9hG4bK1", from_tag="t", cseq=1, sdp=sdp,
    )
    assert invite.startswith("INVITE sip:486016@198.51.100.20 SIP/2.0")
    assert "Call-ID: x@y" in invite and "CSeq: 1 INVITE" in invite
    assert f"Content-Length: {len(sdp.encode())}" in invite
    assert parse_status("SIP/2.0 200 OK\r\n") == 200
    assert parse_status("SIP/2.0 183 Session Progress\r\n") == 183
    assert parse_status("INVITE sip:x SIP/2.0\r\n") == 0
    assert parse_status("garbage") == 0
    headers = parse_headers("SIP/2.0 200 OK\r\nTo: <sip:486016@198.51.100.20>;tag=abc\r\nCSeq: 1 INVITE\r\n\r\n")
    assert headers["to"] == "<sip:486016@198.51.100.20>;tag=abc"
    assert headers["cseq"] == "1 INVITE"
    assert extract_tag("<sip:486016@198.51.100.20>;tag=abc") == "abc"
    assert extract_tag("<sip:486016@198.51.100.20>") == ""


@pytest.mark.asyncio
async def test_trunk_outbound_blocked_when_pri_link_fault():
    """PRI 前置按 E1 链路 state_pri_link 判定，不按 PEERGW 管理 IP ping。"""
    from app.services.analog_loop.rig import AnalogRig

    cfg = get_rig_config()
    rig = object.__new__(AnalogRig)
    rig.cfg = cfg
    async def _noop(*a, **k): return {}
    rig.start_monitor = _noop
    async def _stop(): return {}
    rig.stop_monitor = _stop
    async def _cleanup(): return {"ok": True}
    rig.cleanup = _cleanup
    async def _ping(host, timeout=2):
        raise AssertionError("PRI 不应通过 ping PEERGW IP 判定")
    rig._ping_from_device = _ping
    rig._ssh = object()

    class FakePriDb:
        async def pri_link_states(self):
            return {104: [{"board": 1, "E1": 2, "state": 3}]}

    rig._db = FakePriDb()

    port = cfg.port(0)
    result = await rig.scenario_trunk_outbound(port, trunk="pri_out", talk_seconds=1)
    assert result.scenario == "trunk_outbound"
    assert result.blocked is True
    assert not result.ok
    assert "E1 链路异常" in result.blocked_reason and "state 3" in result.blocked_reason
    assert not any(c.name == "fxs_talking_trunk" for c in result.checks)
    evidence = result.as_dict()
    assert evidence["evidence"]["trunk"]["kind"] == "pri"


@pytest.mark.asyncio
async def test_preflight_pri_uses_link_state():
    from app.services.analog_loop.rig import AnalogRig

    cfg = get_rig_config()
    rig = object.__new__(AnalogRig)
    rig.cfg = cfg
    rig._ssh = object()
    async def _ping(host, timeout=2):
        raise AssertionError("PRI 不应 ping")
    rig._ping_from_device = _ping

    class FakePriDb:
        async def pri_link_states(self):
            return {104: [{"board": 1, "E1": 2, "state": 0}]}

    rig._db = FakePriDb()
    ok, why = await rig.preflight_trunk(cfg.trunk("pri_out"))
    assert ok and "state 0" in why


@pytest.mark.asyncio
async def test_trunk_inbound_pri_blocked_without_controlled_peer():
    from app.services.analog_loop.rig import AnalogRig

    cfg = get_rig_config()
    rig = object.__new__(AnalogRig)
    rig.cfg = cfg
    async def _noop(*a, **k): return {}
    rig.start_monitor = _noop
    async def _stop(): return {}
    rig.stop_monitor = _stop
    async def _cleanup(): return {"ok": True}
    rig.cleanup = _cleanup
    class FakePriDb:
        async def pri_link_states(self):
            return {197: [{"board": 1, "E1": 3, "state": 0}]}  # 链路正常但对端不可控

    rig._db = FakePriDb()
    rig._ssh = object()

    result = await rig.scenario_trunk_inbound(cfg.port(0), trunk="pri_in", talk_seconds=1)
    assert result.scenario == "trunk_inbound"
    assert result.blocked is True
    assert not result.ok
    assert "PRI 入局" in result.blocked_reason


@pytest.mark.asyncio
async def test_verifier_trunk_outbound_and_inbound():
    def out_ev():
        return {
            "scenario": "trunk_outbound", "port": 0, "error": "", "checks": [],
            "evidence": {
                "fxs_line": 16, "fxo_line": 0,
                "transitions": {
                    "16": [[0, 0], [2, 1], [5, 3], [9, 0]],
                    "0": [[0, 0], [2, 1], [5, 3], [9, 0]],
                },
            },
        }
    ok = await AnalogLineVerifier().verify({"analog_line": [out_ev()]})
    assert ok.passed, ok.message

    def in_ev():
        return {
            "scenario": "trunk_inbound", "port": 0, "error": "", "checks": [],
            "evidence": {
                "fxs_line": 16, "fxo_line": 0,
                "transitions": {
                    "16": [[0, 0], [1, 2], [4, 3], [9, 0]],
                    "0": [[0, 0], [2, 2], [4, 3], [9, 0]],
                },
            },
        }
    ok = await AnalogLineVerifier().verify({"analog_line": [in_ev()]})
    assert ok.passed, ok.message

    # 出局未进通话 -> failed
    bad = out_ev()
    bad["evidence"]["transitions"]["16"] = [[0, 0], [2, 1], [9, 0]]
    res = await AnalogLineVerifier().verify({"analog_line": [bad]})
    assert not res.passed

    # blocked -> skipped
    blocked = {"scenario": "trunk_inbound", "port": 0, "blocked": True, "checks": [], "evidence": {}}
    res = await AnalogLineVerifier().verify({"analog_line": [blocked]})
    assert res.status == "skipped"


@pytest.mark.asyncio
async def test_sip_uac_detects_local_play_code():
    from app.services.analog_loop.sip_uac import SipCallResult

    result = SipCallResult()
    result.responses = [100, 183, 183]
    result.raw_responses = [
        "SIP/2.0 100 Trying\r\nContent-Length: 0\r\n\r\n",
        "SIP/2.0 183 Session Progress\r\nX-FS-Local-Play: 503\r\nContent-Length: 0\r\n\r\n",
    ]
    assert result.local_play_codes == [503]
    assert SipCallResult().local_play_codes == []


@pytest.mark.asyncio
async def test_sip_inbound_uac_diagnostic_marks_blocked_on_local_503():
    """诊断模式（裸 UAC）被 public 上下文拒答 → blocked，并指向中继对端发起方式。"""

    import dataclasses

    from app.services.analog_loop.rig import AnalogRig

    cfg = get_rig_config()
    trunk = dataclasses.replace(cfg.trunk("sip_in"), peer_control="uac")
    rig = object.__new__(AnalogRig)
    rig.cfg = cfg
    rig._ssh = object()
    rig._local_ip = "198.51.100.9"
    rig._started = True

    async def _noop(*a, **k):
        return {}
    rig.start_monitor = _noop

    async def _stop():
        return {}
    rig.stop_monitor = _stop

    async def _cleanup():
        return {"ok": True}
    rig.cleanup = _cleanup

    async def _idle(line, wanted, timeout):
        return True, 0.0, 0
    rig.wait_state = _idle

    async def _cdr(*a, **k):
        return []
    rig._cdr = _cdr
    rig._pub = lambda records: records

    class FakeUac:
        def __init__(self, local_ip):
            self.cancelled = False
            self.closed = False

        async def open(self):
            return None

        async def close(self):
            self.closed = True

        async def invite(self, *a, **k):
            from app.services.analog_loop.sip_uac import SipCallResult
            res = SipCallResult()
            res.responses = [100, 183]
            res.raw_responses = [
                "SIP/2.0 100 Trying\r\n\r\n",
                "SIP/2.0 183 Session Progress\r\nX-FS-Local-Play: 503\r\n\r\n",
            ]
            return res

        async def cancel(self):
            self.cancelled = True
            return True

    import app.services.analog_loop.sip_uac as sip_mod
    orig = sip_mod.SipUac
    sip_mod.SipUac = FakeUac
    try:
        result = await rig._trunk_inbound_sip(
            cfg.port(0), trunk, "486016",
            __import__("app.services.analog_loop.rig", fromlist=["RigResult"]).RigResult(
                scenario="trunk_inbound", port=0
            ),
            talk_seconds=0,
            caller="6801200",
            started=None,
        )
    finally:
        sip_mod.SipUac = orig

    assert result.blocked is True
    assert not result.ok
    assert "X-FS-Local-Play=[503]" in result.blocked_reason
    assert "asterisk_trunk" in result.blocked_reason
    assert result.evidence["sip_call"]["local_play_codes"] == [503]


@pytest.mark.asyncio
async def test_verifier_accepts_new_trunk_matrix_scenarios():
    """IP→FXS 走线路转场；汇接/中继到 IP 只按 rig 硬检查（无本地线路）。"""

    from app.services.verifiers.analog_line import AnalogLineVerifier

    ip_fxs = {
        "scenario": "ip_to_fxs", "port": 0, "blocked": False, "error": "",
        "checks": [{"name": "ip_caller_answered", "ok": True, "soft": False}],
        "evidence": {
            "fxs_line": 16, "fxo_line": 0,
            "transitions": {
                "16": [[0, 0], [1, 2], [3, 3], [9, 0]],
                "0": [[0, 0], [1, 2], [3, 3], [9, 0]],
            },
        },
    }
    ok = await AnalogLineVerifier().verify({"analog_line": [ip_fxs]})
    assert ok.passed, ok.message

    tandem = {
        "scenario": "tandem", "port": 0, "blocked": False, "error": "",
        "checks": [
            {"name": "outbound_callee_talking", "ok": True, "soft": False},
            {"name": "cdr_inbound_leg", "ok": True, "soft": True},
        ],
        "evidence": {"cdr": [{"DirIn": "255"}, {"DirOut": "104"}]},
    }
    ok = await AnalogLineVerifier().verify({"analog_line": [tandem]})
    assert ok.passed, ok.message

    tandem["checks"] = [{"name": "outbound_callee_talking", "ok": False, "soft": False}]
    bad = await AnalogLineVerifier().verify({"analog_line": [tandem]})
    assert not bad.passed


async def test_stop_monitor_appends_final_state():
    """收尾补采：监控周期/DB 抖动漏掉释放时，stop_monitor 必须补上最终空闲状态。"""

    from app.services.analog_loop.rig import AnalogRig

    rig = object.__new__(AnalogRig)
    rig._monitor_task = None
    rig._transitions = {"16": [[0.0, 0], [1.0, 2], [2.0, 3]], "0": [[0.0, 0], [1.0, 2], [2.0, 3]]}

    async def _states():
        return {16: 0, 0: 0}

    rig.states = _states
    transitions = await rig.stop_monitor()
    assert transitions["16"][-1][1] == 0
    assert transitions["0"][-1][1] == 0


def test_sip_in_trunk_uses_configured_trunk_peer():
    """SIP 入局默认由已配置的中继对端（Asterisk）发起，而不是裸 UAC。"""

    trunk = get_rig_config().trunk("sip_in")
    assert trunk.kind == "sip" and trunk.direction == "in"
    assert trunk.peer_control == "asterisk_trunk"
    assert trunk.ami_host and trunk.ami_endpoint
    assert trunk.peer == "198.51.100.9:15082"      # gw255 的 outbound_proxy
    assert trunk.listen == "198.51.100.20:5090"     # 设备外部 SIP 中继监听
    assert trunk.caller_number and not trunk.test_number


def test_peergw_callee_command_builders_no_secrets():
    from app.services.analog_loop.peergw_callee import register_csv, uas_command, uas_csv

    reg = register_csv("6801601", "1234")
    assert reg.startswith("SEQUENTIAL\n6801601;") and "password=1234" in reg
    uas = uas_csv(8)
    assert uas == "SEQUENTIAL\nx;x;x;8\n"
    import base64
    cmd = base64.b64decode(
        uas_command(
            sipp_bin="/mnt/sipp/sipp",
            scenario="uas/uas_g711a.xml",
            local_ip="198.51.100.12",
            port=5391,
            media_ip="198.51.100.12",
            csv_path="/mnt/sipp/data/a.csv",
            stat_path="/tmp/a.csv",
            err_path="/tmp/a.err",
            msg_path="/tmp/a.msg",
        )
    ).decode()
    assert "-p 5391" in cmd and "uas/uas_g711a.xml" in cmd
    assert "-i 198.51.100.12" in cmd and "-mi 198.51.100.12" in cmd


def test_peergw_register_command_passes_registrar_once():
    """run_register.sh 自己追加 REG_HOST:REG_PORT；命令里不得再带一份（否则 sipp 直接退出）。"""

    from app.services.analog_loop.peergw_callee import register_command

    cmd = register_command(
        sipp_dir="/mnt/sipp",
        tag="rig5391",
        local_ip="198.51.100.12",
        local_port=5391,
        sip_host="198.51.100.10",
        sip_port=5060,
        reg_csv="/mnt/sipp/data/rig5391_reg.csv",
        reg_msg="/tmp/rig5391_reg.msg",
    )
    assert "REG_HOST=198.51.100.10 REG_PORT=5060" in cmd
    assert "198.51.100.10:5060" not in cmd
    assert "TAG=rig5391" in cmd and "/tmp/rig5391_reg.log" in cmd


def test_pri_out_precondition_uses_registered_ip_callee():
    trunk = get_rig_config().trunk("pri_out")
    assert trunk.peer_control == "peergw_ip"
    assert trunk.test_number.startswith("6801")  # IP 用户号段，非 6800004 模拟号
    assert trunk.peer_sip_host == "198.51.100.10" and trunk.peer_sip_port == 5060
    assert trunk.peer_local_ip == "198.51.100.12"
    assert trunk.peer_listen_port > 0 and trunk.peer_talk_seconds > 0
