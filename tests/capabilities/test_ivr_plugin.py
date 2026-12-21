"""IVR 证据回归测试。

正常路径由 fake SIP peer 返回呼叫、DTMF 和信令数据；插件本身不做 mock。
CONFIRMED 只能证明呼叫建立，不能替代路由、超时或无效按键的行为证据。
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.capabilities.base_plugin import BasePlugin
from app.capabilities.ivr_plugin import IvrPlugin
from app.engine.plugin_registry import PluginRegistry

pytestmark = pytest.mark.unit


class FakeSipPeer(BasePlugin):
    """脚本化 SIP peer，返回真实插件协议形态的数据。"""

    def __init__(self):
        self.events: list[dict] = []
        self.post_call_events: list[dict] = []
        self.post_dtmf_events: list[dict] = []
        self.actions: list[tuple[str, dict]] = []
        self.clear_error: Exception | None = None
        self.clear_result: dict | None = None
        self.events_error: Exception | None = None
        self.dtmf_result: dict | None = None
        self.call_result: dict | None = None

    @property
    def name(self) -> str:
        return "SipTerminal"

    @property
    def supported_domains(self) -> list[str]:
        return []

    @property
    def supported_actions(self) -> list[str]:
        return ["status", "register", "call", "dtmf", "get_signal_events", "clear_signal_events", "hangup"]

    async def execute(self, action: str, **kwargs):
        self.actions.append((action, kwargs))
        if action == "status":
            return {"registered": True}
        if action == "register":
            return {"status": "registered"}
        if action == "clear_signal_events":
            if self.clear_error:
                raise self.clear_error
            cleared = len(self.events)
            self.events.clear()
            return self.clear_result if self.clear_result is not None else {"cleared": cleared}
        if action == "call":
            call_id = "call-current"
            self.events.extend(
                [
                    {"state": "calling", "target": "sip:6000@192.0.2.1"},
                    {"state": "confirmed", "target": "sip:6000@192.0.2.1"},
                ]
            )
            self.events.extend(deepcopy(self.post_call_events))
            return self.call_result or {"call_id": call_id, "status": "calling"}
        if action == "dtmf":
            digits = kwargs["digits"]
            self.events.append({"event": "dtmf_sent", "digits": digits, "status": "sent"})
            self.events.extend(deepcopy(self.post_dtmf_events))
            if self.dtmf_result is not None:
                return deepcopy(self.dtmf_result)
            return {"digits": digits, "status": "sent"}
        if action == "get_signal_events":
            if self.events_error:
                raise self.events_error
            return {"signal_events": deepcopy(self.events)}
        if action == "hangup":
            self.events.append({"state": "disconnected", "sip_code": 200})
            return {"status": "hung_up", "signal_events": deepcopy(self.events)}
        raise AssertionError(f"unexpected SIP action: {action}")


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    """只压缩测试等待，不替换插件判定或 peer 数据。"""

    async def _no_wait(_seconds):
        return None

    monkeypatch.setattr("app.capabilities.ivr_plugin.asyncio.sleep", _no_wait)


def make_plugin(peer: FakeSipPeer) -> IvrPlugin:
    registry = PluginRegistry()
    registry.register(peer)
    plugin = IvrPlugin()
    plugin.bind_registry(registry)
    return plugin


def call_kwargs() -> dict:
    return {
        "ua_id": "1001",
        "ivr_number": "6000",
        "registrar": "192.0.2.1",
        "password": "secret",
    }


async def test_dtmf_routing_confirmed_alone_is_not_success():
    peer = FakeSipPeer()
    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert result["routed"] is False
    assert "route" in result["missing_evidence"]
    assert ("dtmf", {"ua_id": "1001", "digits": "1"}) in peer.actions


async def test_dtmf_routing_requires_send_receipt_even_with_target_event():
    peer = FakeSipPeer()
    peer.dtmf_result = {"digits": "1", "status": "failed"}
    peer.post_dtmf_events = [
        {"event": "transfer", "target": "sip:2002@192.0.2.1", "status": "success"}
    ]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert "dtmf" in result["missing_evidence"]


async def test_dtmf_routing_matches_exact_target_extension():
    peer = FakeSipPeer()
    peer.post_dtmf_events = [
        {"event": "transfer", "target": "sip:20020@192.0.2.1", "status": "success"}
    ]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert result["target_extension"] == "2002"
    assert "route" in result["missing_evidence"]


async def test_confirmed_event_with_target_alone_is_not_route_evidence():
    peer = FakeSipPeer()
    peer.post_dtmf_events = [{"state": "confirmed", "target": "sip:2002@192.0.2.1"}]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert "route" in result["missing_evidence"]


async def test_dtmf_routing_passes_with_peer_dtmf_and_route_evidence():
    peer = FakeSipPeer()
    route_event = {"event": "transfer", "target": "sip:2002@192.0.2.1", "status": "success"}
    peer.post_dtmf_events = [route_event]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "passed"
    assert result["routed"] is True
    assert result["dtmf_result"] == {"digits": "1", "status": "sent"}
    assert route_event in result["evidence"]


async def test_stale_route_evidence_is_cleared_before_call():
    peer = FakeSipPeer()
    peer.events = [
        {"event": "transfer", "target": "sip:2002@192.0.2.1", "status": "success", "call_id": "old"}
    ]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert peer.actions[0][0] == "status"
    assert peer.actions[1] == ("clear_signal_events", {"ua_id": "1001"})


async def test_unable_to_clear_signal_events_fails_closed():
    peer = FakeSipPeer()
    peer.clear_error = RuntimeError("clear unsupported")

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert "clear" in result["message"].lower()
    assert not any(action == "call" for action, _ in peer.actions)


async def test_clear_without_positive_receipt_fails_closed():
    peer = FakeSipPeer()
    peer.clear_result = {}

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert "clear" in result["message"].lower()
    assert not any(action == "call" for action, _ in peer.actions)


async def test_empty_target_extension_cannot_self_certify_route():
    peer = FakeSipPeer()
    peer.post_dtmf_events = [{"event": "transfer", "status": "success"}]

    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert result["routed"] is False


async def test_signal_collection_error_fails_closed_and_still_hangs_up():
    peer = FakeSipPeer()
    peer.events_error = RuntimeError("events unavailable")

    result = await make_plugin(peer).execute(
        "check_timeout",
        **call_kwargs(),
        timeout_seconds=0,
    )

    assert result["status"] == "failed"
    assert result["returned_to_menu"] is False
    assert "events unavailable" in result["evidence_error"]
    assert any(action == "hangup" for action, _ in peer.actions)


async def test_timeout_confirmed_alone_is_not_success():
    peer = FakeSipPeer()
    result = await make_plugin(peer).execute("check_timeout", **call_kwargs(), timeout_seconds=0)

    assert result["status"] == "failed"
    assert result["returned_to_menu"] is False
    assert "timeout" in result["missing_evidence"]


async def test_timeout_passes_with_explicit_timeout_and_menu_return_evidence():
    peer = FakeSipPeer()
    timeout_event = {
        "method": "re-INVITE",
        "reason": "timeout",
        "result": "returned_to_menu",
        "status": "success",
    }
    peer.post_call_events = [timeout_event]

    result = await make_plugin(peer).execute("check_timeout", **call_kwargs(), timeout_seconds=0)

    assert result["status"] == "passed"
    assert result["returned_to_menu"] is True
    assert timeout_event in result["evidence"]


async def test_invalid_key_confirmed_and_dtmf_alone_are_not_success():
    peer = FakeSipPeer()
    result = await make_plugin(peer).execute(
        "check_invalid_key",
        **call_kwargs(),
        invalid_key="9",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert result["returned_to_menu"] is False
    assert "invalid_key" in result["missing_evidence"]


async def test_invalid_key_passes_with_matching_key_and_menu_return_evidence():
    peer = FakeSipPeer()
    invalid_event = {"event": "invalid_key", "digits": "9", "result": "main_menu", "status": "success"}
    peer.post_dtmf_events = [invalid_event]

    result = await make_plugin(peer).execute(
        "check_invalid_key",
        **call_kwargs(),
        invalid_key="9",
        wait_after_dtmf=0,
    )

    assert result["status"] == "passed"
    assert result["returned_to_menu"] is True
    assert invalid_event in result["evidence"]


async def test_invalid_key_evidence_for_another_key_does_not_pass():
    peer = FakeSipPeer()
    peer.post_dtmf_events = [
        {"event": "invalid_key", "digits": "8", "result": "main_menu", "status": "success"}
    ]

    result = await make_plugin(peer).execute(
        "check_invalid_key",
        **call_kwargs(),
        invalid_key="9",
        wait_after_dtmf=0,
    )

    assert result["status"] == "failed"
    assert "invalid_key" in result["missing_evidence"]


async def test_caller_supplied_evidence_cannot_self_certify():
    peer = FakeSipPeer()
    result = await make_plugin(peer).execute(
        "check_dtmf_routing",
        **call_kwargs(),
        dtmf_key="1",
        target_extension="2002",
        wait_after_dtmf=0,
        evidence=[{"event": "transfer", "target": "sip:2002@192.0.2.1", "status": "success"}],
    )

    assert result["status"] == "failed"
    assert result["evidence"] == [{"source": "dtmf", "result": {"digits": "1", "status": "sent"}}]
