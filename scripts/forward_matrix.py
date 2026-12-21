#!/usr/bin/env python3
"""呼叫前转矩阵真机验证（网管开通 → 实测 → 关闭）。

覆盖 20 个组合：主体（IP 用户 / FXS 用户）× 模式（无条件 / 无应答 / 遇忙，
遇忙仅 FXS）× 目标（本局 FXS / 本局 IP / PRI 出局 / SIP 出局）。

配置方式：通过网管“号码业务”页开通业务 15/16/17 并填写转移号码，一键应用；
用例结束逐条关闭并清理 num_business（用户要求：不用 DTMF 功能码登记）。

用法（181，需先 atip lease 198.51.100.6 acquire）：
    set -a; . /etc/sysconfig/ippbx-test; set +a
    venv/bin/python scripts/forward_matrix.py --json-out /tmp/forward_matrix.json

说明：
- 无应答模式按设备默认定时器实测，不修改 call_timer；实测本设备约 10s 触发
  （与 call_timer 久叫无应答=60s 不同，前转另有默认值），以实测为准。
- 遇忙模式先用一路通话占住 FXS 主体（489980 接听），第二路呼叫触发前转；
  用例结束统一释放。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import struct
import sys
import time
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.capabilities.forwarding_config import (  # noqa: E402
    close_forward_via_web,
    open_forward_via_web,
)
from app.capabilities.web_page_plugin import WebPagePlugin  # noqa: E402
from app.db.session import get_async_session_factory, init_database  # noqa: E402
from app.protocol.sip.sip_client import SipClient  # noqa: E402
from app.repositories import Repositories  # noqa: E402
from app.services.analog_loop.db import AnalogDb  # noqa: E402

HOST = "198.51.100.6"
WEB_URL = "http://198.51.100.6"
SUBJECTS = {"ip": "489999", "fxs": "486016"}
# target_kind -> (转移号码, 接听 UA, PEERGW 被叫)
TARGETS = {
    "fxs": ("486017", "489981", None),
    "ip": ("489995", "489995", None),
    "pri": ("256801601", None, "6801601"),
    "sip": ("87871001", None, None),
}
CALLER = "489994"
OCCUPY = "489993"
MODE_ID = {"unconditional": "15", "no_answer": "16", "busy": "17"}


def oam_reload(host: str = HOST, msg_type: int = 0x0570) -> bytes:
    """向主控 OAM 9005 下发全量重载（长度=内容+6）。"""

    head = bytes([0x7F, 0xFF, 0xFF, 0xFE]) + struct.pack(">HH", 6, msg_type) + b"\x00" * 4
    sock = socket.create_connection((host, 9005), timeout=8)
    sock.settimeout(8)
    sock.sendall(head)
    try:
        resp = sock.recv(4096)
    except Exception:  # noqa: BLE001
        resp = b""
    sock.close()
    return resp


async def load_creds() -> tuple[str, str, str]:
    await init_database()
    async with get_async_session_factory()() as session:
        repos = Repositories(session)
        device = await repos.device.get(1)
        creds = repos.device.decrypt_credentials(device, include_web=True, include_sip=True)
        return device.web_user, creds.get("web_password") or "", creds.get("sip_password") or "ExampleSipPass01"


class Harness:
    def __init__(self, web_user: str, web_password: str, sip_password: str):
        self.web_user = web_user
        self.web_password = web_password
        self.sip_password = sip_password
        self.plugin: WebPagePlugin | None = None
        self.sip: SipClient | None = None
        self.db: AnalogDb | None = None

    async def start(self) -> None:
        self.plugin = WebPagePlugin()
        await self.plugin.setup()
        self.sip = SipClient()
        await self.sip.connect()
        await self.sip.add_allowed_registrars(["198.51.100.10:5060"])
        self.db = AnalogDb(
            host=HOST,
            user=os.environ.get("IPPBX_IPPBX_MYSQL_USER"),
            password=os.environ.get("IPPBX_IPPBX_MYSQL_PASSWORD"),
        )

    async def stop(self) -> None:
        for fn in (self.sip.disconnect if self.sip else None,
                   self.plugin.teardown if self.plugin else None,
                   self.db.close if self.db else None):
            if fn is None:
                continue
            try:
                await fn()
            except Exception:  # noqa: BLE001
                pass

    async def ensure_ua(self, extension: str, registrar: str = f"{HOST}:5060") -> None:
        assert self.sip is not None
        try:
            status = await self.sip.get_status(extension)
            if isinstance(status, dict) and status.get("registered"):
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.sip.create_terminal(extension, self.sip_password, registrar)
        except Exception as exc:  # noqa: BLE001
            print(f"create UA {extension} failed: {exc}", flush=True)

    async def open_forward(self, subject: str, mode: str, target: str) -> list[dict]:
        assert self.plugin is not None and self.db is not None
        await open_forward_via_web(
            self.plugin, subject, mode, target,
            ippbx_url=WEB_URL, ippbx_user=self.web_user, ippbx_password=self.web_password,
        )
        return await self.db._fetch(
            "select enable,value from num_business where number=%s and business_id=%s",
            (subject, MODE_ID[mode]),
        )

    async def close_forward(self, subject: str, mode: str) -> None:
        assert self.plugin is not None and self.db is not None
        try:
            await close_forward_via_web(
                self.plugin, subject, mode,
                ippbx_url=WEB_URL, ippbx_user=self.web_user, ippbx_password=self.web_password,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"close forward warn: {exc}", flush=True)
        await self.db._fetch(
            "delete from num_business where number=%s and business_id in (15,16,17)",
            (subject,),
        )
        oam_reload()

    async def wait_inbound(self, extension: str, timeout: float) -> dict | None:
        assert self.sip is not None
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                status = await self.sip.get_status(extension)
            except Exception:  # noqa: BLE001
                status = None
            if isinstance(status, dict) and status.get("call_id"):
                return status
            await asyncio.sleep(0.3)
        return None

    async def wait_state(self, extension: str, wanted: set[str], timeout: float) -> bool:
        assert self.sip is not None
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                events = (await self.sip.get_signal_events(extension)).get("events") or []
            except Exception:  # noqa: BLE001
                events = []
            states = {str(ev.get("state") or "").lower() for ev in events if isinstance(ev, dict)}
            if states & wanted:
                return True
            await asyncio.sleep(0.3)
        return False

    async def states(self) -> dict[int, int]:
        assert self.db is not None
        return await self.db.line_states(6, [0, 1, 16, 17])


async def run_case(harness: Harness, subject_kind: str, mode: str, target_kind: str) -> dict[str, Any]:
    subject = SUBJECTS[subject_kind]
    target, answer_ua, callee = TARGETS[target_kind]
    record: dict[str, Any] = {
        "subject_kind": subject_kind, "mode": mode, "target_kind": target_kind,
        "subject": subject, "target": target, "ok": False, "error": "",
    }
    started = time.time()
    assert harness.sip is not None
    try:
        await harness.close_forward(subject, mode)
        record["config"] = await harness.open_forward(subject, mode, target)
        if not record["config"] or not record["config"][0].get("enable"):
            record["error"] = "forward config not persisted"
            return record

        await harness.ensure_ua(CALLER)
        if subject_kind == "ip":
            # 无应答/无条件都需要主体在线，否则 IP 用户不振铃、定时器不启动
            await harness.ensure_ua(subject)
        if subject_kind == "fxs":
            await harness.ensure_ua("489980")
        if answer_ua:
            await harness.ensure_ua(answer_ua)
        if callee:
            await harness.ensure_ua(callee, "198.51.100.10:5060")

        if mode == "busy":
            await harness.ensure_ua(OCCUPY)
            await harness.sip.make_call(OCCUPY, f"sip:{subject}@{HOST}:5060")
            inbound = await harness.wait_inbound("489980", 15)
            if inbound:
                await harness.sip.answer("489980")
            await asyncio.sleep(1)
            record["occupy_states"] = await harness.states()

        await harness.sip.make_call(CALLER, f"sip:{subject}@{HOST}:5060")
        timeout = 80 if mode == "no_answer" else 25
        hit = False
        started_wait = time.time()
        if target_kind in ("fxs", "ip"):
            inbound = await harness.wait_inbound(answer_ua, timeout)
            if inbound:
                await harness.sip.answer(answer_ua)
                hit = True
        elif target_kind == "pri":
            inbound = await harness.wait_inbound(callee, timeout)
            if inbound:
                await harness.sip.answer(callee)
                hit = True
        else:
            hit = await harness.wait_state(CALLER, {"confirmed"}, timeout)
        record["forward_seconds"] = round(time.time() - started_wait, 1)
        record["target_hit"] = hit
        await asyncio.sleep(2)
        record["states"] = await harness.states()
        record["caller_confirmed"] = await harness.wait_state(CALLER, {"confirmed"}, 5)
        record["ok"] = bool(hit)
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        for extension in (CALLER, OCCUPY, answer_ua, callee):
            if not extension:
                continue
            try:
                await harness.sip.hangup(extension)
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(2)
        try:
            await harness.close_forward(subject, mode)
        except Exception as exc:  # noqa: BLE001
            record["close_error"] = str(exc)
        for extension in (CALLER, subject, "489980", answer_ua, callee):
            if not extension:
                continue
            try:
                await harness.sip.destroy_terminal(extension)
            except Exception:  # noqa: BLE001
                pass
        record["elapsed"] = round(time.time() - started, 1)
    return record


async def main(json_out: str) -> int:
    web_user, web_password, sip_password = await load_creds()
    harness = Harness(web_user, web_password, sip_password)
    await harness.start()
    cases: list[dict[str, Any]] = []
    try:
        for subject_kind in ("ip", "fxs"):
            modes = ["unconditional", "no_answer"]
            if subject_kind == "fxs":
                modes.append("busy")
            for mode in modes:
                for target_kind in ("fxs", "ip", "pri", "sip"):
                    record = await run_case(harness, subject_kind, mode, target_kind)
                    cases.append(record)
                    print(json.dumps(record, ensure_ascii=False), flush=True)
    finally:
        await harness.stop()
    passed = sum(1 for item in cases if item["ok"])
    print(f"SUMMARY {passed}/{len(cases)} passed", flush=True)
    if json_out:
        with open(json_out, "w", encoding="utf-8") as handle:
            json.dump(cases, handle, ensure_ascii=False, indent=1)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="呼叫前转 20 组合真机矩阵")
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.json_out)))
