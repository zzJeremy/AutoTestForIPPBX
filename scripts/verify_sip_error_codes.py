#!/usr/bin/env python3
"""A 组错误码用例真机 E2E 验证（TC-SIP-010/011/012）

对被测设备 198.51.100.6 (PBX-6U) 的三个错误码场景做真实信令验证：
  - TC-SIP-010 被叫忙：489999↔489995 通话保持，489994 呼 489995，期待 486 Busy Here
  - TC-SIP-011 被叫不存在：489999 呼未分配号码 489998，期待 404 Not Found
  - TC-SIP-012 被叫无应答：489999 呼已注册但不应答的 489994，期待 480/408

判定纪律：按标准判据输出 PASS/FAILED(偏差)，实测响应逐条打印，
不因设备策略偏差强行改判通过。

用法：
  venv/bin/python scripts/verify_sip_error_codes.py [010|011|012|all]

退出码：0 全部符合标准 / 1 存在不符合或偏差 / 2 环境错误（设备不可达等）
"""
import asyncio
import os
import sys

sys.path.insert(0, "/opt/AutoTestForIPPBX")

REGISTRAR = "198.51.100.6:5060"
PASSWORD = os.environ.get("IPPBX_SIP_PASSWORD", "")
CALL_SETUP_WAIT = 5        # 呼叫建立等待秒数
NO_ANSWER_OBSERVE = 15     # TC-SIP-012 无应答观察秒数
TEARDOWN_WAIT = 2


async def _register(client, ext):
    await client.create_terminal(ext, PASSWORD, REGISTRAR)
    for _ in range(10):
        await asyncio.sleep(1)
        st = await client.get_status(ext)
        if st.get("registered"):
            return True
    return False


async def _signal_events(client, ext):
    result = await client.get_signal_events(ext)
    return result.get("events", []) if isinstance(result, dict) else (result or [])


def _codes(events):
    """提取事件流中的响应码序列（含请求方法与状态名）。"""
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        code = ev.get("sip_code") or ev.get("code")
        state = str(ev.get("state") or "").lower()
        if code:
            out.append(f"{code}({state})")
        elif state and state not in {"tsx", "null", "error"}:
            out.append(state)
    return out


def _last_response_code(events):
    """取最后一个数字响应码（最终判决用）。"""
    codes = []
    for ev in events:
        if isinstance(ev, dict) and ev.get("sip_code"):
            codes.append(int(ev["sip_code"]))
    return codes[-1] if codes else None


async def _cleanup(client, *exts):
    for ext in exts:
        try:
            await client.hangup(ext)
        except Exception:
            pass
        try:
            await client.destroy_terminal(ext)
        except Exception:
            pass


async def case_010(client):
    """被叫忙 486：先建立 489999↔489995 通话，再让 489994 呼 489995。"""
    print("=" * 60)
    print("TC-SIP-010 SIP 被叫忙 486")
    print("=" * 60)
    exts = ("489999", "489995", "489994")
    try:
        for ext in exts:
            ok = await _register(client, ext)
            print(f"[注册] {ext}: {'OK' if ok else 'FAIL'}")
            if not ok:
                return False, "终端注册失败"

        # 第一路：489999 -> 489995，被叫应答并保持
        await client.make_call("489999", "sip:489995@198.51.100.6")
        await asyncio.sleep(3)
        await client.answer("489995")
        await asyncio.sleep(2)
        st_a = await client.get_status("489999")
        print(f"[第一路] 489999 call_id={st_a.get('call_id')} (通话中)")

        # 第二路：489994 -> 489995（忙线）
        await client.make_call("489994", "sip:489995@198.51.100.6")
        await asyncio.sleep(CALL_SETUP_WAIT)
        events = await _signal_events(client, "489994")
        print(f"[第二路] 489994 信令序列: {_codes(events)}")
        code = _last_response_code(events)
        if code == 486:
            print("[判决] PASS — 收到 486 Busy Here")
            return True, "486"
        print(f"[判决] FAILED — 期待 486，实际最终响应 {code}（策略偏差，按标准判）")
        return False, f"实际 {code}"
    finally:
        await _cleanup(client, *exts)
        await asyncio.sleep(TEARDOWN_WAIT)


async def case_011(client):
    """被叫不存在 404：489999 呼未分配号码 489998。"""
    print("=" * 60)
    print("TC-SIP-011 SIP 被叫不存在 404")
    print("=" * 60)
    exts = ("489999",)
    try:
        ok = await _register(client, "489999")
        print(f"[注册] 489999: {'OK' if ok else 'FAIL'}")
        if not ok:
            return False, "终端注册失败"
        await client.make_call("489999", "sip:489998@198.51.100.6")
        await asyncio.sleep(CALL_SETUP_WAIT)
        events = await _signal_events(client, "489999")
        print(f"[信令] 489999 序列: {_codes(events)}")
        code = _last_response_code(events)
        if code == 404:
            print("[判决] PASS — 收到 404 Not Found")
            return True, "404"
        print(f"[判决] FAILED — 期待 404，实际最终响应 {code}"
              f"（已知设备策略：未分配号码 183 本地放音，见设计文档 §9.1）")
        return False, f"实际 {code}"
    finally:
        await _cleanup(client, *exts)
        await asyncio.sleep(TEARDOWN_WAIT)


async def case_012(client):
    """被叫无应答 480/408：489999 呼已注册不应答的 489994。"""
    print("=" * 60)
    print("TC-SIP-012 SIP 被叫无应答 480/408")
    print("=" * 60)
    exts = ("489999", "489994")
    try:
        ok = await _register(client, "489999")
        ok2 = await _register(client, "489994")
        print(f"[注册] 489999: {'OK' if ok else 'FAIL'} / 489994: {'OK' if ok2 else 'FAIL'}")
        if not (ok and ok2):
            return False, "终端注册失败"
        await client.make_call("489999", "sip:489994@198.51.100.6")
        # 观察窗口内轮询，抓 180/183/480/408
        for _ in range(NO_ANSWER_OBSERVE * 2):
            await asyncio.sleep(0.5)
            events = await _signal_events(client, "489999")
            code = _last_response_code(events)
            if code in (480, 408):
                break
        events = await _signal_events(client, "489999")
        print(f"[信令] 489999 序列: {_codes(events)}")
        code = _last_response_code(events)
        if code in (480, 408):
            print(f"[判决] PASS — 收到 {code}")
            return True, str(code)
        print(f"[判决] FAILED — 期待 480/408，实际最终响应 {code}"
              f"（已知设备策略：不应答 183 本地放音且无超时释放，见设计文档 §9.1）")
        return False, f"实际 {code}"
    finally:
        await _cleanup(client, *exts)
        await asyncio.sleep(TEARDOWN_WAIT)


async def main():
    if not PASSWORD:
        print("[环境错误] 请通过 IPPBX_SIP_PASSWORD 注入 SIP 账号密码（禁止写入仓库）")
        return 2
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    from app.protocol.sip.sip_client import SipClient
    client = SipClient()
    try:
        await client.connect()
    except Exception as e:
        print(f"[环境错误] SipManager 连接失败: {e}")
        return 2

    cases = {
        "010": case_010,
        "011": case_011,
        "012": case_012,
    }
    picks = list(cases) if which == "all" else [which]
    results = {}
    try:
        for key in picks:
            try:
                results[key] = await cases[key](client)
            except Exception as e:
                print(f"[TC-SIP-{key}] 执行异常: {e}")
                results[key] = (False, f"异常 {e}")

        print("=" * 60)
        print("汇总")
        print("=" * 60)
        for key, (passed, detail) in results.items():
            print(f"TC-SIP-{key}: {'PASS' if passed else 'FAILED'} ({detail})")
        return 0 if all(p for p, _ in results.values()) else 1
    finally:
        # 清理所有可能残留的终端
        for ext in ("489999", "489995", "489994"):
            try:
                await client.destroy_terminal(ext)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
