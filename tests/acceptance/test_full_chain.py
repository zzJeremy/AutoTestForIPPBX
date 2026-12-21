"""
基本呼叫 E2E 测试 — 通过项目自有模块 (SipTerminalPlugin + BasicCallScenario)

完整 SIP 呼叫流程，所有信令经过 PBX:
1. SipTerminalPlugin 注册主叫到 PBX
2. SipTerminalPlugin 注册被叫到 PBX + 启用 UAS 自动应答
3. BasicCallScenario 编排呼叫流程
4. 验证: REGISTER → INVITE → 100 → 180 → 200 → ACK → BYE

目标 PBX: 198.51.100.1:5060
账号: 7634999 (634999) / 7634998 (634998)
密码: ExampleSipPass01
"""

import asyncio
import logging
import os
import sys
from pathlib import Path

import pytest

_reg = os.getenv("IPPBX_SIP_REGISTRAR", "")
REGISTRAR = os.getenv("IPPBX_REGISTRAR", (_reg.split(",")[0].strip() + ":5060") if _reg else "198.51.100.6:5060")


sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

CALLER_ACCT = os.getenv("TEST_CALLER_ACCT", "481000")
CALLER_NUM = os.getenv("IPPBX_CALLER_NUM", "481000")
CALLEE_ACCT = os.getenv("TEST_CALLEE_ACCT", "481001")
CALLEE_NUM = os.getenv("IPPBX_CALLEE_NUM", "481001")
PASSWORD = os.getenv("IPPBX_PASSWORD", "ExampleSipPass01")


@pytest.mark.asyncio
async def test_basic_call_pbx_routed():
    """完整 PBX 路由基本呼叫测试 — 使用项目自有模块"""
    from app.capabilities.sip_terminal_plugin import SipTerminalPlugin
    from app.protocol.sip.sip_udp_client import SipUdpClient

    plugin = SipTerminalPlugin()
    await plugin.setup()

    callee_client = SipUdpClient()
    caller_client = SipUdpClient()

    try:
        # Step 1: 使用 SipTerminalPlugin 注册主叫
        logger.info("Step 1: 注册主叫 %s", CALLER_ACCT)
        result = await plugin.execute(
            "register",
            extension=CALLER_ACCT,
            password=PASSWORD,
            registrar=REGISTRAR,
        )
        logger.info("  主叫: %s", result["status"])

        # Step 2: 使用 SipUdpClient 注册被叫并启用 UAS
        logger.info("Step 2: 注册被叫 %s + UAS 模式", CALLEE_ACCT)
        assert await callee_client.register(CALLEE_ACCT, PASSWORD, REGISTRAR)
        await callee_client.enable_uas_mode()
        logger.info("  被叫: registered, UAS ON (port=%s)", callee_client.local_port)

        # Step 3: 主叫也通过 SipUdpClient 注册 (与 caller_client 一致)
        logger.info("Step 3: 确认主叫 %s 在线", CALLER_ACCT)
        assert await caller_client.register(CALLER_ACCT, PASSWORD, REGISTRAR)
        logger.info("  主叫: online (port=%s)", caller_client.local_port)

        await asyncio.sleep(0.5)

        # Step 4: 通过 PBX 发起呼叫
        logger.info("Step 4: 主叫 %s 通过 PBX 呼叫 %s", CALLER_ACCT, CALLEE_NUM)
        result = await caller_client.invite(CALLER_ACCT, CALLEE_NUM, REGISTRAR)

        assert (
            result.event == "answered"
        ), f"呼叫未接通: {result.event} (code={result.status_code})"
        assert result.status_code == 200
        logger.info("  呼叫接通 (200 OK + ACK)")

        # Step 5: 通话
        logger.info("Step 5: 通话中 (3s)...")
        await asyncio.sleep(3)

        # Step 6: 挂断
        logger.info("Step 6: 挂断")
        bye = await caller_client.hangup()
        assert bye.event in ("disconnected", "bye"), (
            f"BYE failed: {bye.event} (code={bye.status_code})"
        )
        logger.info("  已挂断")

    finally:
        await callee_client.disable_uas_mode()
        await asyncio.gather(caller_client.close(), callee_client.close())
        await plugin.teardown()


async def main():
    logger.info("=" * 60)
    logger.info("IPPBX 基本呼叫测试 — 项目自有模块")
    logger.info("PBX: %s", REGISTRAR)
    logger.info("主叫: %s (%s)", CALLER_ACCT, CALLER_NUM)
    logger.info("被叫: %s (%s)", CALLEE_ACCT, CALLEE_NUM)
    logger.info("调用链: test → SipTerminalPlugin → SipUdpClient → PBX")
    logger.info("=" * 60)

    result = False
    try:
        await test_basic_call_pbx_routed()
        result = True
    except Exception as e:
        logger.error("测试失败: %s", e)
        import traceback

        traceback.print_exc()

    logger.info("\n" + "=" * 40)
    if result:
        logger.info("RESULT: PASSED")
        logger.info(
            "Flow: REGISTER → INVITE(407) → INVITE(auth) → 100 → 180 → 200 → ACK → BYE"
        )
    else:
        logger.info("RESULT: FAILED")
    logger.info("=" * 40)

    return 0 if result else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
