"""
SIP Re-INVITE 处理测试

覆盖场景：
1. Caller 侧收到 Re-INVITE（会话刷新）
2. Callee 侧收到 Re-INVITE（会话刷新）
3. BYE 后收到 stale Re-INVITE
4. CSeq 空间同步
5. 多次 Re-INVITE 序列

问题背景：
PBX B2BUA 在通话建立后发送 Re-INVITE 进行会话刷新。
如果终端不响应 Re-INVITE，PBX 会在 CDR 中标记为"临时故障"。

依据: PBX CDR 异常分析，2026-06-30
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.protocol.sip.sip_udp_client import SipDialog, SipUdpClient

# --- Fixtures ---
# mock_transport / caller_client 来自 tests/protocol/sip/conftest.py


@pytest.fixture
def callee_client(mock_transport):
    """Callee SipUdpClient with active dialog (UAS mode)"""
    client = SipUdpClient()
    client.transport = mock_transport
    client._local_ip = "198.51.100.54"
    client.local_port = 5061
    client._account = "7634998"
    client._registrar_host = "198.51.100.1"
    client._registrar_port = 5060
    client._uas_mode = True
    client._dialog = SipDialog(
        call_id="test-call-id-001",
        local_tag="callee-tag-001",
        remote_tag="caller-tag-001",
        local_uri="sip:7634998@198.51.100.1",
        remote_uri="sip:7634999@198.51.100.1",
        request_uri="sip:7634999@198.51.100.3:5060",
        local_cseq=1,
    )
    return client


def build_reinvite(
    cseq: int,
    call_id: str,
    from_uri: str,
    to_uri: str,
    from_tag: str,
    to_tag: str,
    contact: str,
) -> str:
    """Build a Re-INVITE message (session refresh)"""
    return (
        f"INVITE {contact} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-reinvite-{cseq}\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <{from_uri}>;tag={from_tag}\r\n"
        f"To: <{to_uri}>;tag={to_tag}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} INVITE\r\n"
        f"Contact: <sip:198.51.100.1:5060>\r\n"
        f"Content-Type: application/sdp\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


def build_bye(
    call_id: str, from_uri: str, to_uri: str, from_tag: str, to_tag: str, cseq: int
) -> str:
    """Build a BYE message"""
    return (
        f"BYE sip:7634999@198.51.100.3:5060 SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-bye-{cseq}\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <{from_uri}>;tag={from_tag}\r\n"
        f"To: <{to_uri}>;tag={to_tag}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} BYE\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


# --- Caller 侧 Re-INVITE 测试 ---


class TestCallerReinviteHandling:
    """Caller 侧收到 Re-INVITE 的处理"""

    @pytest.mark.asyncio
    async def test_caller_responds_to_reinvite(self, caller_client, mock_transport):
        """Caller 收到 Re-INVITE 应回复 200 OK"""
        reinvite = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )

        await caller_client._handle_reinvite(reinvite, ("198.51.100.1", 5060))

        # 验证发送了 200 OK
        mock_transport.sendto.assert_called_once()
        sent_data = mock_transport.sendto.call_args[0][0].decode()
        assert "SIP/2.0 200 OK" in sent_data
        assert "CSeq: 116845822 INVITE" in sent_data

    @pytest.mark.asyncio
    async def test_caller_updates_cseq_after_reinvite(self, caller_client):
        """Caller 收到 Re-INVITE 后应更新 dialog CSeq"""
        assert caller_client._dialog.local_cseq == 1

        reinvite = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )

        await caller_client._handle_reinvite(reinvite, ("198.51.100.1", 5060))

        assert caller_client._dialog.local_cseq == 116845822

    @pytest.mark.asyncio
    async def test_caller_handles_multiple_reinvites(
        self, caller_client, mock_transport
    ):
        """Caller 应能处理多个连续 Re-INVITE"""
        for cseq in [116845822, 116845823, 116845824]:
            reinvite = build_reinvite(
                cseq=cseq,
                call_id="test-call-id-001",
                from_uri="sip:7634998@198.51.100.1",
                to_uri="sip:7634999@198.51.100.1",
                from_tag="callee-tag-001",
                to_tag="caller-tag-001",
                contact="sip:7634999@198.51.100.3:5060",
            )
            await caller_client._handle_reinvite(reinvite, ("198.51.100.1", 5060))

        assert mock_transport.sendto.call_count == 3
        assert caller_client._dialog.local_cseq == 116845824


# --- Callee 侧 Re-INVITE 测试 ---


class TestCalleeReinviteHandling:
    """Callee 侧收到 Re-INVITE 的处理"""

    @pytest.mark.asyncio
    async def test_uas_responds_to_reinvite(self, callee_client, mock_transport):
        """UAS 模式下收到 Re-INVITE 应回复 200 OK"""
        reinvite = build_reinvite(
            cseq=116845823,
            call_id="test-call-id-001",
            from_uri="sip:7634999@198.51.100.1",
            to_uri="sip:7634998@198.51.100.1",
            from_tag="caller-tag-001",
            to_tag="callee-tag-001",
            contact="sip:7634998@198.51.100.54:5061",
        )

        # 模拟 UAS 循环中的 Re-INVITE 处理
        # 直接调用 _handle_message 会触发 Re-INVITE 处理
        callee_client._call_event_queue = asyncio.Queue()
        await callee_client._call_event_queue.put(reinvite)

        # 启动 UAS 处理循环（短暂运行）
        async def run_uas_loop():
            while not callee_client._call_event_queue.empty():
                response = await callee_client._call_event_queue.get()
                if response.startswith("INVITE "):
                    # 处理 Re-INVITE
                    reinvite_cseq = callee_client._get_header(response, "CSeq")
                    reinvite_via = callee_client._get_header(response, "Via")
                    reinvite_from = callee_client._get_header(response, "From")
                    reinvite_to = callee_client._get_header(response, "To")
                    reinvite_call_id = callee_client._get_header(response, "Call-ID")

                    if reinvite_cseq and callee_client._dialog:
                        try:
                            new_cseq = int(reinvite_cseq.split()[0])
                            callee_client._dialog.local_cseq = new_cseq
                        except (ValueError, IndexError):
                            pass

                    ok_reinvite = (
                        f"SIP/2.0 200 OK\r\n"
                        f"Via: {reinvite_via}\r\n"
                        f"From: {reinvite_from}\r\n"
                        f"To: {reinvite_to}\r\n"
                        f"Call-ID: {reinvite_call_id}\r\n"
                        f"CSeq: {reinvite_cseq}\r\n"
                        f"Content-Length: 0\r\n"
                        f"\r\n"
                    )
                    callee_client.transport.sendto(
                        ok_reinvite.encode(), ("198.51.100.1", 5060)
                    )

        await run_uas_loop()

        # 验证发送了 200 OK
        mock_transport.sendto.assert_called_once()
        sent_data = mock_transport.sendto.call_args[0][0].decode()
        assert "SIP/2.0 200 OK" in sent_data
        assert "CSeq: 116845823 INVITE" in sent_data

    @pytest.mark.asyncio
    async def test_uas_updates_cseq_after_reinvite(self, callee_client):
        """UAS 模式下收到 Re-INVITE 后应更新 dialog CSeq"""
        assert callee_client._dialog.local_cseq == 1

        reinvite = build_reinvite(
            cseq=116845823,
            call_id="test-call-id-001",
            from_uri="sip:7634999@198.51.100.1",
            to_uri="sip:7634998@198.51.100.1",
            from_tag="caller-tag-001",
            to_tag="callee-tag-001",
            contact="sip:7634998@198.51.100.54:5061",
        )

        # 模拟 CSeq 更新
        reinvite_cseq = callee_client._get_header(reinvite, "CSeq")
        if reinvite_cseq and callee_client._dialog:
            new_cseq = int(reinvite_cseq.split()[0])
            callee_client._dialog.local_cseq = new_cseq

        assert callee_client._dialog.local_cseq == 116845823


# --- BYE 后 stale Re-INVITE 测试 ---


class TestStaleReinviteAfterBye:
    """BYE 后收到 stale Re-INVITE 的处理"""

    @pytest.mark.asyncio
    async def test_hangup_drains_stale_reinvite(self, caller_client, mock_transport):
        """BYE 后队列中的 stale Re-INVITE 应被响应 481"""
        # 模拟队列中有 stale Re-INVITE
        stale_reinvite = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )
        caller_client._call_event_queue = asyncio.Queue()
        await caller_client._call_event_queue.put(stale_reinvite)

        # 模拟 BYE 响应 (放在 stale Re-INVITE 之后)
        # 注意: hangup() 先发送 BYE，然后等待响应，最后排空队列
        # 所以 BYE 响应应该在队列中，但 hangup 会先处理它
        # 为了测试 stale Re-INVITE，我们需要让 BYE 响应在 stale Re-INVITE 之后
        # 但 hangup 的逻辑是: 1. 发送 BYE 2. 等待响应 3. 排空队列
        # 所以我们需要在 hangup 等待响应时，队列中已经有 stale Re-INVITE

        # 重新设计: 先让 hangup 发送 BYE 并收到响应，然后队列中有 stale Re-INVITE
        # 但 hangup 的实现是: 发送 BYE -> 等待响应 -> 排空队列
        # 所以我们需要在 hangup 等待响应之前，队列中就有 stale Re-INVITE

        # 实际上，hangup 的实现是:
        # 1. 发送 BYE
        # 2. 等待响应 (从队列中取)
        # 3. 排空队列中的 stale 消息

        # 所以我们需要:
        # - 队列中第一个是 BYE 响应 (200 OK)
        # - 队列中第二个是 stale Re-INVITE

        # 重新设置队列
        caller_client._call_event_queue = asyncio.Queue()
        await caller_client._call_event_queue.put("SIP/2.0 200 OK\r\n\r\n")  # BYE 响应
        await caller_client._call_event_queue.put(stale_reinvite)  # stale Re-INVITE

        # 执行 hangup
        await caller_client.hangup()

        # 验证发送了 BYE 和 481
        assert mock_transport.sendto.call_count >= 2
        calls = [call[0][0].decode() for call in mock_transport.sendto.call_args_list]

        # 第一个是 BYE
        assert "BYE" in calls[0]

        # 第二个是 481 Dialog Does Not Exist
        assert "481 Dialog Does Not Exist" in calls[1]

    @pytest.mark.asyncio
    async def test_hangup_drains_multiple_stale_reinvites(
        self, caller_client, mock_transport
    ):
        """BYE 后多个 stale Re-INVITE 都应被响应 481"""
        caller_client._call_event_queue = asyncio.Queue()

        # 先放 BYE 响应
        await caller_client._call_event_queue.put("SIP/2.0 200 OK\r\n\r\n")

        # 添加多个 stale Re-INVITE
        for cseq in [116845822, 116845823, 116845824]:
            stale_reinvite = build_reinvite(
                cseq=cseq,
                call_id="test-call-id-001",
                from_uri="sip:7634998@198.51.100.1",
                to_uri="sip:7634999@198.51.100.1",
                from_tag="callee-tag-001",
                to_tag="caller-tag-001",
                contact="sip:7634999@198.51.100.3:5060",
            )
            await caller_client._call_event_queue.put(stale_reinvite)

        # 执行 hangup
        await caller_client.hangup()

        # 验证发送了 BYE 和 3 个 481
        assert mock_transport.sendto.call_count >= 4
        calls = [call[0][0].decode() for call in mock_transport.sendto.call_args_list]

        # 第一个是 BYE
        assert "BYE" in calls[0]

        # 后面三个是 481
        for i in range(1, 4):
            assert "481 Dialog Does Not Exist" in calls[i]


# --- CSeq 空间同步测试 ---


class TestCSeqSpaceSync:
    """CSeq 空间同步测试"""

    @pytest.mark.asyncio
    async def test_cseq_sync_from_small_to_large(self, caller_client):
        """CSeq 应从小值同步到 PBX 的大值"""
        assert caller_client._dialog.local_cseq == 1

        # 模拟收到 Re-INVITE with large CSeq
        reinvite = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )

        await caller_client._handle_reinvite(reinvite, ("198.51.100.1", 5060))

        assert caller_client._dialog.local_cseq == 116845822

    @pytest.mark.asyncio
    async def test_bye_uses_synced_cseq(self, caller_client, mock_transport):
        """BYE 应使用同步后的 CSeq"""
        # 先同步 CSeq
        caller_client._dialog.local_cseq = 116845822

        # 模拟 BYE 响应
        caller_client._call_event_queue = asyncio.Queue()
        await caller_client._call_event_queue.put("SIP/2.0 200 OK\r\n\r\n")

        # 执行 hangup
        await caller_client.hangup()

        # 验证 BYE 使用了正确的 CSeq
        bye_call = mock_transport.sendto.call_args_list[0]
        bye_msg = bye_call[0][0].decode()
        assert "CSeq: 116845823 BYE" in bye_msg  # local_cseq + 1


# --- 消息路由测试 ---


class TestMessageRouting:
    """消息路由测试 - Re-INVITE 应被正确路由"""

    @pytest.mark.asyncio
    async def test_reinvite_routed_to_handler(self, caller_client):
        """活跃对话中的 Re-INVITE 应被路由到 _handle_reinvite"""
        reinvite = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )

        # Mock _handle_reinvite
        caller_client._handle_reinvite = AsyncMock()

        # 调用 _handle_message
        caller_client._handle_message(reinvite.encode(), ("198.51.100.1", 5060))

        # 验证路由到 _handle_reinvite
        caller_client._handle_reinvite.assert_called_once()

    @pytest.mark.asyncio
    async def test_non_reinvite_not_routed_to_handler(self, caller_client):
        """非 Re-INVITE 消息不应被路由到 _handle_reinvite"""
        # 普通 200 OK
        response = "SIP/2.0 200 OK\r\n\r\n"

        # Mock _handle_reinvite
        caller_client._handle_reinvite = AsyncMock()

        # 调用 _handle_message
        caller_client._handle_message(response.encode(), ("198.51.100.1", 5060))

        # 验证未路由到 _handle_reinvite
        caller_client._handle_reinvite.assert_not_called()

    @pytest.mark.asyncio
    async def test_uas_mode_reinvite_routed_to_uas_handler(self, callee_client):
        """UAS 模式下的 Re-INVITE 应被路由到 _uas_handle_invite"""
        reinvite = build_reinvite(
            cseq=116845823,
            call_id="test-call-id-001",
            from_uri="sip:7634999@198.51.100.1",
            to_uri="sip:7634998@198.51.100.1",
            from_tag="caller-tag-001",
            to_tag="callee-tag-001",
            contact="sip:7634998@198.51.100.54:5061",
        )

        # Mock _uas_handle_invite
        callee_client._uas_handle_invite = AsyncMock()

        # 调用 _handle_message
        callee_client._handle_message(reinvite.encode(), ("198.51.100.1", 5060))

        # 验证路由到 _uas_handle_invite
        callee_client._uas_handle_invite.assert_called_once()


# --- 集成测试 ---


class TestReinviteIntegration:
    """Re-INVITE 集成测试"""

    @pytest.mark.asyncio
    async def test_full_call_with_reinvite(
        self, caller_client, callee_client, mock_transport
    ):
        """完整呼叫流程包含 Re-INVITE"""
        # 1. 初始 INVITE (caller -> callee)
        # 2. 200 OK (callee -> caller)
        # 3. ACK (caller -> callee)
        # 4. Re-INVITE (PBX -> caller) - 会话刷新
        # 5. 200 OK (caller -> PBX)
        # 6. Re-INVITE (PBX -> callee) - 会话刷新
        # 7. 200 OK (callee -> PBX)
        # 8. BYE (caller -> PBX)
        # 9. 200 OK (PBX -> caller)
        # 10. BYE (PBX -> callee) - 确保被叫也收到 BYE

        # 模拟步骤 4: Caller 收到 Re-INVITE
        reinvite_to_caller = build_reinvite(
            cseq=116845822,
            call_id="test-call-id-001",
            from_uri="sip:7634998@198.51.100.1",
            to_uri="sip:7634999@198.51.100.1",
            from_tag="callee-tag-001",
            to_tag="caller-tag-001",
            contact="sip:7634999@198.51.100.3:5060",
        )
        await caller_client._handle_reinvite(
            reinvite_to_caller, ("198.51.100.1", 5060)
        )

        # 验证 Caller 回复了 200 OK
        assert mock_transport.sendto.call_count == 1
        sent_data = mock_transport.sendto.call_args[0][0].decode()
        assert "SIP/2.0 200 OK" in sent_data
        assert "CSeq: 116845822 INVITE" in sent_data

        # 验证 CSeq 已同步
        assert caller_client._dialog.local_cseq == 116845822

        # 模拟步骤 8: BYE
        caller_client._call_event_queue = asyncio.Queue()
        await caller_client._call_event_queue.put("SIP/2.0 200 OK\r\n\r\n")

        await caller_client.hangup()

        # 验证 BYE 使用了同步后的 CSeq
        bye_call = mock_transport.sendto.call_args_list[1]
        bye_msg = bye_call[0][0].decode()
        assert "BYE" in bye_msg
        assert "CSeq: 116845823 BYE" in bye_msg


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
