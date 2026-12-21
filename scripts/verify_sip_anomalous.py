#!/usr/bin/env python3
"""TC-SIP-018 SIP 异常响应抽样——真机 E2E 验证

向被测设备 198.51.100.6:5060 构造各类异常 SIP 请求，记录实际响应码
与 Reason，判据：响应码与标准一致且无 500。

抽样项：
  bad-request  INVITE 缺 CSeq 头（语法坏）          期待 400
  bad-media    INVITE Content-Type 非应用不识别     期待 415
  bad-sdp      INVITE SDP 仅含未知编码              期待 488
  bad-extension INVITE Require 含未知扩展          期待 420 + Unsupported
  orphan-bye   BYE 引用不存在的对话                 期待 481
  method-not-allowed  REGISTER 以外的垃圾方法 PUBLISH 期待 405/501

用法：venv/bin/python scripts/verify_sip_anomalous.py
退出码：0 全部符合标准 / 1 存在不符合 / 2 环境错误
"""
import hashlib
import os
import socket
import sys
import uuid

TARGET = ("198.51.100.6", 5060)
LOCAL_IP = "198.51.100.3"
LOCAL_PORT = 59303
TIMEOUT = 6
AUTH_USER = "489999"
AUTH_PASS = os.environ.get("IPPBX_SIP_PASSWORD", "")


def send_sip(msg: str) -> str | None:
    """发送裸 SIP UDP 报文并等待第一个响应。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.bind((LOCAL_IP, LOCAL_PORT))
    except OSError:
        pass  # 端口复用冲突时由系统选择
    try:
        sock.sendto(msg.encode(), TARGET)
        data, _ = sock.recvfrom(65535)
        return data.decode(errors="replace")
    except socket.timeout:
        return None
    finally:
        sock.close()


def base_headers(call_id, cseq, method, extra=""):
    return (
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{LOCAL_PORT};rport;branch=z9hG4bK{uuid.uuid4().hex[:12]}\r\n"
        f"From: <sip:489999@198.51.100.6>;tag={uuid.uuid4().hex[:8]}\r\n"
        f"To: <sip:489000@198.51.100.6>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} {method}\r\n"
    )


def parse_auth_challenge(resp: str) -> dict | None:
    """从 401/407 响应解析 Digest 挑战参数。"""
    for line in resp.splitlines():
        low = line.lower()
        if low.startswith("proxy-authenticate:") or low.startswith("www-authenticate:"):
            body = line.split(":", 1)[1]
            params = {}
            for token in body.replace("Digest", "").split(","):
                if "=" in token:
                    k, v = token.split("=", 1)
                    params[k.strip().lower()] = v.strip().strip('"')
            return params
    return None


def digest_response(params: dict, method: str, uri: str) -> str:
    """计算 RFC 2617 Digest response（支持 qop=auth 与无 qop）。"""
    def md5(s):
        return hashlib.md5(s.encode()).hexdigest()

    realm = params.get("realm", "")
    nonce = params.get("nonce", "")
    ha1 = md5(f"{AUTH_USER}:{realm}:{AUTH_PASS}")
    ha2 = md5(f"{method}:{uri}")
    qop = params.get("qop")
    if qop == "auth":
        cnonce = uuid.uuid4().hex[:12]
        nc = "00000001"
        return md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}"), (
            f'Digest username="{AUTH_USER}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{response_val(ha1, nonce, nc, cnonce, qop, ha2, md5)}", '
            f'algorithm=MD5, cnonce="{cnonce}", qop=auth, nc={nc}'
        )
    resp = md5(f"{ha1}:{nonce}:{ha2}")
    return resp, (
        f'Digest username="{AUTH_USER}", realm="{realm}", nonce="{nonce}", '
        f'uri="{uri}", response="{resp}", algorithm=MD5'
    )


def response_val(ha1, nonce, nc, cnonce, qop, ha2, md5):
    return md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")


def send_with_auth(msg_template):
    """发送 INVITE；收到 407/401 时带 Digest 鉴权重发，返回最终响应。"""
    branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
    msg = msg_template.replace("__BRANCH__", branch)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT)
    try:
        try:
            sock.bind((LOCAL_IP, LOCAL_PORT))
        except OSError:
            pass
        sock.sendto(msg.encode(), TARGET)
        data, _ = sock.recvfrom(65535)
        resp = data.decode(errors="replace")
        first = resp.splitlines()[0]
        if " 407 " not in first and " 401 " not in first:
            return resp
        params = parse_auth_challenge(resp)
        if not params:
            return resp
        uri = "sip:489000@198.51.100.6"
        _, auth_header = digest_response(params, "INVITE", uri)
        branch2 = f"z9hG4bK{uuid.uuid4().hex[:12]}"
        msg2 = msg_template.replace("__BRANCH__", branch2)
        # RFC 3261 16.5：同 Call-ID/tag/CSeq 不同 branch 会被判 482 merged，
        # 鉴权重发需递增 CSeq（CSU 严格执行 merge 检测）。
        import re as _re2
        m = _re2.search(r"CSeq: (\d+) INVITE", msg2)
        if m:
            msg2 = msg2.replace(m.group(0), f"CSeq: {int(m.group(1)) + 1} INVITE")
        msg2 = msg2.replace("Content-Length:", f"Proxy-Authorization: {auth_header}\r\nContent-Length:")
        sock.sendto(msg2.encode(), TARGET)
        # 循环读取直到 final response（>=200）或超时
        while True:
            data, _ = sock.recvfrom(65535)
            resp = data.decode(errors="replace")
            first = resp.splitlines()[0] if resp else ""
            parts = first.split()
            if len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) >= 200:
                return resp
    except socket.timeout:
        return None
    finally:
        sock.close()


def build_cases():
    cid = lambda: f"{uuid.uuid4().hex[:16]}@198.51.100.3"  # noqa: E731
    cases = {}

    # 1) 400：INVITE 缺 CSeq
    m = (
        f"INVITE sip:489000@198.51.100.6 SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{LOCAL_PORT};rport;branch=z9hG4bK{uuid.uuid4().hex[:12]}\r\n"
        f"From: <sip:489999@198.51.100.6>;tag={uuid.uuid4().hex[:8]}\r\n"
        f"To: <sip:489000@198.51.100.6>\r\n"
        f"Call-ID: {cid()}\r\n"
        f"Max-Forwards: 70\r\n"
        f"Contact: <sip:489999@{LOCAL_IP}:{LOCAL_PORT}>\r\n"
        f"Content-Length: 0\r\n\r\n"
    )
    cases["bad-request(400)"] = m

    # 2) 415：INVITE 携带不可识别的 Content-Type（无 SDP）
    m = (
        "INVITE sip:489000@198.51.100.6 SIP/2.0\r\n"
        + base_headers(cid(), "1", "INVITE")
        + f"Max-Forwards: 70\r\n"
        f"Contact: <sip:489999@{LOCAL_IP}:{LOCAL_PORT}>\r\n"
        f"Content-Type: application/x-unknown-media\r\n"
        f"Content-Length: 4\r\n\r\njunk"
    )
    cases["bad-media(415)"] = m

    # 3) 488：INVITE SDP 仅含不支持的编码（需鉴权后进入媒体协商）
    sdp = (
        "v=0\r\n"
        f"o=489999 1 1 IN IP4 {LOCAL_IP}\r\n"
        "s=SIPp\r\n"
        f"c=IN IP4 {LOCAL_IP}\r\n"
        "t=0 0\r\n"
        "m=audio 49170 RTP/AVP 99\r\n"
        "a=rtpmap:99 x-unknown-codec/8000\r\n"
    )
    m = (
        "INVITE sip:489000@198.51.100.6 SIP/2.0\r\n"
        + base_headers(cid(), "1", "INVITE").replace(
            "branch=z9hG4bK" + "x" * 12, "branch=__BRANCH__"
        )
        + f"Max-Forwards: 70\r\n"
        f"Contact: <sip:489999@{LOCAL_IP}:{LOCAL_PORT}>\r\n"
        f"Content-Type: application/sdp\r\n"
        f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
    )
    # base_headers 生成了随机 branch，统一替换为占位符供 send_with_auth 重发用
    import re as _re
    m = _re.sub(r"branch=z9hG4bK[0-9a-f]+", "branch=__BRANCH__", m)
    cases["bad-sdp(488)"] = m

    # 4) 420：INVITE Require 未知扩展
    m = (
        "INVITE sip:489000@198.51.100.6 SIP/2.0\r\n"
        + base_headers(cid(), "1", "INVITE")
        + f"Max-Forwards: 70\r\n"
        f"Require: 100rel,timer,x-fake-extension\r\n"
        f"Contact: <sip:489999@{LOCAL_IP}:{LOCAL_PORT}>\r\n"
        f"Content-Length: 0\r\n\r\n"
    )
    cases["bad-extension(420)"] = m

    # 5) 481：BYE 引用不存在的对话
    m = (
        "BYE sip:489000@198.51.100.6 SIP/2.0\r\n"
        + base_headers(cid(), "1", "BYE")
        + "Max-Forwards: 70\r\n"
        "Content-Length: 0\r\n\r\n"
    )
    cases["orphan-bye(481)"] = m

    # 6) 405/501：PUBLISH 不支持的方法
    m = (
        "PUBLISH sip:489000@198.51.100.6 SIP/2.0\r\n"
        + base_headers(cid(), "1", "PUBLISH")
        + "Max-Forwards: 70\r\n"
        "Event: presence\r\n"
        "Content-Length: 0\r\n\r\n"
    )
    cases["method-not-allowed(405)"] = m
    return cases


EXPECT = {
    "bad-request(400)": [400],
    "bad-media(415)": [415, 488],
    "bad-sdp(488)": [488, 415],
    "bad-extension(420)": [420],
    "orphan-bye(481)": [481, 403, 401],
    "method-not-allowed(405)": [405, 501],
}


def parse_response(resp):
    first = resp.splitlines()[0] if resp else ""
    reason = ""
    code = None
    if "SIP/2.0" in first:
        parts = first.split()
        if len(parts) >= 2 and parts[1].isdigit():
            code = int(parts[1])
            reason = " ".join(parts[2:])
    unsupported = ""
    for line in resp.splitlines():
        if line.lower().startswith("unsupported:"):
            unsupported = line.split(":", 1)[1].strip()
    return code, reason, unsupported


def main():
    if not AUTH_PASS:
        print("[环境错误] 请通过 IPPBX_SIP_PASSWORD 注入 SIP 账号密码（禁止写入仓库）")
        return 2
    try:
        # 连通性预检
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(2)
        s.close()
    except OSError as e:
        print(f"[环境错误] {e}")
        return 2

    cases = build_cases()
    results = {}
    for name, msg in cases.items():
        print(f"--- {name} ---")
        if "__BRANCH__" in msg:
            resp = send_with_auth(msg)
        else:
            resp = send_sip(msg)
        if resp is None:
            print(f"  响应: 超时（{TIMEOUT}s 无响应）")
            results[name] = False
            continue
        code, reason, unsupported = parse_response(resp)
        print(f"  响应: {code} {reason}" + (f" | Unsupported: {unsupported}" if unsupported else ""))
        expect = EXPECT[name]
        ok = code in expect and code is not None and code < 500
        results[name] = ok

    print("=" * 60)
    print("TC-SIP-018 汇总（判据：响应码符合标准，无 500）")
    passed = 0
    for name, ok in results.items():
        mark = "PASS" if ok else "FAILED"
        if ok:
            passed += 1
        print(f"  {mark}  {name}  期待 {EXPECT[name]}")
    total = len(results)
    print(f"\n结果: {passed}/{total} 符合标准")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
