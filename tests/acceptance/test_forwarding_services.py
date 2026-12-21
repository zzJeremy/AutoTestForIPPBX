"""
补充业务 — 呼叫前转集成测试

三类场景（依据用户需求 + J06 IM IPPBX 使用说明书）：
1. 无条件前转: A 拨 B，呼叫被转移到 C
2. 无应答前转: A 拨 B，B 振铃不摘机直到超时，呼叫转移到 C
3. 遇忙前转: A 先呼叫 FXS 话机 B(481000)，振铃过程中 C 拨 B，呼叫转移到 D

流程：网管开通 → 一键应用 → 查 num_business 表校验开通 → 真实 SIP 呼叫验证前转发生 → 清理。

标记 @pytest.mark.device：真实设备对接测试，CI 默认跳过（禁止 mock 设备）。
配置来自 tests/acceptance/conftest.py（账号/B 号码/超时/网管信息）。
"""

import asyncio
import logging

import pytest

from app.capabilities.forwarding_config import (
    close_forward_via_web,
    open_forward_via_web,
)
from app.protocol.sip.sip_udp_client import SipUdpClient
from tests.acceptance.conftest import (
    ACC_A,
    ACC_C,
    ACC_D,
    FXS_B,
    IPPBX_WEB_PASSWORD,
    IPPBX_WEB_URL,
    IPPBX_WEB_USER,
    NO_ANSWER_TIMEOUT,
    NUM_C,
    NUM_D,
    REGISTRAR,
    TEST_PASSWORD,
)

logger = logging.getLogger(__name__)


async def _register(client: SipUdpClient, account: str) -> None:
    assert await client.register(account, TEST_PASSWORD, REGISTRAR), (
        f"账号 {account} 注册失败"
    )


async def _ensure_forward_db(
    device_db, number: str, forward_type: str, target: str
) -> None:
    """校验 num_business 表中前转已正确开通"""
    ok = await device_db.is_forward_enabled(number, forward_type, target)
    assert ok, (
        f"前转未正确开通: number={number}, type={forward_type}, "
        f"期望 target={target}（请检查 num_business 表）"
    )


async def _open_and_verify(
    ippbx_web, device_db, forward_type: str, target: str
) -> None:
    """网管开通前转 + 一键应用 + 查库校验"""
    open_result = await open_forward_via_web(
        plugin=ippbx_web,
        number=FXS_B,
        forward_type=forward_type,
        target=target,
        ippbx_url=IPPBX_WEB_URL,
        ippbx_user=IPPBX_WEB_USER,
        ippbx_password=IPPBX_WEB_PASSWORD,
    )
    logger.info("网管开通结果: %s", open_result)
    assert open_result.get("one_click_apply") == "applied", "一键应用未生效"
    await _ensure_forward_db(device_db, FXS_B, forward_type, target)


async def _cleanup_forward(ippbx_web, device_db, forward_type: str) -> None:
    try:
        await close_forward_via_web(
            plugin=ippbx_web,
            number=FXS_B,
            forward_type=forward_type,
            ippbx_url=IPPBX_WEB_URL,
            ippbx_user=IPPBX_WEB_USER,
            ippbx_password=IPPBX_WEB_PASSWORD,
            device_db=device_db,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("清理前转失败（可忽略）: %s", e)


async def _call_and_expect_forward(
    caller: SipUdpClient,
    caller_account: str,
    callee_number: str,
    forward_target_client: SipUdpClient,
    forward_target_account: str,
    wait_timeout: float = 30.0,
) -> bool:
    """
    主叫 caller 呼叫 callee_number（应为 FXS B），期望呼叫被前转到
    forward_target_client（C/D）。C/D 侧启动 UAS 监听并自动应答，
    若收到 INVITE 并接通即视为前转成功。
    """
    received = asyncio.Event()

    async def _on_incoming(_resp: str) -> None:
        received.set()

    await forward_target_client.start_uas_listener(incoming_cb=_on_incoming)
    try:
        # 主叫发起呼叫（B 振铃/前转由设备处理，主叫侧可能收到 180 或直接转 C）
        invite_task = asyncio.create_task(
            caller.invite(caller_account, callee_number, REGISTRAR)
        )
        try:
            await asyncio.wait_for(received.wait(), timeout=wait_timeout)
        except asyncio.TimeoutError:
            invite_task.cancel()
            return False
        # 前转目标(C/D)收到 INVITE，自动应答
        await asyncio.sleep(1.0)
        # 给主叫一点时间完成与 C/D 的 ACK/媒体建立
        try:
            await asyncio.wait_for(invite_task, timeout=10.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        return True
    finally:
        await forward_target_client.stop_uas_listener()


@pytest.mark.device
@pytest.mark.asyncio
async def test_unconditional_forward(ippbx_web, device_db):
    """
    无条件前转: A 拨 B(481000)，呼叫被转移到 C。
    B 为 FXS 话机，不启用 UAS 应答；设备按无条件前转直接转 C。
    """
    a = SipUdpClient()
    c = SipUdpClient()
    try:
        await _register(a, ACC_A)
        await _register(c, ACC_C)

        # 网管开通无条件前转: B -> C
        await _open_and_verify(ippbx_web, device_db, "unconditional", NUM_C)

        forwarded = await _call_and_expect_forward(
            caller=a,
            caller_account=ACC_A,
            callee_number=FXS_B,
            forward_target_client=c,
            forward_target_account=ACC_C,
        )
        assert forwarded, "无条件前转失败：C 未收到转移呼叫"
    finally:
        await _cleanup_forward(ippbx_web, device_db, "unconditional")
        await asyncio.gather(a.close(), c.close())


@pytest.mark.device
@pytest.mark.asyncio
async def test_no_answer_forward(ippbx_web, device_db):
    """
    无应答前转: A 拨 B(481000)，B 振铃不摘机直到超时，呼叫转移到 C。
    等待时间需 >= 设备"无应答前转触发时间"（NO_ANSWER_TIMEOUT）。
    """
    a = SipUdpClient()
    c = SipUdpClient()
    try:
        await _register(a, ACC_A)
        await _register(c, ACC_C)

        await _open_and_verify(ippbx_web, device_db, "no_answer", NUM_C)

        # 等待时间需覆盖无应答超时 + 前转建立
        forwarded = await _call_and_expect_forward(
            caller=a,
            caller_account=ACC_A,
            callee_number=FXS_B,
            forward_target_client=c,
            forward_target_account=ACC_C,
            wait_timeout=NO_ANSWER_TIMEOUT + 15.0,
        )
        assert forwarded, "无应答前转失败：超时后 C 未收到转移呼叫"
    finally:
        await _cleanup_forward(ippbx_web, device_db, "no_answer")
        await asyncio.gather(a.close(), c.close())


@pytest.mark.device
@pytest.mark.asyncio
async def test_busy_forward(ippbx_web, device_db):
    """
    遇忙前转: A 先呼叫 FXS B(481000) 使其振铃/占用，振铃过程中 C 拨 B，
    设备判 B 忙，呼叫转移到 D。
    """
    a = SipUdpClient()
    c = SipUdpClient()
    d = SipUdpClient()
    try:
        await _register(a, ACC_A)
        await _register(c, ACC_C)
        await _register(d, ACC_D)

        await _open_and_verify(ippbx_web, device_db, "busy", NUM_D)

        # D 启动 UAS 监听（前转目标）
        received = asyncio.Event()

        async def _on_incoming(_resp: str) -> None:
            received.set()

        await d.start_uas_listener(incoming_cb=_on_incoming)

        # A 先呼叫 B（B 振铃/占用，不挂断）
        a_invite = asyncio.create_task(a.invite(ACC_A, FXS_B, REGISTRAR))
        # 等 B 开始振铃
        await asyncio.sleep(2.0)

        # 振铃过程中 C 拨 B，期望转 D
        c_invite = asyncio.create_task(c.invite(ACC_C, FXS_B, REGISTRAR))
        forwarded = False
        try:
            await asyncio.wait_for(received.wait(), timeout=30.0)
            forwarded = True
        except asyncio.TimeoutError:
            forwarded = False
        finally:
            await d.stop_uas_listener()
            # 收尾：取消/等待主叫任务
            for t in (a_invite, c_invite):
                if not t.done():
                    t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

        assert forwarded, "遇忙前转失败：D 未收到转移呼叫"
    finally:
        await _cleanup_forward(ippbx_web, device_db, "busy")
        await asyncio.gather(a.close(), c.close(), d.close())
