#!/usr/bin/env python3
"""
验证 SipManager 服务——通过 SipClient 进行真实通信测试
"""
import asyncio
import sys

sys.path.insert(0, "/opt/AutoTestForIPPBX")


async def test_manager():
    from app.protocol.sip.sip_client import SipClient

    client = SipClient()

    # 1. 连接测试
    print("=" * 50)
    print("SipManager 服务验证")
    print("=" * 50)

    try:
        await client.connect()
        print("[OK] 连接到 SipManager")
    except Exception as e:
        print(f"[FAIL] 连接失败: {e}")
        return False

    try:
        # 2. Ping 测试
        result = await client.ping()
        print(f"[OK] Ping 响应: {result}")

        # 3. List 终端（初始应为空）
        terminals = await client.list_terminals()
        print(f"[OK] 初始终端列表: {len(terminals)} 个")

        # 4. 创建 SIP 终端
        ua_id = await client.create_terminal(
            "633000", "ExampleSipPass01", "198.51.100.1:5060"
        )
        print(f"[OK] 创建终端 633000: ua_id={ua_id}")

        # 5. 验证终端已创建
        status = await client.get_status("633000")
        print(f"[OK] 终端状态: registered={status['registered']}, uri={status['uri']}")

        # 6. 列出终端
        terminals = await client.list_terminals()
        print(f"[OK] 当前终端列表: {len(terminals)} 个")

        # 7. Mock 呼叫测试
        call_id = await client.make_call("633000", "sip:1001@198.51.100.1")
        print(f"[OK] 发起呼叫: call_id={call_id}")

        # 8. 状态验证
        status = await client.get_status("633000")
        print(f"[OK] 呼叫中状态: call_id={status['call_id']}")

        # 9. DTMF
        await client.send_dtmf("633000", "123")
        print("[OK] DTMF 发送成功")

        # 10. 保持/取消保持
        await client.hold("633000")
        print("[OK] 保持呼叫")
        await client.unhold("633000")
        print("[OK] 取消保持")

        # 11. 盲转
        await client.transfer("633000", "sip:1002@198.51.100.1")
        print("[OK] 盲转")

        # 12. 挂断
        await client.hangup("633000")
        print("[OK] 挂断呼叫")

        # 13. 清理终端
        await client.destroy_terminal("633000")
        print("[OK] 销毁终端 633000")

        # 14. 验证已清理
        terminals = await client.list_terminals()
        print(f"[OK] 清理后终端列表: {len(terminals)} 个")

        # 15. 便捷方法
        await client.register_extension("633001", "pass", "198.51.100.1:5060")
        print("[OK] 便捷注册 633001")

        cid = await client.call_extension("633001", "633002", "198.51.100.1")
        print(f"[OK] 便捷呼叫: {cid}")

        await client.destroy_terminal("633001")
        print("[OK] 清理 633001")

        # 综合测试: call_number
        await client.register_extension("633002", "pass", "198.51.100.1:5060")
        cid2 = await client.call_number("633002", "sip:1003@198.51.100.1")
        print(f"[OK] call_number 便捷方法: {cid2}")
        await client.destroy_terminal("633002")

        print("=" * 50)
        print("所有验证通过! SipManager 服务运行正常")
        print("=" * 50)
        return True

    except Exception as e:
        print(f"[FAIL] 测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        await client.disconnect()


if __name__ == "__main__":
    success = asyncio.run(test_manager())
    sys.exit(0 if success else 1)
