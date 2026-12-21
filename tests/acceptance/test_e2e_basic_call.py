"""
端到端基本呼叫测试 — 使用项目自有模块

测试场景: 两个 SIP 终端通过真实 PBX 注册，执行 P2P 直连呼叫。
验证 SIP 通话完整流程：注册 → 呼叫 → 通话 → 挂断。

前置条件:
- IPPBX 设备可达（默认 198.51.100.1:5060）
- 设备上已配置测试分机（默认 7634999/7634998）
- 可通过环境变量覆盖：IPPBX_REGISTRAR, IPPBX_CALLER_ACCT,
  IPPBX_CALLEE_ACCT, IPPBX_PASSWORD

测试模式:
- 注册通过 PBX（SIP REGISTER）
- 呼叫使用 P2P 直连（PBX 目前不转发 INVITE 到已注册联系地址）
- 被叫启用 UAS 模式自动应答

标记: @pytest.mark.acceptance, @pytest.mark.skipif(device unreachable)
"""

import asyncio
import logging
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import pytest

_reg = os.getenv("IPPBX_SIP_REGISTRAR", "")
REGISTRAR = os.getenv("IPPBX_REGISTRAR", (_reg.split(",")[0].strip() + ":5060") if _reg else "198.51.100.6:5060")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---- 测试配置（环境变量可覆盖）----
CALLER = os.getenv("TEST_CALLER", "481000")
CALLEE = os.getenv("TEST_CALLEE", "481001")
PASSWORD = os.getenv("IPPBX_PASSWORD", "ExampleSipPass01")


def _device_reachable() -> bool:
    """TCP 探测 IPPBX 设备是否可达（2 秒超时）"""
    host, port = REGISTRAR.split(":")
    try:
        with socket.create_connection((host, int(port)), timeout=2):
            return True
    except (OSError, ValueError):
        return False


# 设备不可达时自动跳过整个模块
pytestmark = [
    pytest.mark.acceptance,
    pytest.mark.skipif(
        not _device_reachable(),
        reason="IPPBX device %s not reachable" % REGISTRAR,
    ),
]


@pytest.mark.asyncio
async def test_basic_call_via_pbx():
    """
    通过真实 PBX 注册并执行基本呼叫。

    流程:
    1. 注册主叫分机到 PBX
    2. 注册被叫分机到 PBX + 启用 UAS 自动应答
    3. 主叫 P2P 直连被叫（绕过 PBX 路由）
    4. 验证呼叫成功（收到 answered 事件）
    5. 通话 2 秒后挂断

    PBX 目前不转发 INVITE 到已注册的联系地址（FreeSWITCH 路由配置问题），
    因此使用 P2P 直连模式：注册通过 PBX，呼叫 P2P。
    """
    from app.capabilities.sip_terminal_plugin import SipTerminalPlugin
    from app.protocol.sip.sip_udp_client import SipUdpClient

    plugin = SipTerminalPlugin()
    await plugin.setup()
    callee_client = SipUdpClient()
    caller_client = SipUdpClient()
    success = False

    try:
        # Step 1: 注册主叫
        logger.info("=== 注册主叫 %s ===", CALLER)
        result = await plugin.execute(
            "register",
            extension=CALLER,
            password=PASSWORD,
            registrar=REGISTRAR,
        )
        logger.info("  主叫注册结果: %s", result)

        # Step 2: 注册被叫并启用 UAS 模式（自动应答来电）
        logger.info("=== 注册被叫 %s ===", CALLEE)
        assert await callee_client.register(CALLEE, PASSWORD, REGISTRAR)
        await callee_client.enable_uas_mode()
        logger.info("  被叫已注册并启用 UAS 模式 (port=%s)", callee_client.local_port)

        # Step 3: 主叫客户端注册
        logger.info("=== 主叫 %s 呼叫 %s ===", CALLER, CALLEE)
        assert await caller_client.register(CALLER, PASSWORD, REGISTRAR)
        logger.info("  主叫已注册 (port=%s)", caller_client.local_port)

        # 等待注册生效
        await asyncio.sleep(0.5)

        # Step 4: P2P 直连呼叫（target=被叫的本地 IP:端口）
        result = await caller_client.invite(
            CALLER,
            CALLEE,
            REGISTRAR,
            p2p_target="%s:%s" % (callee_client._local_ip, callee_client.local_port),
        )

        if result.event == "answered":
            logger.info("  呼叫成功! 状态码: %s", result.status_code)
            logger.info("  通话中...")
            await asyncio.sleep(2)

            # Step 5: 挂断
            bye = await caller_client.hangup()
            assert bye.event in ("disconnected", "bye"), f"BYE failed: {bye.event}"
            logger.info("  已挂断")
            success = True
        else:
            logger.error("  呼叫失败: %s (%s)", result.event, result.message)

    finally:
        await callee_client.disable_uas_mode()
        await asyncio.gather(caller_client.close(), callee_client.close())
        await plugin.teardown()

    assert success, "Basic call via PBX failed (registrar=%s)" % REGISTRAR


if __name__ == "__main__":

    async def main():
        logger.info("=" * 60)
        logger.info("IPPBX 基本呼叫测试 — 使用项目自有模块")
        logger.info("PBX: %s", REGISTRAR)
        logger.info("主叫: %s", CALLER)
        logger.info("被叫: %s", CALLEE)
        logger.info("模式: P2P SIP (PBX 注册 + 直连呼叫)")
        logger.info("=" * 60)

        from app.capabilities.sip_terminal_plugin import SipTerminalPlugin
        from app.protocol.sip.sip_udp_client import SipUdpClient

        plugin = SipTerminalPlugin()
        await plugin.setup()
        success = False

        try:
            result = await plugin.execute(
                "register",
                extension=CALLER,
                password=PASSWORD,
                registrar=REGISTRAR,
            )
            logger.info("  主叫注册结果: %s", result)

            callee_client = SipUdpClient()
            await callee_client.register(CALLEE, PASSWORD, REGISTRAR)
            await callee_client.enable_uas_mode()

            caller_client = SipUdpClient()
            await caller_client.register(CALLER, PASSWORD, REGISTRAR)
            await asyncio.sleep(0.5)

            result = await caller_client.invite(
                CALLER,
                CALLEE,
                REGISTRAR,
                p2p_target="%s:%s"
                % (callee_client._local_ip, callee_client.local_port),
            )

            if result.event == "answered":
                await asyncio.sleep(2)
                await caller_client.hangup()
                success = True

            await callee_client.disable_uas_mode()
            await callee_client.close()
        finally:
            await plugin.teardown()

        logger.info("\n" + "=" * 40)
        logger.info("RESULT: %s", "PASSED" if success else "FAILED")
        logger.info("=" * 40)
        return 0 if success else 1

    sys.exit(asyncio.run(main()))
