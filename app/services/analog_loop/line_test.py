"""设备内置「用户线测试」（OAM 0x0584）客户端。

走设备网管的 WebSocket：``ws://<host>:8888/userLineTest/outbound``，
会话 Cookie 来自 ``POST /pbx/login``（口令按设备存储值做 MD5 提交）。

注意（2026-11-30 实测）：
- FXS 空闲（配对 FXO 挂机，环路开路）→ 返回 **线路断线**；
- 配对 FXO 摘机（环路闭合）→ 返回 **线路繁忙**；
- 因此本测试台把它用作"连续性探针"：**先让 FXO 摘机，再期望"线路繁忙"**，
  仍报"断线"才视为线缆/端口故障。空闲口报"断线"是环回拓扑下的正常现象。
"""

from __future__ import annotations

import asyncio
import hashlib
import http.cookiejar
import json
import logging
import urllib.request
from typing import Optional

logger = logging.getLogger(__name__)

WS_PATH = "/userLineTest/outbound"
DEFAULT_WS_PORT = 8888


def _verdict(raw: str) -> str:
    text = str(raw or "")
    if "断线" in text:
        return "disconnected"
    if "繁忙" in text:
        return "busy"
    if "正常" in text:
        return "normal"
    return "unknown"


class LineTestClient:
    def __init__(
        self,
        host: str,
        web_user: str,
        web_password: str,
        *,
        http_base: Optional[str] = None,
        timeout: float = 20.0,
    ):
        self.host = host
        self.web_user = web_user
        self.web_password = web_password
        self.http_base = (http_base or f"http://{host}/pbx").rstrip("/")
        self.timeout = timeout
        self._cookie = ""
        self._ws_port = DEFAULT_WS_PORT

    async def _login(self) -> None:
        cookie_jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cookie_jar)
        )

        def _do_login() -> None:
            payload = json.dumps(
                {
                    "username": self.web_user,
                    "password": hashlib.md5(self.web_password.encode()).hexdigest().upper(),
                }
            ).encode()
            request = urllib.request.Request(
                self.http_base + "/login",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with opener.open(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode() or "{}")
            if body.get("data") != "success":
                raise RuntimeError(f"web login failed: {body.get('msg')}")
            with opener.open(self.http_base + "/remoteConfig/getWsInfo", timeout=self.timeout) as response:
                info = json.loads(response.read().decode() or "{}").get("data") or {}
            if info.get("port"):
                self._ws_port = int(info["port"])

        await asyncio.to_thread(_do_login)
        self._cookie = "; ".join(f"{c.name}={c.value}" for c in cookie_jar)
        if not self._cookie:
            raise RuntimeError("web login succeeded but no session cookie")

    async def _ensure_login(self) -> None:
        if not self._cookie:
            await self._login()

    def _post(self, path: str, payload: dict) -> dict:
        """带会话 Cookie 的 JSON POST（在 to_thread 内执行）。"""
        request = urllib.request.Request(
            self.http_base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Cookie": self._cookie},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode() or "{}")

    async def reset_user_line(self, slot: int, line: int) -> bool:
        """网管复位用户线（OAM 0x050A）；登录失败返回 False。"""
        try:
            await self._ensure_login()
        except Exception:  # noqa: BLE001 - 网管不可用时按失败处理
            return False
        await asyncio.to_thread(
            self._post, "/notify/csu/resetUserLine", {"board": int(slot), "line": int(line)}
        )
        return True

    async def run(self, slot: int, line: int) -> dict:
        """跑一条线的内置测试，返回 {raw, verdict, ok}。"""

        try:
            import websockets
        except ImportError as exc:  # pragma: no cover - 环境缺依赖
            raise RuntimeError("websockets not installed") from exc
        if not self._cookie:
            await self._login()
        url = f"ws://{self.host}:{self._ws_port}{WS_PATH}"
        payload = json.dumps(
            {"conditionType": 0, "slot": int(slot), "line": int(line), "number": "", "enable": 1}
        )
        async with websockets.connect(
            url,
            additional_headers={"Cookie": self._cookie},
            open_timeout=self.timeout,
        ) as ws:
            await ws.send(payload)
            raw = ""
            while True:
                message = await asyncio.wait_for(ws.recv(), timeout=self.timeout)
                try:
                    data = json.loads(message)
                except (TypeError, ValueError):
                    continue
                if data.get("isResReplay") == 1:
                    content = data.get("content") or "{}"
                    try:
                        raw = str(json.loads(content).get("result") or "")
                    except (TypeError, ValueError):
                        raw = str(content)
                    break
        verdict = _verdict(raw)
        return {"slot": slot, "line": line, "raw": raw, "verdict": verdict, "ok": verdict != "unknown"}
