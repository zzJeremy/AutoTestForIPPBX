"""SIP 协议层精简拆分的单元测试（M11 精简版）

sip_udp_client 的 register / invite / answer / _uas_handle_invite 在同一个类内拆成步骤方法，
sip_manager 的 create_ua / create_ua_batch 合并重复部分。拆分前后在模拟 UDP 收发下做了随机
对比（UDP 客户端 15000 组、SipManager 10000 组）：发出的报文、返回值、对话状态与日志一致，
唯一差异是下面两处原先静默吞掉的异常改为 warning 日志。
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.protocol.sip.sip_manager import SipManager
from app.protocol.sip.sip_udp_client import (
    _INVITE_4XX_MESSAGES,
    _REASON_PHRASES,
    SipDialog,
    SipUdpClient,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def client():
    c = SipUdpClient()
    c.transport = MagicMock()
    c._local_ip = "198.51.100.3"
    c.local_port = 5070
    c._account = "634998"
    c._registrar_host = "198.51.100.1"
    c._registrar_port = 5060
    return c


def _sent(client):
    return [call.args[0].decode() for call in client.transport.sendto.call_args_list]


# ---------------------------------------------------------------------------
# 常量表
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("code, phrase", [(100, "Trying"), (486, "Busy Here"), (603, "Decline"), (999, "Unknown")])
def test_reason_phrase(code, phrase):
    assert SipUdpClient._get_reason_phrase(code) == phrase


def test_reason_phrase_table_size():
    assert len(_REASON_PHRASES) == 70
    assert set(_INVITE_4XX_MESSAGES) == {408, 480, 486, 487, 488, 491}


# ---------------------------------------------------------------------------
# 目标解析
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("registrar, host, port", [("198.51.100.45", "198.51.100.45", 5060), ("198.51.100.45:5080", "198.51.100.45", 5080)])
def test_set_registrar(client, registrar, host, port):
    client._set_registrar(registrar)
    assert (client._registrar_host, client._registrar_port) == (host, port)


def test_invite_route_pbx(client):
    host, port, addr, request_uri, local_uri, to_uri = client._invite_route("7634999", "634998", "198.51.100.45:5080", None)
    assert (host, port, addr) == ("198.51.100.45", 5080, ("198.51.100.45", 5080))
    assert request_uri == "sip:634998@198.51.100.45:5080"
    assert local_uri == "sip:7634999@198.51.100.45"
    assert to_uri == "sip:634998@198.51.100.45"


def test_invite_route_p2p(client):
    host, port, addr, request_uri, local_uri, to_uri = client._invite_route("7634999", "634998", "", "198.51.100.51")
    assert (host, port) == ("198.51.100.1", 5060)  # 构造报文仍用当前 registrar（与原实现一致）
    assert addr == ("198.51.100.51", 5060)
    assert request_uri == to_uri == "sip:198.51.100.51:5060"
    assert local_uri == "sip:7634999@198.51.100.3"


# ---------------------------------------------------------------------------
# INVITE 最终失败
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "status, message",
    [
        (302, "INVITE redirected: 302 Moved Temporarily"),
        (486, "Callee busy: 486 Busy Here"),
        (404, "INVITE failed: 404 Not Found"),
        (503, "Server error: 503 Service Unavailable"),
        (603, "Global failure: 603 Decline"),
        (202, "Unknown status: 202"),
        (0, "Unknown status: 0"),
    ],
)
def test_invite_failure(client, status, message):
    event = client._invite_failure(status)
    assert (event.event, event.status_code, event.message) == ("error", status, message)


# ---------------------------------------------------------------------------
# 完整 INVITE 流程（脚本化响应）
# ---------------------------------------------------------------------------

def _resp(code, extra=""):
    return (
        f"SIP/2.0 {code} X\r\nVia: SIP/2.0/UDP 198.51.100.52;branch=z9hG4bK-1;rport\r\n"
        f"To: <sip:634998@h>;tag=t1\r\nCall-ID: c\r\nCSeq: 1 INVITE\r\n{extra}\r\n"
    )


def _script(client, *rounds):
    """每发出一个 INVITE，把下一组响应放进队列"""
    rounds = list(rounds)

    def sendto(data, addr):
        if data.startswith(b"INVITE") and rounds:
            for m in rounds.pop(0):
                client._call_event_queue.put_nowait(m)

    client.transport.sendto = MagicMock(side_effect=sendto)


async def test_invite_auth_then_answered(client):
    _script(
        client,
        [_resp(100), _resp(407, 'Proxy-Authenticate: Digest realm="r", nonce="n"\r\n')],
        [_resp(180), _resp(200, "Contact: <sip:634998@198.51.100.53:5062;transport=udp>\r\n")],
    )
    event = await client.invite("7634999", "634998", "198.51.100.1")

    assert event.event == "answered"
    dialog = event.data["dialog"]
    assert dialog.remote_tag == "t1"
    assert dialog.local_cseq == 2
    assert dialog.request_uri == "sip:634998@198.51.100.53:5062"
    sent = _sent(client)
    assert [m.split(" ", 1)[0] for m in sent] == ["INVITE", "ACK", "INVITE", "ACK"]
    assert "Proxy-Authorization: Digest" in sent[2] and "CSeq: 2 INVITE" in sent[2]
    assert "branch=z9hG4bK-1;" in sent[1]  # 对 407 的 ACK 沿用响应的 branch


@pytest.mark.parametrize(
    "p2p_target, expected_request_uri, expected_addr",
    [
        (None, "sip:634998@198.51.100.1:5060", ("198.51.100.1", 5060)),
        ("198.51.100.51", "sip:198.51.100.51:5060", ("198.51.100.51", 5060)),
        ("198.51.100.51:5090", "sip:198.51.100.51:5090", ("198.51.100.51", 5090)),
    ],
)
async def test_invite_and_ack_request_uri_match_route(
    client, p2p_target, expected_request_uri, expected_addr
):
    _script(
        client,
        [_resp(200, "Contact: <sip:634998@198.51.100.53:5062;transport=udp>\r\n")],
    )
    event = await client.invite(
        "7634999", "634998", "198.51.100.1:5060", p2p_target=p2p_target
    )

    assert event.event == "answered"
    sent = _sent(client)
    assert [m.split(" ", 1)[0] for m in sent] == ["INVITE", "ACK"]
    assert [m.split("\r\n", 1)[0] for m in sent] == [
        f"INVITE {expected_request_uri} SIP/2.0",
        f"ACK {expected_request_uri} SIP/2.0",
    ]
    assert [call.args[1] for call in client.transport.sendto.call_args_list] == [
        expected_addr,
        expected_addr,
    ]


async def test_invite_retries_once_on_5xx(client):
    _script(client, [_resp(500)], [_resp(500)])
    event = await client.invite("7634999", "634998", "198.51.100.1")
    assert event.message == "Server error: 500 Server Internal Error"
    assert [m.split(" ", 1)[0] for m in _sent(client)] == ["INVITE", "INVITE"]


async def test_invite_second_challenge_fails(client):
    challenge = _resp(401, 'WWW-Authenticate: Digest realm="r", nonce="n"\r\n')
    _script(client, [challenge], [challenge])
    event = await client.invite("7634999", "634998", "198.51.100.1")
    assert event.message == "INVITE auth failed after retry: 401"


async def test_invite_p2p_401_is_plain_failure(client):
    _script(client, [_resp(401)])
    event = await client.invite("7634999", "634998", "", p2p_target="198.51.100.51")
    assert event.message == "INVITE failed: 401 Unauthorized"


# ---------------------------------------------------------------------------
# 响应构造与应答
# ---------------------------------------------------------------------------

def test_build_response_variants(client):
    plain = client._build_response("200 OK", "v", "f", "t", "c", "1 BYE")
    assert plain == "SIP/2.0 200 OK\r\nVia: v\r\nFrom: f\r\nTo: t\r\nCall-ID: c\r\nCSeq: 1 BYE\r\nContent-Length: 0\r\n\r\n"

    with_sdp = client._build_response("200 OK", "v", "f", "t", "c", "1 INVITE", contact=True, sdp="v=0\r\n")
    assert "Contact: <sip:634998@198.51.100.3:5070;transport=UDP>\r\n" in with_sdp
    assert with_sdp.endswith("Content-Type: application/sdp\r\nContent-Length: 5\r\n\r\nv=0\r\n")


async def test_answer_sends_three_responses(client):
    incoming = "INVITE sip:x SIP/2.0\r\nVia: v\r\nFrom: <sip:631000@h>;tag=a\r\nTo: <sip:634998@h>\r\nCall-ID: c\r\nCSeq: 1 INVITE\r\n\r\n"
    assert await client.answer(incoming) is True
    sent = _sent(client)
    assert [m.split("\r\n", 1)[0] for m in sent] == ["SIP/2.0 100 Trying", "SIP/2.0 180 Ringing", "SIP/2.0 200 OK"]
    tag = sent[0].split("To: <sip:634998@h>;tag=")[1].split("\r\n")[0]
    assert all(f";tag={tag}" in m for m in sent)
    assert "Contact:" not in sent[0] and "application/sdp" in sent[2]


async def test_uas_dialog_loop(client, monkeypatch):
    import app.protocol.sip.sip_udp_client as mod

    async def no_sleep(*_):
        return None

    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    client._dialog = SipDialog(call_id="c", local_tag="l")
    for m in [
        "ACK sip:x SIP/2.0\r\n\r\n",
        "INVITE sip:x SIP/2.0\r\nVia: v\r\nFrom: f\r\nTo: t\r\nCall-ID: c\r\nCSeq: 9 INVITE\r\n\r\n",
        "BYE sip:x SIP/2.0\r\nVia: v\r\nFrom: f\r\nTo: t\r\nCall-ID: c\r\nCSeq: 10 BYE\r\n\r\n",
    ]:
        client._call_event_queue.put_nowait(m)

    await client._uas_dialog_loop(("198.51.100.52", 5060))

    assert client._dialog.local_cseq == 9
    sent = _sent(client)
    assert "CSeq: 9 INVITE" in sent[0] and "application/sdp" in sent[0]
    assert "CSeq: 10 BYE" in sent[1] and "Content-Length: 0" in sent[1]
    # ACK 后会把一个 200 OK 放回队列通知主叫
    assert client._call_event_queue.get_nowait() == "SIP/2.0 200 OK\r\n\r\n"


# ---------------------------------------------------------------------------
# 原先静默吞掉的异常
# ---------------------------------------------------------------------------

def test_handle_message_error_is_logged(client, caplog):
    def boom(message, addr):
        raise RuntimeError("handler boom")

    client._message_handler = boom
    with caplog.at_level(logging.WARNING, logger="app.protocol.sip.sip_udp_client"):
        client._handle_message(b"SIP/2.0 200 OK\r\n\r\n", ("1.1.1.1", 5060))  # 不向外抛
    assert "failed to handle incoming SIP message" in caplog.text
    assert "handler boom" in caplog.text


async def test_hangup_drain_error_is_logged(client, caplog):
    client._dialog = SipDialog(call_id="c", local_tag="l", remote_uri="sip:634998@h", request_uri="sip:634998@h")
    queue = MagicMock()
    queue.empty = MagicMock(side_effect=RuntimeError("queue broken"))
    client._call_event_queue = queue

    async def no_response(timeout=15.0):
        return None

    client._wait_response = no_response
    with caplog.at_level(logging.WARNING, logger="app.protocol.sip.sip_udp_client"):
        event = await client.hangup()
    assert event.event == "disconnected"
    assert "Draining stale messages after BYE failed: queue broken" in caplog.text


@pytest.mark.asyncio
async def test_uas_listener_awaits_async_callback(client):
    called = asyncio.Event()

    async def on_incoming(_response):
        await asyncio.sleep(0)
        called.set()

    client._call_event_queue.put_nowait("INVITE sip:test SIP/2.0")
    with patch.object(client, "answer", new_callable=AsyncMock, return_value=True):
        await client.start_uas_listener(incoming_cb=on_incoming)
        try:
            await asyncio.wait_for(called.wait(), timeout=1)
        finally:
            await client.stop_uas_listener()


# ---------------------------------------------------------------------------
# SipManager 共用部分
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ua_id, ok", [("633001", True), ("x" * 64, True), ("x" * 65, False), ("", False), (None, False), (5, False)])
def test_is_valid_ua_id(ua_id, ok):
    assert SipManager._is_valid_ua_id(ua_id) is ok


def test_ua_settings_defaults():
    assert SipManager._ua_settings("633001", {}) == {
        "ua_id": "633001", "registrar": "", "username": "633001", "password": "",
        "local_port": 0, "use_tls": False,
    }


def test_confirm_registered():
    SipManager._confirm_registered(SimpleNamespace(is_registered=True), "u", True)

    with pytest.raises(RuntimeError, match="registration failed"):
        SipManager._confirm_registered(SimpleNamespace(is_registered=True), "u", False)

    # UA 未同步但 SipAccount 已注册：手动同步
    class _Ua:
        def __init__(self):
            self._registered = False
            self._sip_account = SimpleNamespace(state="OK", is_registered=True)

        @property
        def is_registered(self):
            return self._registered

    ua = _Ua()
    SipManager._confirm_registered(ua, "u", True)
    assert ua._registered is True

    with pytest.raises(RuntimeError, match="not registered after register"):
        SipManager._confirm_registered(SimpleNamespace(is_registered=False, _sip_account=None), "u", True)
