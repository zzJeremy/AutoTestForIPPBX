"""PEERGW 侧 IP 被叫预置（数字中继出局用例的前提条件）。

规则来源：``phone-test-orchestration/references/network-config.md`` §6.2
「被叫注册用户：用该局号段内 IP 用户号（如 6 局 6801601），须在注册地址注册」。
现场配方：``/mnt/sipp/bin/s3_full_prep_84.sh``（198.51.100.11 上有 198.51.100.12 网卡）——
被叫在 ``198.51.100.10:5060`` 注册，Contact 端口与接听端口一致，UAS 用
``uas/uas_g711a.xml``；CSV 第 4 字段为通话时长，到时由被叫侧主动 BYE。

本模块只操作**测试对端**（198.51.100.11 / PEERGW IP 注册），不改被测设备配置。
纯函数 ``register_csv`` / ``uas_csv`` / ``uas_command`` 可单测。
"""

from __future__ import annotations

import base64
import logging
import os
import shlex
from typing import Any, Optional

import asyncssh

from app.services.analog_loop.config import validate_host
from app.services.analog_loop.ssh_compat import hardened_ssh_options

logger = logging.getLogger(__name__)

DEFAULT_PEER_HOST = "198.51.100.11"
DEFAULT_SIPP_DIR = "/mnt/sipp"
DEFAULT_SIPP_BIN = "./sipp_3_7_7"
DEFAULT_SSH_KEY = os.environ.get("ANALOG_RIG_PEER_SSH_KEY") or os.path.expanduser(
    "~/.ssh/id_rsa"
)


def register_csv(number: str, password: str) -> str:
    return (
        "SEQUENTIAL\n"
        f"{number};[authentication username={number} password={password}]\n"
    )


def register_command(
    *,
    sipp_dir: str,
    tag: str,
    local_ip: str,
    local_port: int,
    sip_host: str,
    sip_port: int,
    reg_csv: str,
    reg_msg: str,
) -> str:
    """注册命令（交给远端 ``bin/run_register.sh``）。

    对端地址通过 ``REG_HOST``/``REG_PORT`` 传给脚本，**不要**再追加位置参数：
    ``run_register.sh`` 自己会把 ``$REG_HOST:$REG_PORT`` 作为唯一位置参数传给 sipp，
    重复传会让 sipp 报 ``remote_host given multiple times`` 并直接退出（退出码 1）。
    """
    return (
        f"cd {shlex.quote(sipp_dir)} && "
        f"REG_HOST={sip_host} REG_PORT={int(sip_port)} "
        f"SCENARIO=uac/register.xml INF={shlex.quote(reg_csv)} TAG={shlex.quote(tag)} "
        f"bash bin/run_register.sh -i {local_ip} -p {int(local_port)} "
        f"-l 1 -r 1 -m 1 -log 0 -trace_msg -message_file {shlex.quote(reg_msg)} "
        f"> /tmp/{tag}_reg.log 2>&1; echo REG_RC=$?"
    )


def uas_csv(talk_seconds: int) -> str:
    return f"SEQUENTIAL\nx;x;x;{int(talk_seconds)}\n"


def uas_command(
    *,
    sipp_bin: str,
    scenario: str,
    local_ip: str,
    port: int,
    media_ip: str,
    csv_path: str,
    stat_path: str,
    err_path: str,
    msg_path: str,
    rtp_port: int = 24100,
    count: int = 1,
) -> str:
    """返回 base64 编码的 shell 命令（避免多层引号被远端 shell 展开）。"""
    cmd = (
        f"cd {shlex.quote(os.path.dirname(sipp_bin) or '.')} && "
        f"{shlex.quote(sipp_bin)} -sf {shlex.quote(scenario)} -inf {shlex.quote(csv_path)} "
        f"-i {local_ip} -p {int(port)} -mi {media_ip} -aa -recv_timeout 600000 "
        f"-m {int(count)} -min_rtp_port {int(rtp_port)} -max_rtp_port {int(rtp_port) + 1} "
        f"-trace_stat -stf {shlex.quote(stat_path)} "
        f"-trace_err -error_file {shlex.quote(err_path)} "
        f"-trace_msg -message_file {shlex.quote(msg_path)}"
    )
    return base64.b64encode(cmd.encode()).decode()


class PeergwIpCallee:
    """在 PEERGW 上注册一个 IP 被叫，并用 SIPp UAS 控制接听 / 挂机。"""

    def __init__(
        self,
        number: str,
        *,
        peer_host: str = DEFAULT_PEER_HOST,
        peer_user: str | None = None,
        peer_port: int = 22,
        ssh_key: Optional[str] = None,
        sip_host: str = "198.51.100.10",
        sip_port: int = 5060,
        local_ip: str = "198.51.100.12",
        listen_port: int = 5391,
        password: str | None = None,
        talk_seconds: int = 8,
        sipp_dir: str = DEFAULT_SIPP_DIR,
        sipp_bin: str = DEFAULT_SIPP_BIN,
    ):
        self.number = str(number)
        self.peer_host = validate_host(peer_host)
        self.peer_user = peer_user or os.environ.get("ANALOG_RIG_PEERGW_USER") or "root"
        self.peer_port = int(peer_port)
        self.ssh_key = ssh_key or DEFAULT_SSH_KEY
        self.sip_host = validate_host(sip_host)
        self.sip_port = int(sip_port)
        self.local_ip = validate_host(local_ip)
        self.listen_port = int(listen_port)
        self.password = password or os.environ.get("ANALOG_RIG_PEERGW_PASSWORD") or "ExampleSipPass01"
        self.talk_seconds = int(talk_seconds)
        self.sipp_dir = sipp_dir
        self.sipp_bin = sipp_bin if sipp_bin.startswith("/") else f"{sipp_dir}/{sipp_bin.lstrip('./')}"
        self._ssh: Optional[asyncssh.SSHClientConnection] = None
        self._screen = f"rigcallee_{self.listen_port}"
        self._prepared = False

    # ------------------------------------------------------------------ 远端执行

    async def _run(self, command: str) -> tuple[str, str, int]:
        assert self._ssh is not None
        result = await self._ssh.run(command, check=False)
        return result.stdout or "", result.stderr or "", int(result.exit_status)

    async def connect(self) -> None:
        if self._ssh is not None:
            return
        keys: list[str] = []
        if self.ssh_key and os.path.exists(self.ssh_key):
            keys.append(self.ssh_key)
        self._ssh = await asyncssh.connect(
            self.peer_host,
            port=self.peer_port,
            username=self.peer_user,
            client_keys=keys or None,
            known_hosts=None,
            login_timeout=10,
            **hardened_ssh_options(),
        )

    async def close(self) -> dict[str, Any]:
        if self._ssh is None:
            return {"stopped": True, "skipped": True}
        try:
            await self._run(f"screen -S {shlex.quote(self._screen)} -X quit >/dev/null 2>&1 || true")
        finally:
            self._ssh.close()
            self._ssh = None
            self._prepared = False
        return {"stopped": True}

    # ------------------------------------------------------------------ 准备

    async def prepare(self) -> dict[str, Any]:
        """注册被叫 + 起 UAS；返回可落证据的字典。"""
        await self.connect()
        tag = f"rig{self.listen_port}"
        reg_csv = f"{self.sipp_dir}/data/{tag}_reg.csv"
        uas_csv_path = f"{self.sipp_dir}/data/{tag}_uas.csv"
        reg_msg = f"/tmp/{tag}_reg.msg"
        uas_msg = f"/tmp/{tag}_uas.msg"
        stat = f"/tmp/{tag}_uas_stat.csv"
        err = f"/tmp/{tag}_uas_err.log"

        # 1) 清掉同端口的旧实例（只按本测试台名字清理，不碰他人 SIPp）；
        # 等待片刻让旧呼叫的 BYE/CANCEL 到达完毕，避免新 UAS 启动即被误杀。
        await self._run(f"screen -S {shlex.quote(self._screen)} -X quit >/dev/null 2>&1 || true")
        await self._run("sleep 0.6")

        # 2) 写 CSV（内容只含号码/时长，不含设备凭据）
        reg_payload = register_csv(self.number, self.password).replace("'", "'\\''")
        uas_payload = uas_csv(self.talk_seconds)
        await self._run(f"printf '{reg_payload}' > {shlex.quote(reg_csv)}")
        await self._run(f"printf '{uas_payload}' > {shlex.quote(uas_csv_path)}")

        # 3) 注册到 PEERGW IP 侧（与现场配方一致：注册地址 198.51.100.10:5060）
        reg_cmd = register_command(
            sipp_dir=self.sipp_dir,
            tag=tag,
            local_ip=self.local_ip,
            local_port=self.listen_port,
            sip_host=self.sip_host,
            sip_port=self.sip_port,
            reg_csv=reg_csv,
            reg_msg=reg_msg,
        )
        _, _, _ = await self._run(reg_cmd)
        out, _, _ = await self._run(
            f"grep -c 'SIP/2.0 200' {shlex.quote(reg_msg)} 2>/dev/null || echo 0"
        )
        registered = out.strip().splitlines()[-1].strip() != "0" if out.strip() else False

        # 4) 起 UAS：接听端口 == 注册 Contact 端口；CSV 第 4 字段控制通话时长与挂机
        rtp_port = 24100 + max(0, int(self.listen_port) - 5391) * 2
        cmd_b64 = uas_command(
            sipp_bin=self.sipp_bin,
            scenario="uas/uas_g711a.xml",
            local_ip=self.local_ip,
            port=self.listen_port,
            media_ip=self.local_ip,
            csv_path=uas_csv_path,
            stat_path=stat,
            err_path=err,
            msg_path=uas_msg,
            rtp_port=rtp_port,
        )
        await self._run(
            f"screen -dmS {shlex.quote(self._screen)} bash -c "
            f"'echo {cmd_b64} | base64 -d | bash'"
        )
        # 远端宿主并发启动 UAS 时固定 sleep 2 可能尚未监听；有界轮询至 8s。
        listening = False
        for _ in range(26):
            await self._run("sleep 0.3")
            out, _, _ = await self._run(
                f"ss -lunp 2>/dev/null | grep -c ':{self.listen_port} ' || true"
            )
            listening = out.strip().splitlines()[-1].strip() != "0" if out.strip() else False
            if listening:
                break

        self._prepared = bool(registered and listening)
        return {
            "number": self.number,
            "registrar": f"{self.sip_host}:{self.sip_port}",
            "local_ip": self.local_ip,
            "listen_port": self.listen_port,
            "peer_host": self.peer_host,
            "registered": bool(registered),
            "uas_listening": bool(listening),
            "talk_seconds": self.talk_seconds,
            "reg_log": f"/tmp/{tag}_reg.log",
            "uas_stat": stat,
            "uas_err": err,
            "uas_msg": uas_msg,
            "prepared": self._prepared,
        }

    async def stats(self) -> dict[str, Any]:
        out, _, _ = await self._run(
            f"head -3 /tmp/rig{self.listen_port}_uas_stat.csv 2>/dev/null || true"
        )
        return {"uas_stat_head": out.strip()[:300]}
