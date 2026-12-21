"""
Acceptance Test: Basic Call against Real IPPBX Device

TDD: RED → GREEN → REFACTOR

Tests the full SIP call flow:
1. Register callee (7634998) with UAS auto-answer mode
2. Register caller (7634999)
3. Caller dials callee's phone number (634999 -> 634998)
4. Callee auto-answers via UAS mode
5. Caller confirms 200 OK
6. Hangup via BYE

Target Device: 198.51.100.1:5060

注意: 本文件所有测试需要真实 IPPBX 设备可达。
默认使用 @pytest.mark.acceptance 标记，CI 中通过 -m "not acceptance" 跳过。
本地手动运行: pytest tests/acceptance/test_basic_call_real_device.py -m acceptance -xvs
"""

import asyncio
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import pytest

from app.protocol.sip.sip_udp_client import SipUdpClient

_reg = os.getenv("IPPBX_SIP_REGISTRAR", "")
REGISTRAR = os.getenv("IPPBX_REGISTRAR", (_reg.split(",")[0].strip() + ":5060") if _reg else "198.51.100.6:5060")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# Test configuration — 从环境变量读取，支持不同测试环境
# 默认使用设备上真实存在的账号（481000/481001），可通过环境变量覆盖
CALLER_ACCT = os.getenv("IPPBX_CALLER_ACCT", "481000")
CALLER_NUM = os.getenv("IPPBX_CALLER_NUM", "481000")
CALLEE_ACCT = os.getenv("IPPBX_CALLEE_ACCT", "481001")
CALLEE_NUM = os.getenv("IPPBX_CALLEE_NUM", "481001")
PASSWORD = os.getenv("IPPBX_PASSWORD", "ExampleSipPass01")
CALL_DURATION = int(os.getenv("IPPBX_CALL_DURATION", "2"))


def _device_reachable() -> bool:
    """检查 IPPBX 设备是否可达（快速 TCP 探测）"""
    import socket

    host, port = REGISTRAR.split(":")
    try:
        with socket.create_connection((host, int(port)), timeout=2):
            return True
    except (OSError, ValueError):
        return False


# 整个模块级别跳过：设备不可达时自动跳过所有测试
pytestmark = pytest.mark.skipif(
    not _device_reachable(),
    reason=f"IPPBX device {REGISTRAR} not reachable — skipping acceptance tests",
)


class TestBasicCallRealDevice:
    """Basic call tests against real IPPBX device."""

    @pytest.mark.acceptance
    @pytest.mark.asyncio
    async def test_register_callee(self):
        """Register callee with real IPPBX."""
        client = SipUdpClient()
        try:
            result = await client.register(CALLEE_ACCT, PASSWORD, REGISTRAR)
            assert result is True
            assert client.is_registered is True
        finally:
            await client.close()

    @pytest.mark.acceptance
    @pytest.mark.asyncio
    async def test_register_caller(self):
        """Register caller with real IPPBX."""
        client = SipUdpClient()
        try:
            result = await client.register(CALLER_ACCT, PASSWORD, REGISTRAR)
            assert result is True
            assert client.is_registered is True
        finally:
            await client.close()

    @pytest.mark.acceptance
    @pytest.mark.asyncio
    async def test_register_both(self):
        """Register both accounts simultaneously."""
        c1 = SipUdpClient()
        c2 = SipUdpClient()
        try:
            r1, r2 = await asyncio.gather(
                c1.register(CALLER_ACCT, PASSWORD, REGISTRAR),
                c2.register(CALLEE_ACCT, PASSWORD, REGISTRAR),
            )
            assert r1 and r2
        finally:
            await asyncio.gather(c1.close(), c2.close())

    @pytest.mark.acceptance
    @pytest.mark.asyncio
    async def test_basic_call_full_flow(self):
        """
        Full call flow test:
        Register caller + callee (UAS mode) -> INVITE -> 200 OK -> ACK -> BYE
        """
        caller = SipUdpClient()
        callee = SipUdpClient()
        success = False

        try:
            # Step 1: Register callee first, enable UAS auto-answer
            logger.info("=== Registering callee (UAS mode) ===")
            assert await callee.register(CALLEE_ACCT, PASSWORD, REGISTRAR)
            await callee.enable_uas_mode()
            logger.info("  Callee registered + UAS mode enabled")

            # Step 2: Register caller
            logger.info("=== Registering caller ===")
            assert await caller.register(CALLER_ACCT, PASSWORD, REGISTRAR)
            logger.info("  Caller registered")

            # Brief wait for registrations to settle
            await asyncio.sleep(0.5)

            # Step 3: Place call
            logger.info("=== Calling %s ===", CALLEE_NUM)
            invite_result = await caller.invite(CALLER_ACCT, CALLEE_NUM, REGISTRAR)

            assert (
                invite_result.event == "answered"
            ), f"Call not answered: event={invite_result.event}, status={invite_result.status_code}, msg={invite_result.message}"
            assert invite_result.status_code == 200

            logger.info("  Call established (200 OK + ACK)")

            # Step 4: Call in progress
            logger.info("=== Call in progress (%ss) ===", CALL_DURATION)
            await asyncio.sleep(CALL_DURATION)

            # Step 5: Hangup
            logger.info("=== Hanging up ===")
            bye_result = await caller.hangup()

            assert bye_result.event in (
                "disconnected",
                "bye",
            ), f"BYE failed: {bye_result.event} - {bye_result.message}"

            success = True
            logger.info("  Call terminated successfully")

        finally:
            await callee.disable_uas_mode()
            await asyncio.gather(caller.close(), callee.close())

        assert success, "Basic call flow failed"


@pytest.mark.acceptance
@pytest.mark.asyncio
async def test_quick_health_check():
    """Quick health check: register one account."""
    client = SipUdpClient()
    try:
        result = await client.register(CALLER_ACCT, PASSWORD, REGISTRAR)
        assert result, "Health check registration failed"
        logger.info("Health check: PASS")
    finally:
        await client.close()


if __name__ == "__main__":

    async def main():
        logger.info("=" * 60)
        logger.info("IPPBX Basic Call END-TO-END Test")
        logger.info("Target: %s", REGISTRAR)
        logger.info("Caller: %s (dial %s)", CALLER_ACCT, CALLER_NUM)
        logger.info("Callee: %s (dial %s)", CALLEE_ACCT, CALLEE_NUM)
        logger.info("=" * 60)

        caller = SipUdpClient()
        callee = SipUdpClient()
        success = False

        try:
            # Register callee with UAS mode
            logger.info("1. Registering callee...")
            assert await callee.register(CALLEE_ACCT, PASSWORD, REGISTRAR)
            await callee.enable_uas_mode()
            logger.info("   Callee registered and listening")

            # Register caller
            logger.info("2. Registering caller...")
            assert await caller.register(CALLER_ACCT, PASSWORD, REGISTRAR)
            logger.info("   Caller registered")

            await asyncio.sleep(1)

            # Place call
            logger.info("3. Calling %s...", CALLEE_NUM)
            invite_result = await caller.invite(CALLER_ACCT, CALLEE_NUM, REGISTRAR)

            if invite_result.event != "answered":
                logger.error(
                    "   FAIL: %s (%s)", invite_result.event, invite_result.message
                )
                return 1

            logger.info("   Call answered: 200 OK")
            await asyncio.sleep(CALL_DURATION)

            # Hangup
            logger.info("4. Hanging up...")
            await caller.hangup()
            logger.info("   Call terminated")

            success = True
        except Exception as e:
            logger.error("Error: %s", e)
            import traceback

            traceback.print_exc()
            return 1
        finally:
            await callee.disable_uas_mode()
            await asyncio.gather(caller.close(), callee.close())

        logger.info("\n" + "=" * 40)
        logger.info("RESULT: PASSED" if success else "RESULT: FAILED")
        logger.info("=" * 40)
        return 0 if success else 1

    sys.exit(asyncio.run(main()))
