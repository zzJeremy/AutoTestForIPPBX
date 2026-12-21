"""
基本呼叫 E2E 测试 — PBX 路由模式

完整的 SIP 呼叫流程，所有信令和媒体均经过 PBX 转发:
1. 主叫注册到 PBX (digest auth)
2. 被叫注册到 PBX + 启用 UAS 自动应答
3. 主叫通过 PBX 发送 INVITE 到被叫号码
4. 被叫通过 PBX 返回 100/180/200
5. 主叫发送 ACK 确认
6. 通话建立
7. 主叫挂断 (BYE)

目标 PBX: 198.51.100.1:5060
测试账号: 7634999 / 7634998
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

# 测试配置（环境变量可覆盖，默认与其它 acceptance 用例保持一致）
CALLER_ACCT = os.getenv("TEST_CALLER_ACCT", "481000")
CALLER_NUM = os.getenv("IPPBX_CALLER_NUM", "481000")
CALLEE_ACCT = os.getenv("TEST_CALLEE_ACCT", "481001")
CALLEE_NUM = os.getenv("IPPBX_CALLEE_NUM", "481001")
PASSWORD = os.getenv("IPPBX_PASSWORD", "ExampleSipPass01")
CALL_DURATION = int(os.getenv("IPPBX_CALL_DURATION", "3"))  # 通话持续时间(秒)


async def run_basic_call_pbx_routed():
    """
    执行 PBX 路由的基本呼叫测试。

    Returns:
        True if call succeeded
    """
    from app.protocol.sip.sip_udp_client import SipUdpClient

    caller = SipUdpClient()
    callee = SipUdpClient()
    success = False

    try:
        # Step 1: 注册被叫 + 启用 UAS 自动应答
        logger.info("Step 1: 注册被叫 %s...", CALLEE_ACCT)
        assert await callee.register(
            CALLEE_ACCT, PASSWORD, REGISTRAR
        ), f"被叫 {CALLEE_ACCT} 注册失败"
        await callee.enable_uas_mode()
        logger.info("  被叫注册成功 (port=%s), UAS 模式已启用", callee.local_port)

        # Step 2: 注册主叫
        logger.info("Step 2: 注册主叫 %s...", CALLER_ACCT)
        assert await caller.register(
            CALLER_ACCT, PASSWORD, REGISTRAR
        ), f"主叫 {CALLER_ACCT} 注册失败"
        logger.info("  主叫注册成功 (port=%s)", caller.local_port)

        # 等待注册稳定
        await asyncio.sleep(0.5)

        # Step 3: 通过 PBX 发起呼叫
        logger.info("Step 3: 主叫 %s 通过 PBX 呼叫 %s...", CALLER_ACCT, CALLEE_NUM)
        result = await caller.invite(CALLER_ACCT, CALLEE_NUM, REGISTRAR)

        assert (
            result.event == "answered"
        ), f"呼叫未接通: event={result.event}, code={result.status_code}, msg={result.message}"
        assert result.status_code == 200, f"期望 200 OK, 实际 {result.status_code}"
        logger.info("  呼叫接通 (200 OK + ACK)")

        # Step 4: 通话持续
        logger.info("Step 4: 通话中 (%ss)...", CALL_DURATION)
        await asyncio.sleep(CALL_DURATION)

        # Step 5: 挂断
        logger.info("Step 5: 挂断...")
        bye_result = await caller.hangup()
        logger.info("  BYE 结果: %s", bye_result.event)
        success = True

    except Exception as e:
        logger.error("测试失败: %s", e)
        import traceback

        traceback.print_exc()

    finally:
        await callee.disable_uas_mode()
        await asyncio.gather(caller.close(), callee.close())

    return success


@pytest.mark.acceptance
@pytest.mark.asyncio
async def test_basic_call_pbx_routed():
    """pytest entry point for the real PBX-routed basic call."""
    assert await run_basic_call_pbx_routed(), "PBX-routed basic call failed"


async def main():
    logger.info("=" * 60)
    logger.info("IPPBX 基本呼叫测试 — PBX 路由模式")
    logger.info("PBX: %s", REGISTRAR)
    logger.info("主叫: %s (%s)", CALLER_ACCT, CALLER_NUM)
    logger.info("被叫: %s (%s)", CALLEE_ACCT, CALLEE_NUM)
    logger.info("=" * 60)

    result = await run_basic_call_pbx_routed()

    logger.info("\n" + "=" * 40)
    if result:
        logger.info("RESULT: PASSED")
        logger.info(
            "信令流程: REGISTER → INVITE(407) → INVITE(auth) → 100 → 180 → 200 → ACK → BYE"
        )
    else:
        logger.info("RESULT: FAILED")
    logger.info("=" * 40)

    return 0 if result else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
