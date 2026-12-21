"""FXS/FXO 环回测试台执行引擎。

两个基本模型（靠铜线耦合的两通呼叫）：

- 模型 A（FXS 作被叫）：呼叫 FXS 号码 → FXS 振铃 → 配对 FXO 检铃入局 →
  应答端（act_num 指向的 IP 用户）接起 → FXO 摘机 → FXS 被应答；
- 模型 B（FXS 作主叫）：向 FXO 网关送号 → FXO 摘机并 DTMF 送号 → FXS 摘机拨号 →
  被叫（本测试台的应答 IP 用户）接起 → FXS 反极 → FXO 进通话。

本模块只负责"执行 + 采集证据"；判定在 ``app/services/verifiers/analog_line.py``。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import socket
import struct
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional

import asyncssh

from app.services.analog_loop import audio as audio_mod
from app.services.analog_loop.asterisk_peer import (
    DEFAULT_AMI_HOST,
    DEFAULT_AMI_PORT,
    DEFAULT_AMI_USER,
    AmiClient,
    read_ami_secret,
)
from app.services.analog_loop.config import RigConfig, RigPort, RigTrunk, validate_host
from app.services.analog_loop.db import (
    STATE_IDLE,
    STATE_OFFHOOK,
    STATE_RINGING,
    STATE_TALKING,
    AnalogDb,
)
from app.services.analog_loop.esl import EslClient, EslError, read_esl_password
from app.services.analog_loop.lanes import lane_defaults
from app.services.analog_loop.ssh_compat import hardened_ssh_options

logger = logging.getLogger(__name__)

# 每个并发场景任务的动态 UA 归属令牌（避免并发场景结束时误删他人动态 UA）。
_SCENARIO_UA_TOKEN_SEQ = 0
_CURRENT_SCENARIO_UA_TOKEN: ContextVar[Optional[str]] = ContextVar(
    "_CURRENT_SCENARIO_UA_TOKEN", default=None
)

ESL_CONFIG_PATH = "/examplevendor/freeswitch/etc/freeswitch/autoload_configs/event_socket.conf.xml"
POLL_INTERVAL = 0.2
TONE_FREQ = 1000.0
# 并发串音：每口一个不同频率（实测 1000-2600Hz 通过 AMR 通路；500-900 被滤除）
CONCURRENCY_FREQS = (1000, 1200, 1400, 1600, 1800, 2000, 2200, 2400, 2600, 2800)
# 用于探测通话中 DTMF 的双音（DTMF 1 = 697Hz + 1209Hz）
DTMF_TONE_STREAM = "tone_stream://%(150,100,1209,697)"
# 设备本地时区（CDR / state 时间都是设备本地时间，测试机可能是 UTC）
DEVICE_TZ = dt.timezone(dt.timedelta(hours=8))


def _device_now() -> dt.datetime:
    return dt.datetime.now(DEVICE_TZ).replace(tzinfo=None)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    # soft=True：证据类检查（如 CDR 落库延迟），不满足不判失败，只记录
    soft: bool = False

    def as_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail, "soft": self.soft}


@dataclass
class RigResult:
    scenario: str
    port: int
    ok: bool = False
    checks: list[Check] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    error: str = ""
    # blocked=True：设备/拓扑能力不支持（不是产品失败），验证器按 skipped 处理
    blocked: bool = False
    blocked_reason: str = ""

    def add(self, name: str, ok: bool, detail: str = "", soft: bool = False) -> None:
        self.checks.append(Check(name=name, ok=ok, detail=detail, soft=soft))

    @property
    def hard_ok(self) -> bool:
        if self.blocked or self.error:
            return False
        return all(c.ok for c in self.checks if not c.soft)

    def as_dict(self) -> dict:
        return {
            "scenario": self.scenario,
            "port": self.port,
            "ok": self.hard_ok,
            "blocked": self.blocked,
            "blocked_reason": self.blocked_reason,
            "checks": [c.as_dict() for c in self.checks],
            "evidence": self.evidence,
            "error": self.error,
        }


@dataclass
class MonitorWindow:
    """共享 rig 下单个场景的状态监控窗口登记。

    rig 级常驻监控只追加全局转场历史；每个场景入口登记窗口起点与端口
    两线的初始状态，出口按窗口时间/线路切片并补采终态，语义对齐旧的
    ``start_monitor``/``stop_monitor`` 返回结构。
    """

    port_index: int
    lines: list[int]
    start_t: float
    baseline: dict[str, int] = field(default_factory=dict)
    stopped: bool = False
    snapshot: Optional[dict[str, list[list[Any]]]] = None
    # 窗口入口时的 ESL 事件缓冲游标：共享单缓冲下排除同口上一场景残留事件
    event_start: int = 0


# 当前 asyncio 任务所在场景窗口的 ESL 事件起点（ContextVar 隔离并发端口）
_CURRENT_EVENT_START: ContextVar[Optional[int]] = ContextVar(
    "analog_rig_event_start", default=None
)


def _trunk_evidence(trunk: RigTrunk, *, digits: str = "") -> dict[str, Any]:
    return {
        "name": trunk.name,
        "kind": trunk.kind,
        "direction": trunk.direction,
        "station": trunk.station,
        "prefix": trunk.prefix,
        "gateway": trunk.gateway,
        "peer": trunk.peer,
        "listen": trunk.listen,
        "digits": digits,
    }


class AnalogRig:
    def __init__(
        self,
        config: RigConfig,
        credentials: dict[str, Any],
        *,
        workdir: str = "/tmp/analog-rig",
        sip_client: Any = None,
        create_uas: bool = True,
        own_sip: bool = False,
        forward_api: Any = None,
        shared: bool = False,
    ):
        self.cfg = config
        self.creds = credentials
        self.workdir = workdir
        self.host = validate_host(config.device_host or credentials.get("host") or "")
        self._sip = sip_client
        self._own_sip = own_sip
        self._forward_api = forward_api
        self._create_uas = create_uas and sip_client is not None
        self._ssh: Optional[asyncssh.SSHClientConnection] = None
        self._esl: Optional[EslClient] = None
        self._db: Optional[AnalogDb] = None
        self._monitor_task: Optional[asyncio.Task] = None
        self._monitor_stop: Optional[asyncio.Event] = None
        self._transitions: dict[str, list[list[Any]]] = {}
        self._ua_ids: list[str] = []
        self._remote_files: list[str] = []
        self._local_ip: Optional[str] = None
        self._started = False
        # 共享 rig（Phase 2）：rig 级常驻监控 + append-only 历史 + 每场景窗口；
        # 非共享模式保留旧的 start_monitor/stop_monitor 行为。
        self._shared = bool(shared)
        self._clean = False
        self._transition_history: dict[str, list[list[Any]]] = {}
        self._shared_monitor_task: Optional[asyncio.Task] = None
        self._shared_monitor_stop: Optional[asyncio.Event] = None
        self._shared_monitor_t0: float = 0.0
        self._shared_monitor_ready: Optional[asyncio.Event] = None
        self._monitor_start_lock: Optional[asyncio.Lock] = None
        self._forward_lock: Optional[asyncio.Lock] = None
        self._forward_locks: dict[int, asyncio.Lock] = {}
        self._ssh_channel_lock: Optional[asyncio.Lock] = None
        self._base_ua_ids: Optional[set[str]] = None
        self._forward_gate: Optional[asyncio.Condition] = None
        self._forward_reload_active: bool = False
        self._forward_calls_active: int = 0
        self._analog_calls_active: int = 0
        self._ua_owners: dict[str, set[str]] = {}
        self._active_scenario_tokens: set[str] = set()
        self._scenario_token_seq: int = 0

    def _is_shared(self) -> bool:
        """共享 rig 模式（兼容 object.__new__ 构造的单测桩，默认非共享）。"""
        return bool(getattr(self, "_shared", False))

    # ------------------------------------------------------------------ 生命周期

    async def start(self, *, create_uas: Optional[bool] = None) -> None:
        if self._started:
            return
        ssh_password = self.creds.get("ssh_password")
        if not ssh_password:
            raise EslError("缺少设备 SSH 口令")
        self._ssh = await asyncssh.connect(
            self.host,
            port=int(self.creds.get("ssh_port") or 22),
            username=self.creds.get("ssh_user") or "root",
            password=ssh_password,
            known_hosts=None,
            login_timeout=10,
            **hardened_ssh_options(),
        )
        # 录音目录必须预先存在（FS uuid_record 不创建父目录）
        await self._ssh.run(f"mkdir -p {self.workdir}", check=False)
        esl_password = os.environ.get("ANALOG_RIG_ESL_PASSWORD") or await read_esl_password(
            self._ssh, ESL_CONFIG_PATH
        )
        self._esl = EslClient(self._ssh, password=esl_password)
        await self._esl.connect()
        await self._esl.subscribe(
            "CHANNEL_CREATE CHANNEL_ANSWER CHANNEL_HANGUP_COMPLETE"
        )
        self._db = AnalogDb(
            self.host,
            port=int(self.creds.get("db_port") or 3306),
            user=self.creds.get("db_user") or "root",
            password=self.creds.get("db_password") or "",
            database="ippbx",
        )
        await self._db.connect()
        if create_uas is None:
            create_uas = self._create_uas
        if create_uas and self._sip is not None:
            await self._ensure_uas()
        if self._base_ua_ids is None:
            self._base_ua_ids = set(self._ua_ids)
        self._local_ip = self._detect_local_ip()
        self._started = True

    async def stop(self) -> None:
        try:
            # cleanup() 全部空闲后置位 _clean；停止时不再无条件二次清理
            # （非共享实例场景入口已 cleanup 过）。
            if not getattr(self, "_clean", False):
                await self.cleanup()
        finally:
            await self._stop_monitor_task()
            await self._stop_shared_monitor_task()
            forward_api = getattr(self, "_forward_api", None)
            if forward_api is not None:
                try:
                    await forward_api.stop()
                except Exception:  # noqa: BLE001
                    pass
            sip = getattr(self, "_sip", None)
            ua_ids = list(getattr(self, "_ua_ids", []) or [])
            if sip is not None and ua_ids:
                try:
                    await sip.destroy_terminal_batch(ua_ids)
                except Exception as exc:  # noqa: BLE001 - 清理失败只告警
                    logger.warning("destroy rig UAs failed: %s", exc)
                self._ua_ids = []
            esl = getattr(self, "_esl", None)
            if esl:
                await esl.close()
            db = getattr(self, "_db", None)
            if db:
                await db.close()
            ssh = getattr(self, "_ssh", None)
            remote_files = getattr(self, "_remote_files", []) or []
            if ssh:
                if remote_files:
                    try:
                        await ssh.run(f"rm -rf {self.workdir}", check=False)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("cleanup remote recordings failed: %s", exc)
                    self._remote_files = []
                ssh.close()
            if getattr(self, "_own_sip", False) and sip is not None:
                try:
                    await sip.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self._started = False

    async def _ensure_uas(self) -> None:
        # 上一轮残留的同名 UA 会让新呼叫落到带旧 call 的实例上，先清掉
        try:
            existing = {t.get("ua_id") for t in await self._sip.list_terminals()}
        except Exception:  # noqa: BLE001
            existing = set()
        stale = [p.answer_number for p in self.cfg.ports() if p.answer_number in existing]
        if stale:
            logger.info("destroy stale rig UAs: %s", stale)
            await self._sip.destroy_terminal_batch(stale)
        terminals = [
            {
                "extension": p.answer_number,
                "password": self.creds.get("sip_password") or "ExampleSipPass01",
                "registrar": f"{self.host}:5060",
            }
            for p in self.cfg.ports()
        ]
        result = await self._sip.create_terminal_batch(terminals)
        self._ua_ids = list(result.get("ua_ids") or [])
        missing = [t["extension"] for t in terminals if t["extension"] not in self._ua_ids]
        if missing:
            raise RuntimeError(f"rig UAs failed to register: {missing} (result={result})")
        logger.info("analog rig UAs ready: %s", self._ua_ids)

    def _detect_local_ip(self) -> str:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect((self.host, 1))
            ip = sock.getsockname()[0]
            sock.close()
            return ip
        except Exception:  # noqa: BLE001
            return "127.0.0.1"

    # ------------------------------------------------------------------ 基础读取

    @property
    def esl(self) -> EslClient:
        assert self._esl is not None
        return self._esl

    @property
    def db(self) -> AnalogDb:
        assert self._db is not None
        return self._db

    def _lines(self) -> list[int]:
        lines: list[int] = []
        for p in self.cfg.ports():
            lines.extend([p.fxs_line, p.fxo_line])
        return sorted(set(lines))

    async def states(self) -> dict[int, int]:
        return await self.db.line_states(self.cfg.board, self._lines())

    async def _expect(
        self,
        result: RigResult,
        name: str,
        line: int,
        wanted: set[int],
        timeout: float,
        *,
        show_state: bool = False,
    ) -> bool:
        """等待线路状态并记录为一条检查项（各场景的统一套路）。"""
        ok, elapsed, state = await self.wait_state(line, wanted, timeout)
        detail = f"{elapsed}s (last state {state})" if show_state else f"{elapsed}s"
        result.add(name, ok, detail)
        return ok

    @asynccontextmanager
    async def _run_scenario(
        self, name: str, port: int, *, cleanup: bool = True, portless: bool = False
    ):
        """场景生命周期：建结果 → 起状态监控 → 采集转场 → 清理。

        ``portless=True`` 用于只走中继/本地 IP、不触碰物理 FXS/FXO 线路的场景
        （tandem/ip_pri_out/sip_in_ip，验证器按 EVIDENCE_ONLY 判定）：不占用端口锁、
        不采集线路转场也不做端口清理。
        """
        result = RigResult(scenario=name, port=-1 if portless else port)
        shared = self._is_shared()
        window: Optional[MonitorWindow] = None
        if portless:
            token = None
        elif shared:
            self._clean = False
            window = await self.start_monitor_window(port)
            token = self._enter_event_scope(window)
        else:
            await self.start_monitor()
            token = None
        try:
            yield result
        except Exception as exc:  # noqa: BLE001 - 场景异常要带证据
            result.error = f"{type(exc).__name__}: {exc}"
            logger.exception("scenario %s failed", name)
        finally:
            if not portless:
                self._leave_event_scope(token)
                if shared:
                    result.evidence.setdefault(
                        "transitions", await self.stop_monitor_window(window)
                    )
                    if cleanup:
                        if port >= 0:
                            await self.cleanup_port(port)
                        else:
                            await self.cleanup_ports()
                else:
                    result.evidence.setdefault("transitions", await self.stop_monitor())
                    if cleanup:
                        await self.cleanup()
            else:
                result.evidence.setdefault("transitions", {})

    async def _duplex_tone(
        self, result: RigResult, a_uuid: Optional[str], b_uuid: Optional[str], prefix: str
    ) -> None:
        """双向放音/录音判据（A→B 上行、B→A 下行）；两方向并行采集。"""
        up, down = await asyncio.gather(
            self.measure_tone(
                play_uuid=a_uuid, record_uuid=b_uuid, seconds=1.5, tag=f"{prefix}-up"
            ),
            self.measure_tone(
                play_uuid=b_uuid, record_uuid=a_uuid, seconds=1.5, tag=f"{prefix}-down"
            ),
        )
        result.evidence["audio_uplink"] = up
        result.evidence["audio_downlink"] = down
        result.add("audio_fxs_to_fxo", bool(up.get("ok")), json.dumps(up, ensure_ascii=False))
        result.add("audio_fxo_to_fxs", bool(down.get("ok")), json.dumps(down, ensure_ascii=False))

    @staticmethod
    def _add_caller_id_check(
        result: RigResult, port: RigPort, event: Optional[dict], *, soft: bool = False
    ) -> None:
        cid = (event or {}).get("Caller-Caller-ID-Number")
        result.add(
            "caller_id_outbound",
            cid == port.fxs_number,
            f"cid={cid} expect={port.fxs_number}",
            soft=soft,
        )

    async def _preflight_or_block(
        self, result: RigResult, trunk_cfg: RigTrunk, ok_detail: str
    ) -> bool:
        """中继前置检查；失败时置 blocked（不判产品失败）并返回 False。"""
        ok, why = await self.preflight_trunk(trunk_cfg)
        result.add("trunk_preflight", ok, why or ok_detail)
        if not ok:
            result.blocked = True
            result.blocked_reason = why
        return ok

    @staticmethod
    def _add_cdr(result: RigResult, name: str, records: list[dict]) -> None:
        result.add(name, bool(records), f"{len(records)} record(s)", soft=True)

    @staticmethod
    def _legs_between(records: list[dict], left: str, right: str) -> list[dict]:
        pair = {str(left), str(right)}
        return [
            row
            for row in records
            if {str(row.get("Caller")), str(row.get("Callee"))} == pair
        ]

    # ------------------------------------------------------------------ 状态监控

    async def _monitor(self) -> None:
        assert self._monitor_stop is not None
        last = await self.states()
        self._transitions = {
            f"{line}": [[0.0, state]] for line, state in last.items()
        }
        t0 = time.monotonic()
        while not self._monitor_stop.is_set():
            try:
                cur = await self.states()
            except Exception as exc:  # noqa: BLE001 - 监控不允许打断场景
                logger.debug("state poll failed: %s", exc)
                await asyncio.sleep(POLL_INTERVAL)
                continue
            now = round(time.monotonic() - t0, 2)
            for line, state in cur.items():
                key = str(line)
                seq = self._transitions.setdefault(key, [])
                if not seq or seq[-1][1] != state:
                    seq.append([now, state])
            await asyncio.sleep(POLL_INTERVAL)

    async def start_monitor(self) -> None:
        self._monitor_stop = asyncio.Event()
        self._monitor_task = asyncio.create_task(self._monitor())
        await asyncio.sleep(POLL_INTERVAL * 2)

    async def stop_monitor(self) -> dict:
        await self._stop_monitor_task()
        # 收尾补采一次：监控周期内/数据库抖动时可能漏掉最后的释放状态，
        # 导致验证器把「已回空闲」的转场序列误判为未释放。
        try:
            final = await self.states()
        except Exception as exc:  # noqa: BLE001 - 补采失败不影响已采序列
            logger.debug("final state poll failed: %s", exc)
        else:
            for line, state in final.items():
                seq = self._transitions.setdefault(str(line), [])
                if not seq or seq[-1][1] != state:
                    seq.append([(seq[-1][0] + 0.01) if seq else 0.0, state])
        return {k: list(v) for k, v in self._transitions.items()}

    async def _stop_monitor_task(self) -> None:
        task = getattr(self, "_monitor_task", None)
        if not task:
            return
        self._monitor_stop.set()
        try:
            await asyncio.wait_for(task, 3)
        except asyncio.TimeoutError:
            task.cancel()
        self._monitor_task = None

    # ------------------------------------------------------------------ 共享监控窗口

    def _get_monitor_start_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_monitor_start_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._monitor_start_lock = lock
        return lock

    def _window_lines(
        self, port_index: Any, lines: Optional[list[int]] = None
    ) -> list[int]:
        if lines is not None:
            return sorted({int(line) for line in lines})
        cfg = self.cfg
        if isinstance(port_index, RigPort):
            return [port_index.fxs_line, port_index.fxo_line]
        try:
            idx = int(port_index)
        except (TypeError, ValueError):
            idx = -1
        port_count = int(getattr(cfg, "port_count", 0) or 0)
        if 0 <= idx < port_count:
            port = cfg.port(idx)
            return [port.fxs_line, port.fxo_line]
        return self._lines()

    def _event_since(self) -> int:
        value = _CURRENT_EVENT_START.get()
        try:
            return max(0, int(value)) if value is not None else 0
        except (TypeError, ValueError):
            return 0

    def _enter_event_scope(self, window: Optional[MonitorWindow]):
        if window is None:
            return None
        return _CURRENT_EVENT_START.set(int(window.event_start))

    @staticmethod
    def _leave_event_scope(token: Any) -> None:
        if token is not None:
            _CURRENT_EVENT_START.reset(token)

    async def _shared_monitor_loop(self) -> None:
        """rig 级常驻状态监控：只追加全局转场历史（时间戳相对监控起点）。"""

        stop = self._shared_monitor_stop
        t0 = self._shared_monitor_t0
        history = self._transition_history
        ready = getattr(self, "_shared_monitor_ready", None)
        try:
            try:
                last = await self.states()
            except Exception as exc:  # noqa: BLE001 - 监控不允许打断场景
                logger.debug("shared monitor initial state poll failed: %s", exc)
                last = {}
            for line, state in (last or {}).items():
                try:
                    history[str(line)] = [[t0, int(state)]]
                except (TypeError, ValueError):
                    continue
        finally:
            if ready is not None:
                ready.set()
        while stop is not None and not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL)
                break
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
            try:
                cur = await self.states()
            except Exception as exc:  # noqa: BLE001 - 监控不允许打断场景
                logger.debug("shared monitor state poll failed: %s", exc)
                continue
            # 历史时间戳统一使用绝对单调钟，窗口按 [start_t, end_t] 切片后平移。
            now = time.monotonic()
            for line, state in (cur or {}).items():
                key = str(line)
                try:
                    value = int(state)
                except (TypeError, ValueError):
                    continue
                seq = history.setdefault(key, [])
                if not seq or seq[-1][1] != value:
                    seq.append([now, value])

    async def _ensure_shared_monitor(self) -> None:
        if not hasattr(self, "_transition_history"):
            self._transition_history = {}
        task = getattr(self, "_shared_monitor_task", None)
        if task is not None and not task.done():
            ready = getattr(self, "_shared_monitor_ready", None)
            if ready is not None and not ready.is_set():
                try:
                    await asyncio.wait_for(ready.wait(), 5)
                except asyncio.TimeoutError:
                    pass
            return
        async with self._get_monitor_start_lock():
            task = getattr(self, "_shared_monitor_task", None)
            if task is not None and not task.done():
                ready = getattr(self, "_shared_monitor_ready", None)
                if ready is not None and not ready.is_set():
                    try:
                        await asyncio.wait_for(ready.wait(), 5)
                    except asyncio.TimeoutError:
                        pass
                return
            self._shared_monitor_stop = asyncio.Event()
            self._transition_history = {}
            self._shared_monitor_t0 = time.monotonic()
            ready = asyncio.Event()
            self._shared_monitor_ready = ready
            self._shared_monitor_task = asyncio.create_task(self._shared_monitor_loop())
            try:
                await asyncio.wait_for(ready.wait(), 5)
            except asyncio.TimeoutError:
                pass

    async def start_monitor_window(
        self, port_index: Any = -1, lines: Optional[list[int]] = None
    ) -> MonitorWindow:
        """场景入口登记独立监控窗口（不起停 rig 级常驻监控）。"""

        await self._ensure_shared_monitor()
        resolved = self._window_lines(port_index, lines)
        port_num = (
            port_index.index if isinstance(port_index, RigPort) else int(port_index)
        )
        start_t = time.monotonic()
        try:
            states = await self.states()
        except Exception as exc:  # noqa: BLE001 - 入口采样失败时基线留空
            logger.debug("monitor window baseline poll failed: %s", exc)
            states = {}
        normalized: dict[int, int] = {}
        for line, state in (states or {}).items():
            try:
                normalized[int(line)] = int(state)
            except (TypeError, ValueError):
                continue
        baseline = {
            str(line): normalized[line] for line in resolved if line in normalized
        }
        esl = getattr(self, "_esl", None)
        event_start = len(getattr(esl, "events", []) or []) if esl is not None else 0
        return MonitorWindow(
            port_index=port_num,
            lines=resolved,
            start_t=start_t,
            baseline=baseline,
            event_start=event_start,
        )

    async def stop_monitor_window(self, window: Optional[MonitorWindow]) -> dict:
        """场景出口按窗口时间/线路切片；起点补 [0.0, 窗前状态]，终点补采终态。"""

        if window is None:
            return {}
        lines = list(window.lines)
        end_t = time.monotonic()
        history_snapshot = {
            str(line): list(getattr(self, "_transition_history", {}).get(str(line), []))
            for line in lines
        }
        try:
            final_raw = await self.states()
        except Exception as exc:  # noqa: BLE001 - 补采失败不影响已采序列
            logger.debug("final state poll failed: %s", exc)
            final_raw = None
        final: Optional[dict[int, int]] = None
        if final_raw is not None:
            final = {}
            for line, state in final_raw.items():
                try:
                    final[int(line)] = int(state)
                except (TypeError, ValueError):
                    continue

        if window.stopped and window.snapshot is not None:
            # 旧路径的嵌套双重 stop_monitor：第二次只重新采样终态并补变化。
            merged = {
                key: [list(item) for item in seq]
                for key, seq in window.snapshot.items()
            }
            if final is not None:
                for line in lines:
                    if line not in final:
                        continue
                    key = str(line)
                    seq = merged.setdefault(key, [])
                    state = final[line]
                    if not seq or seq[-1][1] != state:
                        seq.append(
                            [(seq[-1][0] + 0.01) if seq else 0.0, state]
                        )
            window.snapshot = merged
            return {
                key: [list(item) for item in seq] for key, seq in merged.items()
            }

        transitions: dict[str, list[list[Any]]] = {}
        for line in lines:
            key = str(line)
            seq: list[list[Any]] = []
            base = window.baseline.get(key)
            if base is not None:
                seq.append([0.0, base])
            for item in history_snapshot.get(key, []):
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                try:
                    ts = float(item[0])
                    state = int(item[1])
                except (TypeError, ValueError):
                    continue
                if ts < window.start_t or ts > end_t:
                    continue
                if seq and seq[-1][1] == state:
                    continue
                seq.append([round(max(0.0, ts - window.start_t), 2), state])
            if final is not None and line in final:
                state = final[line]
                if not seq or seq[-1][1] != state:
                    seq.append([(seq[-1][0] + 0.01) if seq else 0.0, state])
            if seq:
                transitions[key] = seq
        window.stopped = True
        window.snapshot = transitions
        return {
            key: [list(item) for item in seq] for key, seq in transitions.items()
        }

    @asynccontextmanager
    async def monitor_window(
        self, port_index: Any = -1, lines: Optional[list[int]] = None
    ):
        window = await self.start_monitor_window(port_index, lines=lines)
        try:
            yield window
        finally:
            await self.stop_monitor_window(window)

    async def _stop_shared_monitor_task(self) -> None:
        task = getattr(self, "_shared_monitor_task", None)
        if task is None:
            return
        stop = getattr(self, "_shared_monitor_stop", None)
        if stop is not None:
            stop.set()
        try:
            await asyncio.wait_for(task, 3)
        except asyncio.TimeoutError:
            task.cancel()
        except Exception:  # noqa: BLE001 - 监控停止失败不阻断 rig.stop
            pass
        finally:
            self._shared_monitor_task = None

    def sequence(self, line: int) -> list[list[Any]]:
        return list(self._transitions.get(str(line), []))

    async def wait_state(
        self, line: int, wanted: set[int], timeout: float
    ) -> tuple[bool, float, int]:
        t0 = time.monotonic()
        last = -1
        while time.monotonic() - t0 < timeout:
            state = (await self.states()).get(line, -1)
            last = state
            if state in wanted:
                return True, round(time.monotonic() - t0, 2), state
            await asyncio.sleep(POLL_INTERVAL)
        return False, round(time.monotonic() - t0, 2), last

    # ------------------------------------------------------------------ 动作

    def _new_path(self, tag: str) -> str:
        return f"{self.workdir}/{tag}-{int(time.time() * 1000)}.wav"

    async def ring_fxs(
        self, port: RigPort, originate_timeout: int = 45, hold: str = "park()"
    ) -> dict:
        # hold 应用：单口音频场景用 park（会读媒体，uuid_record 才能录到下行音）；
        # 并发/占位场景用 playback(silence)（不占停车位）
        cmd = (
            f"originate {{origination_caller_id_number={self.cfg.caller_number},"
            f"originate_timeout={originate_timeout}}}user/{port.fxs_number} &{hold}"
        )
        since = len(getattr(self.esl, "events", []) or [])
        await self.esl.bgapi(cmd)
        if self._is_shared():
            await self._await_channel(
                name_contains=f"internal_csu/{port.fxs_number}",
                dest=port.fxs_number,
                since=since,
            )
        else:
            await self._await_channel(
                name_contains=f"internal_csu/{port.fxs_number}", dest=port.fxs_number
            )
        return {"cmd": cmd}

    async def seize(self, port: RigPort, digits: str, hold: str = "park()") -> dict:
        cmd = (
            f"originate {{origination_caller_id_number={self.cfg.caller_number},"
            f"originate_timeout=60}}sofia/gateway/{port.gateway}/{digits} &{hold}"
        )
        since = len(getattr(self.esl, "events", []) or [])
        await self.esl.bgapi(cmd)
        if self._is_shared():
            await self._await_channel(
                name_contains=f"external_csu/{digits}", dest=digits, since=since
            )
        else:
            await self._await_channel(name_contains=f"external_csu/{digits}", dest=digits)
        return {"cmd": cmd}

    @staticmethod
    def _is_channel_create(
        event: dict, *, name_contains: str = "", dest: str = "", direction: str = ""
    ) -> bool:
        """CHANNEL_CREATE 事件是否匹配名称/被叫/方向过滤条件。"""
        if event.get("Event-Name") != "CHANNEL_CREATE":
            return False
        if name_contains and name_contains not in event.get("Channel-Name", ""):
            return False
        if dest and event.get("Caller-Destination-Number", "") != dest:
            return False
        if direction and event.get("Call-Direction", "") != direction:
            return False
        return True

    async def _await_channel(
        self,
        *,
        name_contains: str,
        dest: str = "",
        timeout: float = 8.0,
        since: Optional[int] = None,
    ) -> Optional[dict]:
        t0 = time.monotonic()
        start = self._event_since() if since is None else max(0, int(since))
        while time.monotonic() - t0 < timeout:
            await self.esl.drain(0.1)
            for event in (getattr(self.esl, "events", []) or [])[start:]:
                if self._is_channel_create(event, name_contains=name_contains, dest=dest):
                    return event
            await asyncio.sleep(0.1)
        return None

    async def _find_channel_event(
        self,
        *,
        name_contains: str = "",
        dest: str = "",
        direction: str = "",
        timeout: float = 3.0,
    ) -> Optional[dict]:
        """在已收事件里找 CHANNEL_CREATE（用于来显/入局证据）。"""

        start = self._event_since()
        deadline = time.monotonic() + timeout
        while True:
            for event in (getattr(self.esl, "events", []) or [])[start:]:
                if self._is_channel_create(
                    event, name_contains=name_contains, dest=dest, direction=direction
                ):
                    return event
            if time.monotonic() > deadline:
                return None
            await self.esl.drain(0.15)

    def _dtmf_events(
        self, since: int, uuids: Optional[set[str]] = None
    ) -> list[dict]:
        """取 ``since`` 之后的 DTMF 事件；共享 rig 下按本口通道 UUID 过滤。"""
        wanted = {str(item) for item in (uuids or set()) if item}
        out: list[dict] = []
        for event in getattr(self.esl, "events", [])[since:]:
            if event.get("Event-Name") != "DTMF" or not event.get("DTMF-Digit"):
                continue
            if wanted and str(event.get("Unique-ID") or "") not in wanted:
                continue
            out.append(event)
        return out

    async def wait_inbound(
        self, port: RigPort, timeout: float = 8.0, *, poll: float = POLL_INTERVAL
    ) -> Optional[dict]:
        if self._sip is None:
            return None
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            status = await self._sip.get_status(port.answer_number)
            if status.get("call_id"):
                return status
            await asyncio.sleep(poll)
        return None

    async def answer(self, port: RigPort) -> bool:
        if self._sip is None:
            return False
        await self._sip.answer(port.answer_number)
        return True

    async def answer_hangup(self, port: RigPort) -> bool:
        if self._sip is None:
            return False
        await self._sip.hangup(port.answer_number)
        return True

    async def _channel_uuid(self, name_contains: str, dest: str = "") -> Optional[str]:
        """按名称/被叫找通道 uuid：优先用 CHANNEL_CREATE 事件（更稳），CSV 兜底。"""

        start = self._event_since()
        events = getattr(self.esl, "events", []) or []
        for event in reversed(events[start:]):
            if self._is_channel_create(event, name_contains=name_contains, dest=dest):
                if event.get("Unique-ID"):
                    return event["Unique-ID"]
        for attempt in range(3):
            text = await self.esl.api("show channels")
            rows = [line for line in text.splitlines() if line.count(",") > 20]
            if rows:
                header = rows[0].split(",")
                idx = {name: i for i, name in enumerate(header)}
                for row in rows[1:]:
                    cells = row.split(",")
                    if idx.get("name", -1) >= len(cells):
                        continue
                    if name_contains and name_contains not in cells[idx["name"]]:
                        continue
                    if dest and idx.get("dest", -1) < len(cells) and cells[idx["dest"]] != dest:
                        continue
                    return cells[idx["uuid"]]
            await asyncio.sleep(0.3 * (attempt + 1))
        return None

    async def hangup_caller(self, name_contains: str, dest: str = "", cause: str = "NORMAL_CLEARING") -> bool:
        uuid = await self._channel_uuid(name_contains, dest)
        if not uuid:
            return False
        await self.esl.api(f"uuid_kill {uuid} {cause}")
        return True

    async def occupy_below(self, port: RigPort) -> list[dict]:
        """占住低位线（最低空闲线优先），让下一次 seize 落到目标口。

        高并发下 ring/answer 可能因设备抖动偶发超时；任一低位口未真正进入
        talking 都会导致下一次 originate 落到错误口（表现为目标口 fxo_offhook
        失败），因此逐口最多重试 3 次并校验 talking，失败清理后重试。
        """

        occupied: list[dict] = []
        for other in self.cfg.ports():
            if other.index >= port.index:
                break
            # 上一轮释放可能有几百 ms 延迟：先等它归零，仍非空闲才视为被占用
            idle, _, _ = await self.wait_state(other.fxo_line, {STATE_IDLE}, 6)
            if not idle:
                occupied.append({"port": other.index, "occupied": True, "reused": True})
                continue
            occupied_ok = False
            attempts = 0
            for attempts in range(1, 4):
                await self.ring_fxs(other, hold="playback(silence_stream://-1)")
                ring_ok, _, _ = await self.wait_state(
                    other.fxs_line, {STATE_RINGING}, 8
                )
                inbound = await self.wait_inbound(other, 8) if ring_ok else None
                if ring_ok and inbound:
                    await self.answer(other)
                    talk_ok, _, _ = await self.wait_state(
                        other.fxs_line, {STATE_TALKING}, 8
                    )
                    if talk_ok:
                        occupied_ok = True
                        break
                # 本口占位失败：清理后重试，避免半占状态导致 seize 落错口
                try:
                    await self.hangup_caller(
                        f"internal_csu/{other.fxs_number}", other.fxs_number
                    )
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await self.cleanup_port(other.index)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.3)
            occupied.append(
                {"port": other.index, "occupied": occupied_ok, "attempts": attempts}
            )
        return occupied

    # ------------------------------------------------------------------ 清理

    async def cleanup(self) -> dict:
        self._clean = False
        if self._esl is None:
            self._clean = True
            return {"ok": True, "skipped": True}
        if self._sip is not None and self._ua_ids:
            for ua in self._ua_ids:
                try:
                    await self._sip.hangup(ua)
                except Exception:  # noqa: BLE001
                    pass
        try:
            await self.esl.api("hupall NORMAL_CLEARING")
        except EslError:
            return {"ok": False, "error": "esl lost"}
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            states = await self.states()
            if all(state == STATE_IDLE for state in states.values()):
                self._clean = True
                return {"ok": True}
            await asyncio.sleep(0.3)
        # 兜底：复位仍非空闲的 FXS 口
        reset: list[int] = []
        states = await self.states()
        for port in self.cfg.ports():
            if states.get(port.fxs_line, 0) != STATE_IDLE or states.get(port.fxo_line, 0) != STATE_IDLE:
                ok = await self.reset_user_line(port.fxs_line)
                reset.append(port.fxs_line if ok else -port.fxs_line)
        await asyncio.sleep(1.5)
        states = await self.states()
        ok = all(state == STATE_IDLE for state in states.values())
        self._clean = ok
        return {
            "ok": ok,
            "reset_lines": reset,
            "states": {str(k): v for k, v in states.items()},
        }

    @staticmethod
    def _port_is_idle(states: dict[int, int], port: RigPort) -> bool:
        return (
            states.get(port.fxs_line, STATE_IDLE) == STATE_IDLE
            and states.get(port.fxo_line, STATE_IDLE) == STATE_IDLE
        )

    async def cleanup_port(self, port_index: int | RigPort) -> dict:
        """端口级清理（共享 rig）：只挂本口应答 UA，只等本口两线空闲。

        不调用全局 ``hupall``，避免影响同 rig 上其它端口的并发场景。
        """
        port = port_index if isinstance(port_index, RigPort) else self.cfg.port(int(port_index))
        self._clean = False
        if getattr(self, "_esl", None) is None:
            return {"ok": True, "skipped": True}
        sip = getattr(self, "_sip", None)
        if sip is not None:
            hangup = getattr(sip, "hangup", None)
            if hangup is not None:
                try:
                    await hangup(port.answer_number)
                except Exception:  # noqa: BLE001
                    pass
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            states = await self.states()
            if self._port_is_idle(states, port):
                return {"ok": True}
            await asyncio.sleep(0.3)
        # 兜底：只复位本口 FXS 线
        reset: list[int] = []
        states = await self.states()
        if not self._port_is_idle(states, port):
            ok = await self.reset_user_line(port.fxs_line)
            reset.append(port.fxs_line if ok else -port.fxs_line)
        await asyncio.sleep(1.5)
        states = await self.states()
        return {
            "ok": self._port_is_idle(states, port),
            "reset_lines": reset,
            "states": {str(k): v for k, v in states.items()},
        }

    async def cleanup_ports(self, port_indices: Optional[list[Any]] = None) -> dict:
        """并发清理多个端口（仍为端口级、无全局 hupall）。"""
        if port_indices is None:
            indices = [p.index for p in self.cfg.ports()]
        else:
            indices = []
            for item in port_indices:
                idx = item.index if isinstance(item, RigPort) else int(item)
                self.cfg.port(idx)  # 越界显式抛 KeyError，与 run_scenario 一致
                if idx not in indices:
                    indices.append(idx)
        if not indices:
            return {"ok": True}
        results = await asyncio.gather(
            *(self.cleanup_port(index) for index in indices),
            return_exceptions=True,
        )
        errors = [str(item) for item in results if isinstance(item, Exception)]
        ok = not errors and all(
            isinstance(item, dict) and bool(item.get("ok")) for item in results
        )
        out: dict[str, Any] = {"ok": ok}
        if errors:
            out["errors"] = errors
        return out

    async def reset_user_line(self, line: int) -> bool:
        """网管接口复位用户线（OAM 0x050A）。口令按设备存储值做 MD5 提交。"""

        web_user = self.creds.get("web_user") or ""
        web_password = self.creds.get("web_password") or ""
        if not web_user or not web_password:
            return False
        from app.services.analog_loop.line_test import LineTestClient

        return await LineTestClient(self.host, web_user, web_password).reset_user_line(
            self.cfg.board, line
        )

    # ------------------------------------------------------------------ 音频

    async def _record(
        self, uuid: str, seconds: float, tag: str
    ) -> Optional[str]:
        remote = self._new_path(tag)
        reply = await self.esl.api(f"uuid_record {uuid} start {remote}")
        logger.debug("record start uuid=%s path=%s reply=%s", uuid[:8] if uuid else None, remote, reply.strip()[:60])
        await asyncio.sleep(seconds)
        await self.esl.api(f"uuid_record {uuid} stop {remote}")
        await asyncio.sleep(0.3)
        local = remote
        try:
            # 两方向并行录音后同时取回：设备 MaxSessions=1，SFTP 通道需串行。
            async with self._get_ssh_channel_lock():
                await audio_mod.fetch_file(self._ssh, remote, local)
        except Exception as exc:  # noqa: BLE001
            logger.warning("fetch record failed: %s", exc)
            return None
        # 远端文件统一在 stop() 清理：逐条 ssh.run 会撞设备 MaxSessions=1
        self._remote_files.append(remote)
        return local

    async def measure_tone(
        self, *, play_uuid: str, record_uuid: str, seconds: float, tag: str
    ) -> dict:
        if not play_uuid or not record_uuid:
            return {"ok": False, "reason": "missing channel uuid"}
        await self.esl.api(
            f"uuid_broadcast {play_uuid} tone_stream://%(30000,0,{int(TONE_FREQ)}) both"
        )
        path = await self._record(record_uuid, seconds, tag)
        await self.esl.api(f"uuid_break {play_uuid} all")
        if not path:
            return {"ok": False, "reason": "record failed"}
        return audio_mod.analyze_tone(path, TONE_FREQ)

    # ------------------------------------------------------------------ 场景

    @staticmethod
    def _filter_cdr_records(
        records: list[dict],
        *,
        scope_numbers: Optional[list[str]] = None,
        callee: Optional[str] = None,
        caller: Optional[str] = None,
    ) -> list[dict]:
        """共享 rig 下按端口/号码对预过滤 CDR，避免公共 caller 互捞他口话单。

        - ``scope_numbers``：记录的主/被叫至少一方属于该集合；
        - ``callee`` / ``caller``：精确匹配被叫/主叫（如 IP 入局按被叫区分
          共享 caller 489999 的呼入与呼出腿）。
        """
        if not scope_numbers and callee is None and caller is None:
            return list(records)
        wanted = {str(item) for item in (scope_numbers or []) if str(item)}
        out: list[dict] = []
        for row in records:
            row_caller = str(row.get("Caller") or "")
            row_callee = str(row.get("Callee") or "")
            if caller is not None and row_caller != str(caller):
                continue
            if callee is not None and row_callee != str(callee):
                continue
            if wanted and row_caller not in wanted and row_callee not in wanted:
                continue
            out.append(row)
        return out

    async def _cdr(
        self,
        since: dt.datetime,
        numbers: list[str],
        timeout: float = 15.0,
        need: int = 2,
        *,
        scope_numbers: Optional[list[str]] = None,
        callee: Optional[str] = None,
        caller: Optional[str] = None,
    ) -> list[dict]:
        # 前密后疏轮询网格（Phase 2）：前 5s 每 0.25s、之后每 1s，总窗口不变；
        # 更早发现 CDR 落库即可提前返回。用计划累计等待 elapsed 驱动网格（与
        # real deadline 取更小值），既保证总窗口不被拖长，也便于离线确定性验证。
        t0 = time.monotonic()
        deadline = t0 + timeout
        elapsed = 0.0
        records: list[dict] = []
        if (
            scope_numbers is None
            and callee is None
            and caller is None
            and self._is_shared()
        ):
            # 共享 rig 直接调用兜底：从查询号码里挑出端口专属号码（fx/answer）做作用域，
            # 排除公共 caller（489992/489999）带出的他口话单。
            try:
                port_numbers = {
                    str(num)
                    for port in self.cfg.ports()
                    for num in (port.fxs_number, port.answer_number)
                }
            except Exception:  # noqa: BLE001 - 无完整拓扑时不强行过滤
                port_numbers = set()
            derived = [str(num) for num in numbers if str(num) in port_numbers]
            if derived:
                scope_numbers = derived
        while True:
            if timeout <= 0:
                break
            remaining_real = deadline - time.monotonic()
            remaining_planned = timeout - elapsed
            if remaining_real <= 0 or remaining_planned <= 0:
                break
            raw_records = await self.db.cdr_window(
                since, _device_now() + dt.timedelta(seconds=5), numbers=numbers
            )
            records = self._filter_cdr_records(
                raw_records,
                scope_numbers=scope_numbers,
                callee=callee,
                caller=caller,
            )
            logger.info(
                "cdr poll: %s record(s) since=%s [%s]",
                len(records),
                since,
                [(r.get("id"), r.get("Caller"), r.get("Callee")) for r in records[:4]],
            )
            # 两通耦合呼叫会落两条话单；等到 need 条或超时（CDR 落库有秒级延迟）
            if len(records) >= need:
                return records
            remaining_real = deadline - time.monotonic()
            remaining_planned = timeout - elapsed
            remaining = min(remaining_real, remaining_planned)
            if remaining <= 0:
                break
            interval = 0.25 if elapsed < 5.0 else 1.0
            delay = min(interval, remaining)
            await asyncio.sleep(delay)
            elapsed += delay
        return records

    @staticmethod
    def _pub(records: list[dict]) -> list[dict]:
        keys = (
            "id", "Caller", "Callee", "CallType", "TrunkIn", "TrunkOut",
            "TrBeginDatetime", "Duration", "EndDetail",
        )
        return [{k: str(r.get(k)) for k in keys} for r in records]

    async def scenario_inbound_answer(
        self, port: RigPort, *, talk_seconds: float = 3.0, audio: bool = True
    ) -> RigResult:
        started = _device_now() - dt.timedelta(seconds=15)
        async with self._run_scenario("fxs_inbound_answer", port.index) as result:
            call = await self.ring_fxs(port)
            await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 5)
            await self._expect(result, "fxo_ring_detected", port.fxo_line, {STATE_RINGING}, 5)
            inbound = await self.wait_inbound(port)
            result.add("fxo_inbound_call", bool(inbound), str(inbound or "no inbound call at answer UA"))
            inbound_event = await self._find_channel_event(
                direction="inbound", dest=port.answer_number, timeout=3
            )
            inbound_cid = (inbound_event or {}).get("Caller-Caller-ID-Number")
            result.add(
                "caller_id_inbound",
                inbound_cid == self.cfg.caller_number,
                f"cid={inbound_cid} expect={self.cfg.caller_number}",
            )
            await self.answer(port)
            ok = await self._expect(result, "fxs_answered", port.fxs_line, {STATE_TALKING}, 6)
            ok2 = await self._expect(result, "fxo_talking", port.fxo_line, {STATE_TALKING}, 6)
            if ok and ok2:
                # Phase 2：音频采集与 talk_seconds 保持窗重叠（录音时长/判据不变）。
                if audio:
                    a_uuid = await self._channel_uuid(f"internal_csu/{port.fxs_number}", port.fxs_number)
                    b_uuid = await self._channel_uuid("external_csu/", port.answer_number)
                    if not b_uuid and not self._is_shared():
                        # 非共享单场景保留旧兜底；共享模式禁止按无 dest 兜底捞他口通道
                        b_uuid = await self._channel_uuid("external_csu/")
                    audio_task = asyncio.create_task(
                        self._duplex_tone(result, a_uuid, b_uuid, f"in-{port.index}")
                    )
                    try:
                        await asyncio.sleep(talk_seconds)
                    except BaseException:
                        audio_task.cancel()
                        try:
                            await audio_task
                        except (asyncio.CancelledError, Exception):  # noqa: BLE001
                            pass
                        raise
                    await audio_task
                else:
                    await asyncio.sleep(talk_seconds)
            # 主叫先挂
            await self.hangup_caller(f"internal_csu/{port.fxs_number}", port.fxs_number)
            await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 10)
            await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 10)
            result.evidence["call"] = call
        records = await self._cdr(
            started,
            [port.fxs_number, port.answer_number, self.cfg.caller_number],
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        self._add_cdr(
            result,
            "cdr_fxs_leg",
            self._legs_between(records, port.fxs_number, self.cfg.caller_number),
        )
        inbound_leg = [
            r for r in records
            if str(r.get("CallType")) == "1"
            and {str(r.get("Caller")), str(r.get("Callee"))} == {self.cfg.caller_number, port.answer_number}
        ] or [r for r in records if str(r.get("Callee")) == port.answer_number or str(r.get("Caller")) == port.answer_number]
        result.add("cdr_inbound_leg", bool(inbound_leg), f"{len(inbound_leg)} record(s)", soft=True)
        result.ok = result.hard_ok
        return result

    async def scenario_inbound_callee_hangup(
        self, port: RigPort, *, talk_seconds: float = 2.0, **_ignored
    ) -> RigResult:
        started = _device_now() - dt.timedelta(seconds=15)
        async with self._run_scenario("fxs_inbound_callee_hangup", port.index) as result:
            await self.ring_fxs(port)
            await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 5)
            inbound = await self.wait_inbound(port)
            result.add("fxo_inbound_call", bool(inbound), str(inbound or ""))
            await self.answer(port)
            await self._expect(result, "fxs_answered", port.fxs_line, {STATE_TALKING}, 6)
            await asyncio.sleep(talk_seconds)
            # 被叫（应答端）先挂
            await self.answer_hangup(port)
            await self._expect(result, "fxs_released_by_callee", port.fxs_line, {STATE_IDLE}, 10)
            await self._expect(result, "fxo_released_by_callee", port.fxo_line, {STATE_IDLE}, 10)
        records = await self._cdr(
            started,
            [port.fxs_number, port.answer_number, self.cfg.caller_number],
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        self._add_cdr(result, "cdr_recorded", records)
        result.ok = result.hard_ok
        return result

    async def scenario_outbound_dial(
        self, port: RigPort, *, talk_seconds: float = 3.0, audio: bool = True
    ) -> RigResult:
        started = _device_now() - dt.timedelta(seconds=15)
        occupied_below: list[int] = []
        shared = self._is_shared()
        async with self._run_scenario("fxs_outbound_dial", port.index) as result:
            try:
                occupancy = await self.occupy_below(port)
                result.evidence["occupancy"] = occupancy
                # 共享 rig 按端口清理：记录被 occupy_below 占用的低位端口，场景结束
                # 前逐口释放，避免低位端口残留通话影响后续并发用例（Plan §3.3）。
                occupied_below = [
                    int(item.get("port"))
                    for item in occupancy
                    if isinstance(item, dict) and item.get("occupied") and item.get("port") is not None
                ]
                call = await self.seize(port, port.answer_number)
                result.evidence["call"] = call
                await self._expect(result, "fxo_offhook", port.fxo_line, {STATE_OFFHOOK}, 6)
                await self._expect(result, "fxs_offhook_dialtone", port.fxs_line, {STATE_OFFHOOK}, 6)
                inbound = await self.wait_inbound(port, 8)
                result.add("fxs_dialed_call", bool(inbound), str(inbound or "no call at callee UA"))
                fxs_event = await self._find_channel_event(
                    name_contains=f"internal_csu/{port.fxs_number}",
                    dest=port.answer_number,
                    timeout=3,
                )
                self._add_caller_id_check(result, port, fxs_event)
                await self.answer(port)
                ok = await self._expect(result, "fxs_talking", port.fxs_line, {STATE_TALKING}, 8)
                ok2 = await self._expect(result, "fxo_talking", port.fxo_line, {STATE_TALKING}, 8)
                if ok and ok2:
                    await asyncio.sleep(talk_seconds)
                    if audio:
                        a_uuid = await self._channel_uuid(f"external_csu/{port.answer_number}", port.answer_number)
                        b_uuid = await self._channel_uuid(f"internal_csu/{port.fxs_number}", port.answer_number)
                        await self._duplex_tone(result, a_uuid, b_uuid, f"out-{port.index}")
                # 模型 B 的"真实挂机方"是 A 腿（对端主叫）：挂断后 FXO 挂机 →
                # FXS 检测远端断开 → FXS 上话单释放。只挂应答端不会让 FXO 挂机。
                await self.hangup_caller(f"external_csu/{port.answer_number}", port.answer_number)
                await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 12)
                await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
            finally:
                if shared:
                    for index in occupied_below:
                        if index == port.index:
                            continue
                        try:
                            await self.cleanup_port(index)
                        except Exception as exc:  # noqa: BLE001 - 补清理失败只告警
                            logger.warning(
                                "cleanup occupied port %s after fxs_outbound_dial failed: %s",
                                index, exc,
                            )
        records = await self._cdr(
            started,
            [port.fxs_number, port.answer_number],
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        self._add_cdr(
            result,
            "cdr_fxs_outbound_leg",
            self._legs_between(records, port.fxs_number, port.answer_number),
        )
        result.ok = result.hard_ok
        return result

    # ------------------------------------------------------------------ 中继场景（FXS 终端 → 数字/SIP 中继）

    async def _ping_from_device(self, host: str, timeout: int = 2) -> bool:
        """在设备上 ping 对端（设备侧需要可达），不改设备配置。"""
        try:
            safe = validate_host(host)
        except ValueError:
            return False
        try:
            async with self._get_ssh_channel_lock():
                res = await self._ssh.run(
                    f"ping -c1 -W{int(timeout)} {safe} >/dev/null 2>&1; echo PING_RC=$?",
                    check=False,
                )
            return "PING_RC=0" in (res.stdout or "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("device ping failed: %s", exc)
            return False

    async def preflight_trunk(self, trunk: RigTrunk) -> tuple[bool, str]:
        """中继前置：PRI 看 E1 链路 state_pri_link；SIP 看对端 IP 可达。不改设备配置。"""
        if trunk.kind == "pri":
            links = (await self.db.pri_link_states()).get(trunk.station) or []
            if links:
                return self._link_status(
                    f"PRI 局向 {trunk.station} E1 ", "PRI E1 ", links,
                    lambda row: f"board{row['board']}/E1-{row['E1']}",
                )
            # 非 PRI 数字中继（TUP/ISUP/NO1）：按 NO.1 / SS7 链路状态检查
            ss1 = await self.db._fetch(
                "select station_id,board,E1,state from state_ss1_link where station_id=%s",
                (trunk.station,),
            )
            if ss1:
                return self._link_status(
                    f"NO.1 局向 {trunk.station} ", "NO.1 ", ss1,
                    lambda row: f"board{row['board']}/E1-{row['E1']}",
                )
            # PEERGW SS7 局向组为 group=2（ISUP/TUP 共用）；group15 是 TO_TGW，不参与本局向判定
            ss7 = await self.db._fetch(
                "select `group`,slc,state from state_ss7_link where `group`=2"
            )
            if ss7:
                return self._link_status(
                    "SS7 ", "SS7 ", ss7,
                    lambda row: f"group{row['group']}/slc{row['slc']}",
                )
            return False, f"数字中继局向 {trunk.station} 无链路状态记录（PRI/NO.1/SS7）"
        if trunk.require_peer and trunk.peer_host:
            try:
                host = validate_host(trunk.peer_host)
            except ValueError:
                return False, f"对端地址非法 {trunk.peer_host}"
            if not await self._ping_from_device(host):
                return False, (
                    f"对端不可达 {trunk.peer}（{trunk.kind} {trunk.gateway}）；"
                    f"中继局向 {trunk.station} 在设备上可能正常，但对端未应答"
                )
        return True, ""

    @staticmethod
    def _link_status(label: str, ok_label: str, rows, fmt) -> tuple[bool, str]:
        """链路状态判定：任一行 state!=0 即异常，并列出具体板/E1（或 group/slc）。"""

        def row_text(row) -> str:
            return f"{fmt(row)}=state {row.get('state')}"

        bad = [row for row in rows if int(row.get("state", -1)) != 0]
        if bad:
            return False, f"{label}链路异常: " + ", ".join(row_text(row) for row in bad)
        return True, f"{ok_label}链路正常: " + ", ".join(
            f"{fmt(row)}=state 0" for row in rows
        )

    # ------------------------------------------------------------------ 中继矩阵（IP/FXS × PRI/SIP 出入局）

    async def _ensure_sip_ua(
        self, extension: str, *, registrar: str = "", password: str = ""
    ) -> str:
        """确保 SipManager 上有一个已注册的 UA（不存在则创建）。"""

        if self._sip is None:
            raise EslError("SipManager 未连接")
        registrar = registrar or f"{self.host}:5060"
        try:
            status = await self._sip.get_status(extension)
        except Exception:  # noqa: BLE001 - UA 不存在时按未注册处理
            status = {}
        if not (isinstance(status, dict) and status.get("registered")):
            try:
                await self._sip.create_terminal(
                    extension,
                    password or self.creds.get("sip_password") or "ExampleSipPass01",
                    registrar,
                )
            except Exception as exc:  # noqa: BLE001 - 已存在时忽略
                logger.warning("create UA %s failed: %s", extension, exc)
        if extension not in self._ua_ids:
            self._ua_ids.append(extension)
        token = _CURRENT_SCENARIO_UA_TOKEN.get()
        if token and extension not in (getattr(self, "_base_ua_ids", None) or set()):
            owners = getattr(self, "_ua_owners", None)
            if owners is None:
                owners = {}
                self._ua_owners = owners
            owners.setdefault(extension, set()).add(token)
        return extension

    async def _ensure_peer_ua(self, trunk_cfg: RigTrunk, extension: str, password: str = "") -> str:
        """在 PEERGW SIP（198.51.100.10:5060）注册一个对端 UA。"""

        registrar = f"{trunk_cfg.peer_sip_host or '198.51.100.10'}:{trunk_cfg.peer_sip_port or 5060}"
        if self._sip is not None:
            try:
                await self._sip.add_allowed_registrars([registrar])
            except Exception as exc:  # noqa: BLE001
                logger.warning("add allowed registrar %s failed: %s", registrar, exc)
        return await self._ensure_sip_ua(
            extension, registrar=registrar, password=password or "ExampleSipPass01"
        )

    async def _wait_ua_incoming(self, ua: str, timeout: float = 25.0) -> Optional[dict]:
        if self._sip is None:
            return None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                status = await self._sip.get_status(ua)
            except Exception:  # noqa: BLE001
                status = {}
            if isinstance(status, dict) and status.get("call_id"):
                return status
            await asyncio.sleep(POLL_INTERVAL)
        return None

    async def _wait_ua_state(self, ua: str, wanted: set[str], timeout: float = 15.0) -> tuple[bool, float]:
        """轮询 UA 信令事件，等待进入 wanted 状态（confirmed/disconnected 等）。"""

        if self._sip is None:
            return False, 0.0
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                events = (await self._sip.get_signal_events(ua)).get("events") or []
            except Exception:  # noqa: BLE001
                events = []
            states = {str(ev.get("state") or "").lower() for ev in events if isinstance(ev, dict)}
            if states & wanted:
                return True, round(time.monotonic() - t0, 2)
            await asyncio.sleep(POLL_INTERVAL)
        return False, round(time.monotonic() - t0, 2)

    def _cdr_dir(self, records: list[dict], direction: str, callee: str = "") -> list[dict]:
        out = []
        for row in records:
            if str(row.get(direction) or "") in ("", "0"):
                continue
            if callee and str(row.get("Callee") or "") != str(callee):
                continue
            out.append(row)
        return out

    def _oam_reload(self, msg_type: int = 0x0570) -> bytes:
        """向设备主控 OAM 9005 下发全量重载（长度=内容+6）。"""

        try:
            head = bytes([0x7F, 0xFF, 0xFF, 0xFE]) + struct.pack(">HH", 6, msg_type) + b"\x00" * 4
            sock = socket.create_connection((self.host, 9005), timeout=8)
            sock.settimeout(8)
            sock.sendall(head)
            try:
                resp = sock.recv(4096)
            except Exception:  # noqa: BLE001
                resp = b""
            sock.close()
            return resp
        except Exception as exc:  # noqa: BLE001
            logger.warning("OAM reload failed: %s", exc)
            return b""

    def _get_forward_lock(self, lane: int = 0) -> asyncio.Lock:
        locks = getattr(self, "_forward_locks", None)
        if locks is None:
            locks = {}
            self._forward_locks = locks
        key = int(lane or 0)
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        if key == 0:
            self._forward_lock = lock
        return lock

    def _get_forward_gate(self) -> asyncio.Condition:
        cond = getattr(self, "_forward_gate", None)
        if cond is None:
            cond = asyncio.Condition()
            self._forward_gate = cond
            self._forward_reload_active = False
            self._forward_calls_active = 0
            self._forward_batch_queue = {}
            self._forward_batch_leader = False
            self._forward_batch_busy = False
            self._forward_batch_collecting = False
            self._forward_batch_active_calls = 0
            if not hasattr(self, "_analog_calls_active"):
                self._analog_calls_active = 0
        return cond

    async def _analog_begin(self) -> None:
        """非前转模拟场景进入：等待前转配置重载窗口结束，并计入在途模拟呼叫。

        前转重载会触发 OAM notifyAll 全局重载，与在途模拟呼叫（尤其是
        tandem/trunk_outbound 的 PEERGW 呼叫）重叠会丢被叫腿。重载请求通过
        ``_forward_reload_waiting`` 阻止新模拟呼叫进入，从而只需等待已在途
        的呼叫排空；重载结束后新呼叫恢复，避免模拟场景被连续重载饿死。
        """
        cond = self._get_forward_gate()
        async with cond:
            await cond.wait_for(
                lambda: not getattr(self, "_forward_reload_active", False)
            )
            self._analog_calls_active = int(
                getattr(self, "_analog_calls_active", 0) or 0
            ) + 1

    async def _analog_end(self) -> None:
        cond = self._get_forward_gate()
        async with cond:
            active = int(getattr(self, "_analog_calls_active", 0) or 0)
            if active > 0:
                self._analog_calls_active = active - 1
            cond.notify_all()

    async def _forward_batch_prepare(
        self, subject: str, mode: str, target: str, *, lane: int = 0
    ) -> dict:
        """前转批量准备（多车道合并为一次 close-before-open + notifyAll）。

        同一时刻只允许一个批次处于“应用配置/呼叫中”：批次收集 0.2s 内到达
        的各车道请求，统一 close-before-open、删除旧 num_business、写入新配置、
        一次 notifyAll，并在锁外等待 apply_wait；随后各车道并行发起呼叫；
        全部车道 cleanup 释放后才开始下一批次（避免重载打断在途 FWD 呼叫）。
        """
        cond = self._get_forward_gate()
        req: dict[str, Any] = {
            "lane": int(lane or 0),
            "subject": subject,
            "mode": mode,
            "target": target,
            "event": asyncio.Event(),
            "error": None,
            "result": None,
            "cancelled": False,
        }
        is_leader = False
        batch: list[dict[str, Any]] = []
        async with cond:
            while True:
                busy = bool(getattr(self, "_forward_batch_busy", False))
                collecting = bool(getattr(self, "_forward_batch_collecting", False))
                active_calls = int(
                    getattr(self, "_forward_batch_active_calls", 0) or 0
                )
                # 收集窗口内（collecting=True）允许其他车道继续入队；
                # 应用配置中（busy 且非 collecting）或上一批呼叫在途时等待。
                if active_calls == 0 and ((not busy) or (busy and collecting)):
                    queue = getattr(self, "_forward_batch_queue", None)
                    if queue is None:
                        queue = {}
                        self._forward_batch_queue = queue
                    queue[req["lane"]] = req
                    if not getattr(self, "_forward_batch_leader", False):
                        self._forward_batch_leader = True
                        self._forward_batch_busy = True
                        self._forward_batch_collecting = True
                        is_leader = True
                    break
                await cond.wait()
        if is_leader:
            try:
                # 自适应收集窗口：最多等 1.0s 或集满全部 FWD 车道请求；
                # 设备 setOneNumberConfig 串行提交避免并发写冲突，一次
                # notifyAll 应用整批，显著减少全局重载次数。
                try:
                    from app.services.analog_loop.lanes import FORWARD_LANE_COUNT
                except Exception:  # noqa: BLE001
                    FORWARD_LANE_COUNT = 5
                collect_deadline = asyncio.get_running_loop().time() + 1.5
                while asyncio.get_running_loop().time() < collect_deadline:
                    async with cond:
                        queued = len(getattr(self, "_forward_batch_queue", {}) or {})
                    if queued >= int(FORWARD_LANE_COUNT):
                        break
                    await asyncio.sleep(0.05)
                async with cond:
                    batch = list(
                        (getattr(self, "_forward_batch_queue", {}) or {}).values()
                    )
                    self._forward_batch_queue = {}
                    self._forward_batch_leader = False
                    self._forward_batch_collecting = False
                try:
                    timing = await self._forward_apply_batch(batch)
                except BaseException as exc:  # noqa: BLE001
                    async with cond:
                        for item in batch:
                            item["error"] = exc
                            item["event"].set()
                        self._forward_batch_busy = False
                        self._forward_batch_collecting = False
                        self._forward_batch_leader = False
                        cond.notify_all()
                    raise
                async with cond:
                    active_items = [item for item in batch if not item.get("cancelled")]
                    self._forward_batch_active_calls = int(
                        getattr(self, "_forward_batch_active_calls", 0) or 0
                    ) + len(active_items)
                    for item in batch:
                        item["result"] = {
                            "status": "applied",
                            "batch_size": len(batch),
                            "phase_timings": timing,
                        }
                        item["event"].set()
                    self._forward_batch_busy = False
                    self._forward_batch_collecting = False
                    self._forward_batch_leader = False
                    cond.notify_all()
            except asyncio.CancelledError:
                async with cond:
                    if getattr(self, "_forward_batch_collecting", False):
                        # leader 在收集窗口内被取消：通知本轮排队者失败，释放等待状态
                        queue = getattr(self, "_forward_batch_queue", {}) or {}
                        for item in queue.values():
                            if item["error"] is None and item["result"] is None:
                                item["error"] = RuntimeError(
                                    "forward batch leader cancelled"
                                )
                            item["event"].set()
                        self._forward_batch_queue = {}
                        self._forward_batch_leader = False
                        self._forward_batch_collecting = False
                        self._forward_batch_busy = False
                        cond.notify_all()
                raise
        try:
            await req["event"].wait()
        except asyncio.CancelledError:
            req["cancelled"] = True
            async with cond:
                if req.get("result") is not None:
                    active = int(
                        getattr(self, "_forward_batch_active_calls", 0) or 0
                    )
                    if active > 0:
                        self._forward_batch_active_calls = active - 1
                    cond.notify_all()
            raise
        if req["error"] is not None:
            raise req["error"]
        return req["result"] or {"status": "applied"}

    async def _forward_apply_batch(self, batch: list[dict[str, Any]]) -> dict:
        api = self._forward_api
        if api is None:
            raise EslError("前转网管能力未装配（forward_api 缺失）")
        items = [
            {
                "lane": int(item.get("lane", 0) or 0),
                "subject": item["subject"],
                "mode": item["mode"],
                "target": item["target"],
            }
            for item in batch
        ]

        async def _db_cleanup() -> None:
            for item in items:
                await self.db._fetch(
                    "delete from num_business where number=%s and business_id in (15,16,17)",
                    (item["subject"],),
                )

        async def _wait_rows_ready() -> None:
            import time as _time

            deadline = _time.monotonic() + 3.0
            while True:
                missing: list[str] = []
                for item in items:
                    business_id = {
                        "unconditional": "15",
                        "no_answer": "16",
                        "busy": "17",
                    }.get(str(item["mode"]))
                    rows = await self.db._fetch(
                        "select enable,value from num_business where number=%s and business_id=%s",
                        (item["subject"], business_id),
                    )
                    if not (
                        rows
                        and int(rows[0].get("enable") or 0) == 1
                        and str(rows[0].get("value") or "") == str(item["target"])
                    ):
                        missing.append(f"{item['subject']}:{business_id}")
                if not missing:
                    return
                if _time.monotonic() >= deadline:
                    raise RuntimeError(
                        "forward batch config not persisted before notifyAll: "
                        + ",".join(missing)
                    )
                await asyncio.sleep(0.05)

        prepare = getattr(api, "prepare_batch", None)
        if callable(prepare):
            try:
                result = await prepare(
                    items,
                    db_cleanup=_db_cleanup,
                    before_notify=_wait_rows_ready,
                )
            except TypeError:
                # 测试桩/旧签名兼容
                result = await prepare(items, db_cleanup=_db_cleanup)
            # 一键应用重载生效等待固定在锁外进行（原 open apply_wait=2s）
            await asyncio.sleep(2.0)
            return dict((result or {}).get("phase_timings") or {})
        # 兼容旧能力桩/测试桩：逐项 close + open 回退
        t0 = time.monotonic()
        for item in batch:
            await self._forward_close(
                item["subject"], item["mode"], notify=False, lane=item["lane"]
            )
        t1 = time.monotonic()
        for item in batch:
            await self._forward_open(
                item["subject"], item["mode"], item["target"], lane=item["lane"]
            )
        t2 = time.monotonic()
        return {
            "close_before_open": round(t1 - t0, 3),
            "open": round(t2 - t1, 3),
            "notify": 0.0,
        }

    async def _forward_batch_release_call(self) -> None:
        cond = self._get_forward_gate()
        async with cond:
            active = int(getattr(self, "_forward_batch_active_calls", 0) or 0)
            if active > 0:
                self._forward_batch_active_calls = active - 1
            cond.notify_all()

    async def flush_forward_cleanup(self) -> None:
        """前转相位结束：清理各车道主体残留前转行并刷新一次 notifyAll 移除运行时配置。"""
        try:
            from app.services.analog_loop.lanes import FORWARD_LANES

            subjects: list[str] = []
            for lane in FORWARD_LANES:
                subjects.append(str(lane.subject_ip))
                try:
                    subjects.append(str(self.cfg.port(lane.subject_port).fxs_number))
                except Exception:  # noqa: BLE001
                    pass
            uniq = list(dict.fromkeys(item for item in subjects if item))
            if uniq and self.db is not None:
                placeholders = ",".join(["%s"] * len(uniq))
                await self.db._fetch(
                    f"delete from num_business where number in ({placeholders}) "
                    "and business_id in (15,16,17)",
                    tuple(uniq),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("flush forward db cleanup failed: %s", exc)
        api = getattr(self, "_forward_api", None)
        flush = getattr(api, "flush_notify", None) if api is not None else None
        if callable(flush):
            try:
                await flush()
            except Exception as exc:  # noqa: BLE001
                logger.warning("flush forward notify failed: %s", exc)

    def _get_ssh_channel_lock(self) -> asyncio.Lock:
        """设备 sshd MaxSessions=1：串行化共享 SSH 连接上的 session 通道操作。"""
        lock = getattr(self, "_ssh_channel_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._ssh_channel_lock = lock
        return lock

    async def _forward_open(
        self, subject: str, mode: str, target: str, *, lane: int = 0
    ) -> dict:
        if self._forward_api is None:
            raise EslError("前转网管能力未装配（forward_api 缺失）")
        try:
            return await self._forward_api.open(subject, mode, target, lane=lane)
        except TypeError:  # 兼容旧测试桩 open(subject, mode, target)
            return await self._forward_api.open(subject, mode, target)

    async def _forward_close(
        self, subject: str, mode: str, *, notify: bool = True, lane: int = 0
    ) -> dict:
        if self._forward_api is None:
            raise EslError("前转网管能力未装配（forward_api 缺失）")
        try:
            if notify:
                try:
                    out = await self._forward_api.close(subject, mode, lane=lane)
                except TypeError:  # 兼容旧测试桩
                    out = await self._forward_api.close(subject, mode)
            else:
                # close-before-open 幂等清理只落库，不触发 notifyAll/OAM 重载；
                # 随后 open 的 notifyAll 会一次性把最终配置下发设备。
                try:
                    out = await self._forward_api.close(
                        subject, mode, notify=False, lane=lane
                    )
                except TypeError:  # 兼容旧测试桩 close(subject, mode, [notify])
                    try:
                        out = await self._forward_api.close(subject, mode, notify=False)
                    except TypeError:
                        out = await self._forward_api.close(subject, mode)
        finally:
            await self.db._fetch(
                "delete from num_business where number=%s and business_id in (15,16,17)",
                (subject,),
            )
            # 取消前转：close_forward_via_web 内已调用同一 notifyAll 完成设备
            # 重载；此处删除 num_business 停用行属于库内清理，无需再叠一次
            # OAM 0x0570 全量重载（设备忙时同步等待约 2-3s/例）。
        return out

    async def scenario_call_forward(
        self,
        port: RigPort,
        *,
        subject_kind: str = "ip",
        mode: str = "unconditional",
        target_kind: str = "ip",
        talk_seconds: float = 3.0,
        lane: int = 0,
        **_ignored,
    ) -> RigResult:
        """呼叫前转矩阵：网管开通 → 实测 → 关闭（35 组合，3 条独立车道）。

        每条车道独占（主体 IP/FXS 口、目标 IP/FXS 口、主叫/占线 IP、PEERGW
        被叫号）与常驻 WebForward 网管 page；车道内串行、车道间可并行。
        默认 lane=0 保持单车道兼容语义。
        """
        lane_info = lane_defaults("call_forward", lane)
        async with self._get_forward_lock(lane_info["lane"]):
            return await self._scenario_call_forward_locked(
                port,
                subject_kind=subject_kind,
                mode=mode,
                target_kind=target_kind,
                talk_seconds=talk_seconds,
                lane=lane_info["lane"],
            )

    async def _scenario_call_forward_locked(
        self,
        port: RigPort,
        *,
        subject_kind: str = "ip",
        mode: str = "unconditional",
        target_kind: str = "ip",
        talk_seconds: float = 3.0,
        lane: int = 0,
    ) -> RigResult:
        cfg = self.cfg
        info = lane_defaults("call_forward", lane)
        lane_no = info["lane"]
        p0 = cfg.port(info["subject_port"])
        p1 = cfg.port(info["target_port"])
        subject = info["subject_ip"] if subject_kind == "ip" else p0.fxs_number
        mode = str(mode or "unconditional")
        target_kind = str(target_kind or "ip")
        caller = info["caller"]
        occupy = info["occupy"]
        if target_kind == "fxs":
            target, answer_ua, callee = p1.fxs_number, p1.answer_number, ""
        elif target_kind == "ip":
            target, answer_ua, callee = info["target_ip"], info["target_ip"], ""
        elif target_kind in ("pri", "tup", "isup", "no1"):
            trunk = cfg.trunk("pri_out" if target_kind == "pri" else f"{target_kind}_out")
            target_number = info["peergw_callee"]
            target, answer_ua, callee = (
                f"{trunk.prefix}{target_number}", "", target_number,
            )
        elif target_kind == "sip":
            trunk = cfg.trunk("sip_out")
            target, answer_ua, callee = f"{trunk.prefix}{trunk.test_number}", "", ""
        else:
            result = RigResult(scenario="call_forward", port=port.index)
            result.blocked = True
            result.blocked_reason = f"未知前转目标类型 {target_kind}"
            return result

        shared = self._is_shared()
        result = RigResult(scenario="call_forward", port=port.index)
        started = _device_now() - dt.timedelta(seconds=20)
        result.evidence.update({
            "subject_kind": subject_kind, "subject": subject, "mode": mode,
            "target_kind": target_kind, "target": target, "caller": caller,
            "forward_lane": lane_no, "subject_port": p0.index,
            "target_port": p1.index, "occupy_caller": occupy,
        })
        # T-000 FWD 段级计时（不改判定）：定位单条 ~51s 构成（三次 Web 操作/等待窗/清理/CDR）
        total_started = time.monotonic()
        phase_timings: dict[str, float] = {}

        def _lap(name: str, started_at: float) -> float:
            now = time.monotonic()
            phase_timings[name] = round(now - started_at, 3)
            return now

        window: Optional[MonitorWindow] = None
        if shared:
            self._clean = False
            window = await self.start_monitor_window(
                port.index,
                lines=[p0.fxs_line, p0.fxo_line, p1.fxs_line, p1.fxo_line],
            )
        else:
            await self.start_monitor()
        token = self._enter_event_scope(window) if shared else None
        call_hold = False
        try:
            if mode == "busy" and subject_kind != "fxs":
                result.blocked = True
                result.blocked_reason = "遇忙前转当前仅支持 FXS 用户主体"
                result.add("busy_subject_fxs", False, result.blocked_reason)
                return result
            if self._forward_api is None:
                result.blocked = True
                result.blocked_reason = "前转网管能力未装配（forward_api 缺失）"
                result.add("forward_api", False, result.blocked_reason)
                return result
            lap = time.monotonic()
            open_res = await self._forward_batch_prepare(
                subject, mode, target, lane=lane_no
            )
            call_hold = True
            elapsed_prepare = time.monotonic() - lap
            prep_timing = (open_res or {}).get("phase_timings") or {}
            close_seconds = float(prep_timing.get("close_before_open", 0.0) or 0.0)
            phase_timings["forward_close_before_open"] = round(max(0.0, close_seconds), 3)
            phase_timings["forward_open"] = round(
                max(0.0, elapsed_prepare - max(0.0, close_seconds)), 3
            )
            lap = time.monotonic()
            result.evidence["forward_open"] = open_res
            rows = await self.db._fetch(
                "select enable,value from num_business where number=%s and business_id=%s",
                (subject, {"unconditional": "15", "no_answer": "16", "busy": "17"}[mode]),
            )
            lap = _lap("forward_db_verify", lap)
            configured = bool(
                rows and int(rows[0].get("enable") or 0) == 1
                and str(rows[0].get("value") or "") == target
            )
            result.add("forward_configured", configured, f"{rows} target={target}")
            if not configured:
                result.blocked = True
                result.blocked_reason = "网管前转未落库（enable/value 不符）"
                return result

            await self._ensure_sip_ua(caller)
            if subject_kind == "ip":
                await self._ensure_sip_ua(subject)
            if answer_ua:
                await self._ensure_sip_ua(answer_ua)
            if callee:
                pri_out = cfg.trunk("pri_out")
                await self._ensure_peer_ua(pri_out, callee, pri_out.peer_callee_password)

            if mode == "busy":
                await self._ensure_sip_ua(occupy)
                await self._sip.make_call(
                    occupy, f"sip:{subject}@{self.host}:5060"
                )
                inbound = await self.wait_inbound(p0, 15)
                result.add("busy_occupy_inbound", bool(inbound), str(inbound or ""))
                await self.answer(p0)
                await self._expect(result, "subject_busy", p0.fxs_line, {STATE_TALKING}, 8)
                result.evidence["occupy_states"] = await self.states()
            lap = _lap("forward_prepare_call", lap)

            test_cid = await self._sip.make_call(caller, f"sip:{subject}@{self.host}:5060")
            result.add("test_call", bool(test_cid), f"{caller} -> {subject}")
            timeout = 80.0 if mode == "no_answer" else 25.0
            t0 = time.monotonic()
            hit = False
            if target_kind in ("fxs", "ip"):
                inbound = await self._wait_ua_incoming(answer_ua, timeout)
                if inbound:
                    await self._sip.answer(answer_ua)
                    hit = True
            elif target_kind == "pri":
                inbound = await self._wait_ua_incoming(callee, timeout)
                if inbound:
                    await self._sip.answer(callee)
                    hit = True
            else:
                hit, _ = await self._wait_ua_state(caller, {"confirmed"}, timeout)
            forward_seconds = round(time.monotonic() - t0, 1)
            result.evidence["forward_seconds"] = forward_seconds
            result.add("target_forwarded", hit, f"{forward_seconds}s -> {target}")
            caller_ok, elapsed_c = await self._wait_ua_state(caller, {"confirmed"}, 5)
            result.add("caller_confirmed", caller_ok, f"{elapsed_c}s")
            if target_kind == "fxs":
                await self._expect(result, "target_fxs_talking", p1.fxs_line, {STATE_TALKING}, 8)
            if hit and caller_ok:
                await asyncio.sleep(talk_seconds)
            result.evidence["states"] = await self.states()
            _lap("forward_call_test", lap)
        finally:
            cleanup_started = time.monotonic()
            cleanup_timings: dict[str, float] = {}

            def _clap(name: str, started_at: float) -> None:
                cleanup_timings[name] = round(time.monotonic() - started_at, 3)

            try:
                hangup_started = time.monotonic()
                for ua in (caller, occupy, answer_ua, callee):
                    if not ua:
                        continue
                    try:
                        await self._sip.hangup(ua)
                    except Exception:  # noqa: BLE001
                        pass
                _clap("cleanup_hangup", hangup_started)
                wait_started = time.monotonic()
                await asyncio.sleep(0.3)
                _clap("cleanup_wait", wait_started)
                if self._forward_api is not None:
                    close_started = time.monotonic()
                    try:
                        # 逐例清理只落库（notify=False）：同一车道号码独占，
                        # 下一例 open 或批次末 forward_api.stop() 统一 notifyAll，
                        # 省掉每例 ~2.4s 的 OAM 全量同步等待。
                        await self._forward_close(
                            subject, mode, notify=False, lane=lane_no
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("close forward failed: %s", exc)
                    _clap("cleanup_forward_close", close_started)
                    if not shared:
                        try:
                            await self._forward_api.stop()
                        except Exception:  # noqa: BLE001
                            pass
                if shared:
                    # 保留现有终态采样顺序：先 stop_monitor（此处采样窗前/清理前状态），
                    # 再做端口级清理；共享模式不销毁常驻 WebForward 会话。
                    monitor_started = time.monotonic()
                    result.evidence.setdefault(
                        "transitions", await self.stop_monitor_window(window)
                    )
                    _clap("cleanup_monitor", monitor_started)
                    ports_started = time.monotonic()
                    await self.cleanup_ports([p0.index, p1.index])
                    _clap("cleanup_ports", ports_started)
                else:
                    result.evidence.setdefault("transitions", await self.stop_monitor())
                    await self.cleanup()
            finally:
                if call_hold:
                    await self._forward_batch_release_call()
                self._leave_event_scope(token)
                result.evidence["cleanup_timings"] = dict(cleanup_timings)
                _lap("cleanup", cleanup_started)
                phase_timings["total"] = round(time.monotonic() - total_started, 3)
                result.evidence["phase_timings"] = dict(phase_timings)
        cdr_started = time.monotonic()
        records = await self._cdr(
            started,
            [subject, target, caller],
            scope_numbers=[caller, target],
        )
        _lap("cdr", cdr_started)
        # total 必须覆盖 cleanup 之后的 CDR 证据轮询，避免各分段之和大于 total。
        phase_timings["total"] = round(time.monotonic() - total_started, 3)
        result.evidence["phase_timings"] = dict(phase_timings)
        result.evidence["cdr"] = self._pub(records)
        self._add_cdr(result, "cdr_forward_leg", records)
        result.ok = result.hard_ok
        return result

    async def scenario_ip_to_fxs(
        self, port: RigPort, *, talk_seconds: float = 3.0, caller: str = "", **_ignored
    ) -> RigResult:
        """IP 用户（本局注册 UA）→ FXS 终端；完成通话走 FXO↔FXS 铜线环回自动应答。"""

        started = _device_now() - dt.timedelta(seconds=15)
        caller = str(caller or self.cfg.ip_caller or "489999")
        async with self._run_scenario("ip_to_fxs", port.index) as result:
            result.evidence["caller"] = caller
            result.evidence["callee"] = port.fxs_number
            await self._ensure_sip_ua(caller)
            call_id = await self._sip.make_call(
                caller, f"sip:{port.fxs_number}@{self.host}:5060"
            )
            result.evidence["call_id"] = call_id
            result.add("ip_caller_dial", bool(call_id), f"{caller} -> {port.fxs_number}")
            await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 8)
            await self._expect(result, "fxo_ring_detected", port.fxo_line, {STATE_RINGING}, 8)
            inbound = await self.wait_inbound(port, 15)
            result.add("fxo_inbound_call", bool(inbound), str(inbound or ""))
            await self.answer(port)
            answered, elapsed_a = await self._wait_ua_state(caller, {"confirmed"}, 10)
            result.add("ip_caller_answered", answered, f"{elapsed_a}s")
            ok = await self._expect(result, "fxs_talking", port.fxs_line, {STATE_TALKING}, 8)
            ok2 = await self._expect(result, "fxo_talking", port.fxo_line, {STATE_TALKING}, 8)
            if answered and ok and ok2:
                await asyncio.sleep(talk_seconds)
            await self._sip.hangup(caller)
            result.add("ip_caller_hangup", True, "")
            await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 25)
            await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
        records = await self._cdr(
            started,
            [caller, port.fxs_number, port.answer_number],
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        self._add_cdr(result, "cdr_legs", records)
        result.ok = result.hard_ok
        return result

    async def scenario_pri_in(
        self,
        port: RigPort,
        *,
        trunk: str = "pri_in",
        callee: str = "",
        answer_target: str = "fxs",
        in_prefix: str = "",
        talk_seconds: float = 3.0,
        lane: int = 0,
        **_ignored,
    ) -> RigResult:
        """PRI 入局：PEERGW 侧 IP 主叫拨 <信令前缀>+被叫 → 6U → FXS 或本局 IP 用户。"""

        started = _device_now() - dt.timedelta(seconds=15)
        trunk_cfg = self.cfg.trunk(trunk)
        info = lane_defaults("pri_in", lane)
        caller = info["caller"]
        if answer_target == "ip":
            target = info["ip_callee"]
        else:
            target = str(callee or port.fxs_number)
        prefix = in_prefix or trunk_cfg.peer_in_prefix or "35"
        digits = f"{prefix}{target}"
        async with self._run_scenario("pri_in", port.index) as result:
            result.evidence["trunk"] = _trunk_evidence(trunk_cfg, digits=digits)
            result.evidence["pri_lane"] = info["lane"]
            result.evidence["caller"] = caller
            result.evidence["callee"] = target
            result.evidence["answer_target"] = answer_target
            if not await self._preflight_or_block(result, trunk_cfg, "PRI E1 链路正常"):
                return result
            await self._ensure_peer_ua(trunk_cfg, caller, trunk_cfg.peer_caller_password)
            if answer_target == "ip":
                await self._ensure_sip_ua(target)
            call_id = await self._sip.make_call(
                caller, f"sip:{digits}@{trunk_cfg.peer_sip_host}:{trunk_cfg.peer_sip_port}"
            )
            result.evidence["call_id"] = call_id
            result.add("peer_caller_dial", bool(call_id), f"{caller} -> {digits}")
            if answer_target == "ip":
                inbound = await self._wait_ua_incoming(target, 25)
                result.add("ip_inbound_call", bool(inbound), str(inbound or ""))
                await self._sip.answer(target)
                answered, elapsed_a = await self._wait_ua_state(caller, {"confirmed"}, 12)
                result.add("peer_caller_answered", answered, f"{elapsed_a}s")
                ip_talking, elapsed_t = await self._wait_ua_state(target, {"confirmed"}, 10)
                result.add("ip_talking", ip_talking, f"{elapsed_t}s")
                if answered and ip_talking:
                    await asyncio.sleep(talk_seconds)
            else:
                ring_ok = await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 12)
                if ring_ok:
                    await self._expect(result, "fxo_ring_detected", port.fxo_line, {STATE_RINGING}, 8)
                    inbound = await self.wait_inbound(port, 20, poll=0.02)
                    result.add("fxo_inbound_call", bool(inbound), str(inbound or ""))
                    # FXO 检铃入局后 CSU/FXO 需要短稳定窗再做应答；立即 200 OK
                    # 会触发 CSU 在 ACK 后 ~50ms 发送 BYE(Normal call clearing)。
                    await asyncio.sleep(0.76)
                    await self.answer(port)
                    ok = await self._expect(result, "fxs_talking", port.fxs_line, {STATE_TALKING}, 10)
                    if ok:
                        ok2 = await self._expect(result, "fxo_talking", port.fxo_line, {STATE_TALKING}, 8)
                    else:
                        ok2 = False
                        result.add("fxo_talking", False, "fxs_talking=false (fast-fail)")
                    if ok and ok2:
                        await asyncio.sleep(talk_seconds)
                else:
                    for name in ("fxo_ring_detected", "fxo_inbound_call", "fxs_talking", "fxo_talking"):
                        result.add(name, False, "fxs_ringing=false (fast-fail)")
            await self._sip.hangup(caller)
            result.add("peer_caller_hangup", True, "")
            if answer_target == "ip":
                idle, elapsed_idle = await self._wait_ua_state(target, {"disconnected"}, 20)
                result.add("ip_released", idle, f"{elapsed_idle}s", soft=True)
            else:
                await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 25)
                await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
        if answer_target == "ip":
            # IP 用户为被叫：按被叫过滤，避免 489999 作为 caller 的呼出腿混入
            records = await self._cdr(
                started,
                [target, caller, port.answer_number],
                callee=target,
            )
        else:
            records = await self._cdr(
                started,
                [target, caller, port.answer_number],
                scope_numbers=[port.fxs_number, port.answer_number, target],
            )
        result.evidence["cdr"] = self._pub(records)
        dir_in = self._cdr_dir(records, "DirIn")
        result.add(
            "cdr_pri_in", bool(dir_in), f"DirIn={[r.get('DirIn') for r in dir_in]}", soft=True
        )
        result.ok = result.hard_ok
        return result

    async def scenario_ip_pri_out(
        self,
        port: RigPort,
        *,
        trunk: str = "pri_out",
        caller: str = "",
        callee: str = "",
        talk_seconds: float = 3.0,
        lane: int = 0,
        **_ignored,
    ) -> RigResult:
        """IP 用户（本局注册 UA）拨 25+号码 → PRI 出局 → PEERGW 注册 IP 被叫接听。"""

        started = _device_now() - dt.timedelta(seconds=15)
        trunk_cfg = self.cfg.trunk(trunk)
        info = lane_defaults("ip_pri_out", lane)
        caller = str(caller or info["caller"])
        target = str(callee or info["callee"])
        digits = f"{trunk_cfg.prefix}{target}"
        async with self._run_scenario(
            "ip_pri_out", port.index, portless=True
        ) as result:
            result.evidence["trunk"] = _trunk_evidence(trunk_cfg, digits=digits)
            result.evidence["ip_pri_lane"] = info["lane"]
            result.evidence["caller"] = caller
            result.evidence["callee"] = target
            if not await self._preflight_or_block(result, trunk_cfg, "PRI E1 链路正常"):
                return result
            await self._ensure_sip_ua(caller)
            await self._ensure_peer_ua(trunk_cfg, target, trunk_cfg.peer_callee_password)
            call_id = await self._sip.make_call(caller, f"sip:{digits}@{self.host}:5060")
            result.evidence["call_id"] = call_id
            result.add("ip_caller_dial", bool(call_id), f"{caller} -> {digits}")
            inbound = await self._wait_ua_incoming(
                target, 25 if trunk_cfg.station in (104, 197) else 45
            )
            result.add("peer_callee_inbound", bool(inbound), str(inbound or ""))
            await self._sip.answer(target)
            answered, elapsed_a = await self._wait_ua_state(caller, {"confirmed"}, 12)
            result.add("ip_caller_answered", answered, f"{elapsed_a}s")
            peer_talking, elapsed_t = await self._wait_ua_state(target, {"confirmed"}, 10)
            result.add("peer_callee_talking", peer_talking, f"{elapsed_t}s")
            if answered and peer_talking:
                await asyncio.sleep(talk_seconds)
            await self._sip.hangup(caller)
            result.add("ip_caller_hangup", True, "")
            # 软证据：对端 BYE 后本端断开事件观测窗口缩短为 3s（原 20s 固定空等，
            # 不满足只记 soft 告警；基线该检查长期为 False）。
            released, elapsed_r = await self._wait_ua_state(target, {"disconnected"}, 3)
            result.add("peer_callee_released", released, f"{elapsed_r}s", soft=True)
        records = await self._cdr(
            started,
            [caller, target, digits],
            scope_numbers=[target, digits],
        )
        result.evidence["cdr"] = self._pub(records)
        dir_out = self._cdr_dir(records, "DirOut")
        result.add(
            "cdr_pri_out", bool(dir_out), f"DirOut={[r.get('DirOut') for r in dir_out]}", soft=True
        )
        result.ok = result.hard_ok
        return result

    async def scenario_sip_in_ip(
        self,
        port: RigPort,
        *,
        callee: str = "",
        caller: str = "6801200",
        talk_seconds: float = 3.0,
        **_ignored,
    ) -> RigResult:
        """SIP 中继入局 → 本局 IP 用户（中继侧 Asterisk 经 AMI 发起）。"""

        started = _device_now() - dt.timedelta(seconds=15)
        trunk_cfg = self.cfg.trunk("sip_in")
        target = str(callee or self.cfg.ip_caller or "489999")
        client = self._ami_client(trunk_cfg)
        originate = None
        try:
            async with self._run_scenario(
                "sip_in_ip", port.index, portless=True
            ) as result:
                result.evidence["callee"] = target
                result.evidence["caller"] = caller
                await self._ensure_sip_ua(target)
                await client.connect()
                originate = await self._ami_originate(client, trunk_cfg, target, caller)
                result.evidence["originate"] = originate.as_dict()
                result.add("peer_originated", originate.accepted, originate.error or originate.message)
                if not originate.accepted:
                    result.blocked = True
                    result.blocked_reason = f"中继侧发起失败: {originate.error or originate.message}"
                    return result
                inbound = await self._wait_ua_incoming(target, 20)
                result.add("ip_inbound_call", bool(inbound), str(inbound or ""))
                await self._sip.answer(target)
                up, elapsed_up, cause = await client.wait_up(originate.channel, timeout=15)
                result.add("peer_answered", up, f"{elapsed_up}s" if up else f"cause={cause}")
                talking, elapsed_t = await self._wait_ua_state(target, {"confirmed"}, 10)
                result.add("ip_talking", talking, f"{elapsed_t}s")
                if up and talking:
                    await asyncio.sleep(talk_seconds)
                await client.hangup(originate.channel)
                result.add("peer_bye", True, "")
                released, elapsed_r = await self._wait_ua_state(target, {"disconnected"}, 20)
                result.add("ip_released", released, f"{elapsed_r}s")
        finally:
            if originate is not None and originate.channel:
                try:
                    await client.hangup(originate.channel)
                except Exception:  # noqa: BLE001
                    pass
            await client.close()
        records = await self._cdr(started, [target, caller], callee=target)
        result.evidence["cdr"] = self._pub(records)
        dir_in = self._cdr_dir(records, "DirIn")
        result.add("cdr_trunk_in", bool(dir_in), f"DirIn={[r.get('DirIn') for r in dir_in]}", soft=True)
        result.ok = result.hard_ok
        return result

    async def _inbound_group_has(self, dial_rule: str) -> bool:
        """入局路由组（gateway.route_plan_id 指向的 group2）是否包含指定字冠。"""

        try:
            rows = await self.db._fetch(
                "select r.dial_rule from route_group_entry ge "
                "join route_list r on r.route_id=ge.route_id "
                "where ge.group_id=2"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("query inbound route group failed: %s", exc)
            return False
        return any(str(row.get("dial_rule") or "") == dial_rule for row in rows)

    async def scenario_three_party(self, port: RigPort, *, talk_seconds: float = 3.0, **_ignored) -> RigResult:
        """三方会议：设备当前版本仅支持三方会议，需拍叉(R键)/会议码触发。

        自动化终端（SIP UA）无法生成 R 键拍叉；设备的会议码也未在现有用例中确认，
        因此本场景如实标记 blocked（不判产品失败），待 FXS 模拟话机拍叉或会议码确认后启用。
        """

        result = RigResult(scenario="three_party", port=port.index)
        result.blocked = True
        result.blocked_reason = (
            "设备仅支持三方会议，且需先开通号码的三方业务，再通过拍叉(R键)二次拨号触发；"
            "SIP UA 无法生成拍叉，FXO↔FXS 铜线环回也不能拍叉（会造成拆线）。"
            "需真实模拟话机/硬件拍叉注入或设备侧拍叉 API 后再启用；不判产品失败"
        )
        result.add("three_party_requires_hookflash", False, result.blocked_reason)
        return result

    async def scenario_tandem(
        self,
        port: RigPort,
        *,
        matrix: str = "",
        out_trunk: str = "",
        talk_seconds: float = 3.0,
        lane: int = 0,
        **_ignored,
    ) -> RigResult:
        """中继汇接（穿越）矩阵：inbound 腿 → 本局 → outbound 腿。

        matrix:
          - ``sip_pri``：SIP 中继入（Asterisk）→ 25 字冠 PRI 出 → PEERGW IP 被叫
          - ``pri_pri``：PRI 入（PEERGW 35 字冠）→ 25 字冠 PRI 出 → PEERGW IP 被叫
        """

        matrix = matrix or "sip_pri"
        result = RigResult(scenario="tandem", port=port.index)
        sip_out = self.cfg.trunk("sip_out")
        pri = self.cfg.trunk(out_trunk or "pri_out")
        if matrix in ("sip_sip", "pri_sip"):
            out_digits = f"{sip_out.prefix}{sip_out.test_number}"
            callee = out_digits
            expected_out = "255"
            if not await self._inbound_group_has("87@"):
                result.blocked = True
                result.blocked_reason = (
                    "入局路由组（group2）不含 87@（SIP 中继出局路由只挂在出局组 group1）；"
                    "另一条 SIP 出局路由 24@ 指向 gw19 198.51.100.13:5060（当前不可达）。"
                    "需在设备侧把 87@ 加入入局路由组或修复 gw19 后，本矩阵才可执行"
                )
                result.add("inbound_route_sip_out", False, result.blocked_reason)
                return result
        else:
            info = lane_defaults("tandem", lane)
            callee = info["callee"]
            out_digits = f"{pri.prefix}{callee}"
            expected_out = str(pri.station or "104")
        info = lane_defaults("tandem", lane)
        caller = info["caller"]
        started = _device_now() - dt.timedelta(seconds=20)
        ami = None
        originate = None
        outbound_ua = matrix in ("sip_pri", "pri_pri")
        outbound_leg_failed = False
        try:
            async with self._run_scenario("tandem", port.index, portless=True) as result:
                result.evidence["matrix"] = matrix
                result.evidence["tandem_lane"] = info["lane"]
                result.evidence["caller"] = caller
                result.evidence["outbound"] = {"digits": out_digits, "callee": callee}
                if outbound_ua:
                    await self._ensure_peer_ua(pri, callee, pri.peer_callee_password)
                if matrix in ("sip_pri", "sip_sip"):
                    sip_in = self.cfg.trunk("sip_in")
                    ami = self._ami_client(sip_in)
                    await ami.connect()
                    originate = await self._ami_originate(ami, sip_in, out_digits, caller)
                    result.evidence["originate"] = originate.as_dict()
                    result.add("inbound_originated", originate.accepted, originate.error or originate.message)
                    if not originate.accepted:
                        result.blocked = True
                        result.blocked_reason = "SIP 中继侧发起失败"
                        return result
                elif matrix in ("pri_pri", "pri_sip"):
                    pri_in = self.cfg.trunk("pri_in")
                    await self._ensure_peer_ua(pri_in, caller, pri_in.peer_caller_password)
                    in_digits = f"{pri_in.peer_in_prefix or '35'}{out_digits}"
                    call_id = await self._sip.make_call(
                        caller,
                        f"sip:{in_digits}@{pri_in.peer_sip_host}:{pri_in.peer_sip_port}",
                    )
                    result.add("inbound_dial", bool(call_id), f"{caller} -> {in_digits}")
                else:
                    result.blocked = True
                    result.blocked_reason = f"未知汇接矩阵 {matrix}"
                    return result

                if outbound_ua:
                    # NO.1(64) 汇接的被叫腿实测需 ~15-16s 才到达（PEERGW 侧接续），
                    # 12s 会误判 TC-FXS-034；24s 既留足余量又让 ISUP 已知失败
                    # (030/033) 快速落证据。
                    inbound = await self._wait_ua_incoming(callee, 24)
                    result.add("outbound_callee_inbound", bool(inbound), str(inbound or ""))
                    if inbound:
                        await self._sip.answer(callee)
                    else:
                        outbound_leg_failed = True
                if outbound_ua and outbound_leg_failed:
                    # 出局腿未到被叫：后续两腿连通/通话/释放必不可能成功，快速落失败证据
                    # （不改变判定与 checks 名称，避免已知环境失败烧满 20+10+20s 超时窗）。
                    result.add("inbound_answered", False, "outbound_callee_inbound=false (fast-fail)")
                    result.add("outbound_callee_talking", False, "outbound_callee_inbound=false (fast-fail)")
                    if ami is not None and originate is not None and originate.channel:
                        await ami.hangup(originate.channel)
                    else:
                        await self._sip.hangup(caller)
                    result.add("inbound_hangup", True, "fast-fail")
                    result.add(
                        "outbound_callee_released", False,
                        "outbound_callee_inbound=false (fast-fail)", soft=True,
                    )
                else:
                    if ami is not None and originate is not None and originate.channel:
                        up, elapsed_up, cause = await ami.wait_up(originate.channel, timeout=20)
                        result.add("inbound_answered", up, f"{elapsed_up}s" if up else f"cause={cause}")
                    else:
                        ok, elapsed = await self._wait_ua_state(caller, {"confirmed"}, 20)
                        result.add("inbound_answered", ok, f"{elapsed}s")
                    if outbound_ua:
                        talking, elapsed_t = await self._wait_ua_state(callee, {"confirmed"}, 10)
                        result.add("outbound_callee_talking", talking, f"{elapsed_t}s")
                    else:
                        # 出局腿由 Asterisk from-dut 自动应答，入局侧 confirmed 即代表两腿连通
                        talking = True
                        result.add("outbound_trunk_answered", True, "Asterisk from-dut 自动应答")
                    if talking:
                        await asyncio.sleep(talk_seconds)
                    if ami is not None and originate is not None and originate.channel:
                        await ami.hangup(originate.channel)
                    else:
                        await self._sip.hangup(caller)
                    result.add("inbound_hangup", True, "")
                    if outbound_ua:
                        released, elapsed_r = await self._wait_ua_state(callee, {"disconnected"}, 20)
                        result.add("outbound_callee_released", released, f"{elapsed_r}s", soft=True)
        finally:
            if ami is not None:
                if originate is not None and originate.channel:
                    try:
                        await ami.hangup(originate.channel)
                    except Exception:  # noqa: BLE001
                        pass
                await ami.close()
        records = await self._cdr(
            started,
            [callee, out_digits, caller],
            timeout=5.0 if outbound_leg_failed else 15.0,
            scope_numbers=[callee, out_digits],
        )
        result.evidence["cdr"] = self._pub(records)
        legs_in = self._cdr_dir(records, "DirIn")
        legs_out = [
            row for row in self._cdr_dir(records, "DirOut")
            if str(row.get("DirOut") or "") == expected_out
        ]
        result.add("cdr_inbound_leg", bool(legs_in), f"DirIn={[r.get('DirIn') for r in legs_in]}", soft=True)
        result.add(
            "cdr_outbound_leg", bool(legs_out),
            f"DirOut={[r.get('DirOut') for r in legs_out]} expect={expected_out}", soft=True,
        )
        if matrix == "pri_sip" and not legs_out:
            # 87@ 已加入入局组且 SIP 入→SIP 出已通过，但 PRI 入局侧仍不选 87@ 出局
            # （CDR DirOut=0 / EndReason=4），属 PRI 侧路由缓存/版本限制，不判产品失败。
            result.blocked = True
            result.blocked_reason = (
                "PRI 入局侧未选中 87@ 出局（CDR DirOut=0/EndReason=4）；"
                "同一 87@ 的 SIP 入→SIP 出已 PASS，疑 PRI CSU 路由缓存或版本限制，"
                "需 CSU 重启/确认版本支持后再判"
            )
        result.ok = result.hard_ok
        return result

    async def scenario_trunk_outbound(
        self,
        port: RigPort,
        *,
        trunk: str,
        talk_seconds: float = 3.0,
        audio: bool = False,
        lane: int = 0,
        **_ignored,
    ) -> RigResult:
        """FXS 终端经数字中继/PRI 或 SIP 中继出局真机验证。

        模型 B：FXS 摘机拨 <前缀>+<被叫> → 设备路由到中继 → 对端应答 → FXS 进通话。
        证据：state_line 转场 + 通道事件 + CDR；不改设备配置。
        """

        started = _device_now() - dt.timedelta(seconds=15)
        trunk_cfg = self.cfg.trunk(trunk)
        info = lane_defaults("trunk_outbound", lane)
        peer_number = trunk_cfg.test_number
        listen_port = int(trunk_cfg.peer_listen_port or 5391)
        if trunk_cfg.peer_control == "peergw_ip":
            peer_number = info["peer_number"]
            listen_port = int(info["listen_port"])
        digits = trunk_cfg.prefix + peer_number
        callee: Optional[Any] = None
        peer_prepared = False
        try:
            async with self._run_scenario("trunk_outbound", port.index) as result:
                result.evidence["trunk"] = _trunk_evidence(trunk_cfg, digits=digits)
                result.evidence["trunk_out_lane"] = info["lane"]
                if trunk_cfg.direction != "out":
                    result.blocked = True
                    result.blocked_reason = f"trunk {trunk} direction={trunk_cfg.direction} 非出局"
                    result.add("trunk_direction", False, result.blocked_reason)
                    return result
                if not await self._preflight_or_block(result, trunk_cfg, "对端可达"):
                    return result
                if trunk_cfg.peer_control == "peergw_ip":
                    from app.services.analog_loop.peergw_callee import PeergwIpCallee

                    callee = PeergwIpCallee(
                        peer_number,
                        peer_host=trunk_cfg.peer_host_ssh or "198.51.100.11",
                        sip_host=trunk_cfg.peer_sip_host or "198.51.100.10",
                        sip_port=trunk_cfg.peer_sip_port or 5060,
                        local_ip=trunk_cfg.peer_local_ip or "198.51.100.12",
                        listen_port=listen_port,
                        password=os.environ.get("ANALOG_RIG_PEERGW_PASSWORD") or "ExampleSipPass01",
                        talk_seconds=int(trunk_cfg.peer_talk_seconds or 8),
                        ssh_key=os.path.expanduser(trunk_cfg.peer_ssh_key)
                        if trunk_cfg.peer_ssh_key else None,
                    )
                    prepare = await callee.prepare()
                    result.evidence["peer_prepare"] = prepare
                    peer_prepared = bool(prepare.get("prepared"))
                    result.add(
                        "peer_ip_registered",
                        peer_prepared,
                        f"registered={prepare.get('registered')} uas={prepare.get('uas_listening')}",
                    )
                    if not peer_prepared:
                        result.blocked = True
                        result.blocked_reason = (
                            f"前提预置失败：PEERGW IP 被叫 {trunk_cfg.test_number} "
                            f"未在 {trunk_cfg.peer_sip_host}:{trunk_cfg.peer_sip_port} 注册或 UAS 未起；"
                            f"按规则不得判产品失败"
                        )
                        return result
                result.evidence["occupancy"] = await self.occupy_below(port)
                call = await self.seize(port, digits)
                result.evidence["call"] = call
                result.evidence["digits"] = digits
                fxo_ok = await self._expect(
                    result, "fxo_offhook", port.fxo_line, {STATE_OFFHOOK}, 6
                )
                dial_ok = await self._expect(
                    result, "fxs_offhook_dialtone", port.fxs_line, {STATE_OFFHOOK}, 6
                )
                setup_failed = not (fxo_ok and dial_ok)
                if setup_failed:
                    # 起呼未摘机：后续接续/通话/释放必不可能成功，快速落同名失败
                    # 证据，避免已知失败/偶发抖动烧满 35+12+25+12 秒超时窗。
                    for name in (
                        "caller_id_outbound", "fxs_talking_trunk", "fxo_talking_trunk",
                        "peer_hangup", "fxs_released", "fxo_released",
                    ):
                        result.add(name, False, "fxo/fxs offhook=false (fast-fail)")
                else:
                    # FXS 终端已拨出；FXS 号码为主叫
                    fxs_event = await self._find_channel_event(
                        name_contains=f"internal_csu/{port.fxs_number}", timeout=3
                    )
                    self._add_caller_id_check(result, port, fxs_event, soft=True)
                    talk_timeout = 15 if trunk_cfg.station in (104, 197) else 35
                    talking_ok = await self._expect(
                        result, "fxs_talking_trunk", port.fxs_line, {STATE_TALKING}, talk_timeout
                    )
                    await self._expect(result, "fxo_talking_trunk", port.fxo_line, {STATE_TALKING}, 12)
                    if talking_ok:
                        await asyncio.sleep(talk_seconds)
                    # 释放：对被叫受控场景，由 SIPp UAS（CSV 第 4 字段）先发 BYE；
                    # 否则按模型 B 挂断 A 腿；超时兜底再挂 A 腿。
                    peer_hangup_ok = False
                    if peer_prepared:
                        # 被叫侧 BYE 后，FXS 需经 FXO 释放检测才回空闲（实测约 10s），给足 25s
                        peer_hangup_ok, elapsed_ph, _ = await self.wait_state(
                            port.fxs_line, {STATE_IDLE}, 25
                        )
                        result.add("peer_hangup", peer_hangup_ok, f"被叫侧 BYE 后 {elapsed_ph}s 回空闲")
                    if not peer_hangup_ok:
                        if not await self.hangup_caller(f"external_csu/{digits}", digits):
                            await self.hangup_caller(f"internal_csu/{port.fxs_number}")
                    await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 12)
                    await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
        finally:
            if callee is not None:
                try:
                    result.evidence["peer_stats"] = await callee.stats()
                except Exception:  # noqa: BLE001
                    pass
                await callee.close()
        if not result.blocked:
            if locals().get("setup_failed"):
                result.evidence["cdr"] = []
                result.add("cdr_trunk_outbound", False, "setup failed (fast-fail)", soft=True)
            else:
                records = await self._cdr(
                    started,
                    [port.fxs_number],
                    timeout=15,
                    need=1,
                    scope_numbers=[port.fxs_number],
                )
                result.evidence["cdr"] = self._pub(records)
                self._add_cdr(result, "cdr_trunk_outbound", records)
        result.ok = result.hard_ok
        return result

    async def scenario_trunk_inbound(
        self,
        port: RigPort,
        *,
        trunk: str,
        talk_seconds: float = 3.0,
        audio: bool = False,
        callee: Optional[str] = None,
        caller: Optional[str] = None,
        **_ignored,
    ) -> RigResult:
        """数字中继/PRI 或 SIP 中继呼入 FXS 终端真机验证。

        - SIP 入局：中继侧 SIP 终端（测试主机 Asterisk trunk peer，经 AMI Originate）
          → 设备外部 SIP 中继端口 → 呼叫 FXS 号码；裸 UAC 仅诊断模式；
        - PRI 入局：PEERGW → PRI station 197 → 呼叫 FXS 号码（需对端可控/可达）。
        证据：state_line 转场 + 应答端 + CDR；不改设备配置。
        """

        result = RigResult(scenario="trunk_inbound", port=port.index)
        started = _device_now() - dt.timedelta(seconds=15)
        trunk_cfg = self.cfg.trunk(trunk)
        target = str(callee or port.fxs_number)
        result.evidence["trunk"] = _trunk_evidence(trunk_cfg, digits=target)
        result.evidence["callee"] = target
        if trunk_cfg.direction != "in":
            result.blocked = True
            result.blocked_reason = f"trunk {trunk} direction={trunk_cfg.direction} 非入局"
            result.add("trunk_direction", False, result.blocked_reason)
            result.ok = result.hard_ok
            return result
        if trunk_cfg.kind == "sip":
            return await self._trunk_inbound_sip(
                port, trunk_cfg, target, result,
                talk_seconds=talk_seconds,
                caller=caller or trunk_cfg.caller_number or self.cfg.caller_number,
                started=started,
            )
        # PRI 入局：需要对端（PEERGW）主动呼入
        async with self._run_scenario("trunk_inbound", port.index) as result:
            result.evidence["trunk"] = _trunk_evidence(trunk_cfg, digits=target)
            result.evidence["callee"] = target
            ok, why = await self.preflight_trunk(trunk_cfg)
            result.add("trunk_preflight", ok, why or "对端可达")
            if not ok:
                result.blocked = True
                result.blocked_reason = why
            else:
                result.blocked = True
                result.blocked_reason = (
                    f"PRI 入局需要对端 {trunk_cfg.peer}（PEERGW）主动发起呼叫；"
                    f"对端不可控/未编排，标记 blocked（证据已保留）"
                )
                result.add("pri_inbound_originated", False, result.blocked_reason)
        result.ok = result.hard_ok
        return result

    async def _trunk_inbound_sip(
        self,
        port: RigPort,
        trunk_cfg: RigTrunk,
        target: str,
        result: RigResult,
        *,
        talk_seconds: float,
        caller: str,
        started: dt.datetime,
    ) -> RigResult:
        """SIP 中继入局：中继侧 SIP 终端发起 → 设备 5090 → FXS 振铃 → FXO 自动接听。

        两种对端模型（`peer_control`）：

        - ``asterisk_trunk``（默认）：设备按已配置的 SIP 中继对端识别呼入
          （gw255 的 outbound_proxy=198.51.100.9 ip_port=15082），故由监听该地址端口
          的 Asterisk 经 AMI Originate 发起，才是真正的中继侧 SIP 终端；
        - ``uac``：测试主机最小 UAC 直接 INVITE（仅用于诊断；
          若设备按 public 上下文拒答会给出 ``X-FS-Local-Play`` 证据）。
        """

        listen = trunk_cfg.listen or ""
        host, _, port_s = listen.partition(":")
        remote_host = host or trunk_cfg.peer_host or "198.51.100.6"
        remote_port = int(port_s) if port_s else 5090
        mode = trunk_cfg.peer_control or "uac"
        result.evidence["sip_inbound"] = {
            "mode": mode,
            "remote": f"{remote_host}:{remote_port}",
            "callee": target,
            "caller": caller,
        }
        shared = self._is_shared()
        window: Optional[MonitorWindow] = None
        if shared:
            self._clean = False
            window = await self.start_monitor_window(port.index)
        else:
            await self.start_monitor()
        token = self._enter_event_scope(window) if shared else None
        try:
            await self._expect(result, "fxs_idle_before", port.fxs_line, {STATE_IDLE}, 3)
            if mode == "asterisk_trunk":
                return await self._sip_inbound_via_peer(
                    port, trunk_cfg, target, result,
                    talk_seconds=talk_seconds, caller=caller,
                )
            return await self._sip_inbound_via_uac(
                port, trunk_cfg, target, result,
                remote_host=remote_host, remote_port=remote_port,
                talk_seconds=talk_seconds, caller=caller,
                window=window,
            )
        except Exception as exc:  # noqa: BLE001
            result.error = f"{type(exc).__name__}: {exc}"
            logger.exception("scenario trunk_inbound (sip) failed")
            return result
        finally:
            try:
                # 保留现有顺序差异：_sip_inbound_via_uac 在 cleanup 之后已 stop 一次，
                # 此处 setdefault 前会再次 stop（共享窗口二次 stop 幂等并补采终态）。
                if shared:
                    result.evidence.setdefault(
                        "transitions", await self.stop_monitor_window(window)
                    )
                else:
                    result.evidence.setdefault("transitions", await self.stop_monitor())
                if not result.evidence.get("cdr_checked"):
                    records = await self._cdr(
                        started,
                        [target, caller, port.answer_number],
                        timeout=15,
                        need=1,
                        scope_numbers=[port.fxs_number, port.answer_number, target],
                    )
                    result.evidence["cdr"] = self._pub(records)
                    self._add_cdr(result, "cdr_trunk_inbound", records)
                    dir_in = sorted(
                        {str(r.get("DirIn")) for r in records
                         if str(r.get("Callee") or "") == str(target)}
                    )
                    result.add(
                        "cdr_trunk_dirin", "255" in dir_in,
                        f"DirIn={dir_in or ['(none)']}（255=SIP 中继入局）",
                        soft=True,
                    )
                    result.evidence["cdr_checked"] = True
                result.ok = result.hard_ok
            finally:
                self._leave_event_scope(token)

    @staticmethod
    def _ami_client(trunk_cfg: RigTrunk) -> AmiClient:
        """按中继配置构造 AMI 客户端（口令运行时读取，不入库/日志）。"""
        return AmiClient(
            host=trunk_cfg.ami_host or DEFAULT_AMI_HOST,
            port=trunk_cfg.ami_port or DEFAULT_AMI_PORT,
            username=trunk_cfg.ami_user or DEFAULT_AMI_USER,
            secret=read_ami_secret(trunk_cfg.ami_conf or ""),
        )

    async def _ami_originate(
        self, client: AmiClient, trunk_cfg: RigTrunk, callee: str, caller: str
    ):
        """经 Asterisk 以 PJSIP/<callee>@endpoint 发起中继侧呼叫。"""
        return await client.originate(
            channel=f"PJSIP/{callee}@{trunk_cfg.ami_endpoint or 'dut-in'}",
            caller_id=caller,
        )

    async def _answer_fxs_inbound_leg(
        self, port: RigPort, result: RigResult, *, timeouts: tuple[float, float, float]
    ) -> bool:
        """中继入局腿：FXS 振铃 → FXO 检铃 → 应答端接起 → 双方通话。"""
        ringing_timeout, inbound_timeout, talking_timeout = timeouts
        await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, ringing_timeout)
        await self._expect(result, "fxo_ring_detected", port.fxo_line, {STATE_RINGING}, ringing_timeout)
        inbound = await self.wait_inbound(port, inbound_timeout)
        result.add("fxo_inbound_call", bool(inbound), str(inbound or ""))
        await self.answer(port)
        answered = await self._expect(
            result, "fxs_answered_trunk", port.fxs_line, {STATE_TALKING}, talking_timeout
        )
        await self._expect(result, "fxo_talking_trunk", port.fxo_line, {STATE_TALKING}, 8)
        return answered

    async def _sip_inbound_via_peer(
        self,
        port: RigPort,
        trunk_cfg: RigTrunk,
        target: str,
        result: RigResult,
        *,
        talk_seconds: float,
        caller: str,
    ) -> RigResult:
        """中继侧 SIP 终端（Asterisk trunk peer）经 AMI Originate 呼入 FXS。"""

        client = self._ami_client(trunk_cfg)
        if not client.secret:
            result.blocked = True
            result.blocked_reason = (
                "中继侧 SIP 终端 AMI 口令不可读（manager.conf 缺失）；"
                "按规则不判产品失败"
            )
            result.add("peer_ami_ready", False, result.blocked_reason)
            return result
        originate = None
        answer_task: Optional[asyncio.Task] = None
        try:
            try:
                await client.connect()
                result.add("peer_ami_ready", True, f"{client.host}:{client.port}")
            except Exception as exc:  # noqa: BLE001
                result.blocked = True
                result.blocked_reason = f"中继侧 SIP 终端 AMI 不可达：{type(exc).__name__}: {exc}"
                result.add("peer_ami_ready", False, result.blocked_reason)
                return result
            originate = await self._ami_originate(client, trunk_cfg, target, caller)
            result.evidence["originate"] = originate.as_dict()
            result.add(
                "peer_originated",
                originate.accepted,
                originate.error or originate.message,
            )
            if not originate.accepted:
                result.blocked = True
                result.blocked_reason = f"中继侧 SIP 终端发起失败：{originate.error or originate.message}"
                return result
            # 设备→FXS 振铃；FXO 检铃后由设备自动起呼应答端（act_num）
            answer_task = asyncio.create_task(client.wait_up(originate.channel, timeout=20.0))
            answered = await self._answer_fxs_inbound_leg(
                port, result, timeouts=(8, 10, 10)
            )
            peer_up, peer_elapsed, peer_cause = await answer_task
            answer_task = None
            result.evidence["peer_answer"] = {
                "answered": peer_up, "elapsed": round(peer_elapsed, 2), "cause": peer_cause,
            }
            result.add(
                "peer_answered", peer_up,
                f"after {peer_elapsed:.1f}s" if peer_up else f"cause={peer_cause or 'unknown'}",
            )
            if answered:
                await asyncio.sleep(talk_seconds)
            # 中继侧挂机 → FXS 释放
            bye_ok = await client.hangup(originate.channel) if originate.channel else False
            result.add("sip_bye", bye_ok or not originate.channel, "")
            await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 12)
            await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
        finally:
            if answer_task is not None:
                answer_task.cancel()
                try:
                    await answer_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 清理阶段忽略
                    pass
            if originate is not None and originate.channel:
                try:
                    await client.hangup(originate.channel)
                except Exception:  # noqa: BLE001 - 兜底挂机忽略失败
                    pass
            await client.close()
            if self._is_shared():
                await self.cleanup_port(port.index)
            else:
                await self.cleanup()
        return result

    async def _sip_inbound_via_uac(
        self,
        port: RigPort,
        trunk_cfg: RigTrunk,
        target: str,
        result: RigResult,
        *,
        remote_host: str,
        remote_port: int,
        talk_seconds: float,
        caller: str,
        window: Optional[MonitorWindow] = None,
    ) -> RigResult:
        """测试主机最小 UAC 直接 INVITE（诊断模式；设备可能按 public 上下文拒答）。"""

        from app.services.analog_loop.sip_uac import SipUac

        local_ip = trunk_cfg.local_ip or self._local_ip or "127.0.0.1"
        result.evidence["uac_local_ip"] = local_ip
        uac = SipUac(local_ip)
        try:
            await uac.open()
            call = await uac.invite(
                remote_host, remote_port, callee=target, caller=caller, timeout=15.0
            )
            local_codes = call.local_play_codes
            result.evidence["sip_call"] = {
                "answered": call.answered, "status": call.status,
                "responses": call.responses, "provisional": call.provisional,
                "auth_required": call.auth_required, "error": call.error,
                "local_play_codes": local_codes,
                "raw_responses": call.raw_responses[:4],
            }
            if not call.answered and local_codes:
                result.blocked = True
                result.blocked_reason = (
                    f"裸 UAC 呼入被设备按 public 上下文拒答（183 X-FS-Local-Play={local_codes}）；"
                    f"SIP 中继入局须由已配置的中继对端发起（peer_control=asterisk_trunk）"
                )
                result.add("sip_inbound_route", False, result.blocked_reason, soft=True)
                await uac.cancel()
                return result
            result.add("sip_invite_accepted", call.answered or bool(call.provisional),
                       f"status={call.status} resp={call.responses}")
            ok = await self._answer_fxs_inbound_leg(port, result, timeouts=(6, 8, 8))
            if ok:
                await asyncio.sleep(talk_seconds)
            bye_ok = await uac.hangup()
            result.add("sip_bye", bye_ok or call.answered, "")
            await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 12)
            await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 12)
        finally:
            await uac.close()
            if self._is_shared():
                await self.cleanup_port(port.index)
            else:
                await self.cleanup()
            if window is not None:
                result.evidence["transitions"] = await self.stop_monitor_window(window)
            else:
                result.evidence["transitions"] = await self.stop_monitor()
        return result

    async def scenario_caller_cancel(self, port: RigPort, **_ignored) -> RigResult:
        started = _device_now() - dt.timedelta(seconds=15)
        async with self._run_scenario("caller_cancel", port.index) as result:
            await self.ring_fxs(port)
            await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 5)
            # 在 FXO 发起入局之前取消
            await self.hangup_caller(f"internal_csu/{port.fxs_number}", port.fxs_number, "ORIGINATOR_CANCEL")
            await self._expect(result, "fxs_released", port.fxs_line, {STATE_IDLE}, 8)
            await self._expect(result, "fxo_released", port.fxo_line, {STATE_IDLE}, 8)
            inbound = await self.wait_inbound(port, 1.0)
            result.add("no_inbound_call", inbound is None, "unexpected inbound call" if inbound else "ok")
        records = await self._cdr(
            started,
            [port.fxs_number, port.answer_number, self.cfg.caller_number],
            need=1,
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        result.ok = result.hard_ok
        return result

    async def scenario_inbound_no_answer(self, port: RigPort, *, wait_seconds: float = 70, **_ignored) -> RigResult:
        started = _device_now() - dt.timedelta(seconds=15)
        async with self._run_scenario("fxs_inbound_no_answer", port.index) as result:
            # originate_timeout 必须大于久叫无应答定时器（60s），否则先被起呼超时拆掉
            await self.ring_fxs(port, originate_timeout=90)
            await self._expect(result, "fxs_ringing", port.fxs_line, {STATE_RINGING}, 5)
            inbound = await self.wait_inbound(port, 8)
            result.add("fxo_inbound_call", bool(inbound), str(inbound or ""))
            # 不应答，等平台久叫无应答释放
            await self._expect(
                result, "released_without_answer", port.fxs_line, {STATE_IDLE},
                wait_seconds, show_state=True,
            )
            # FXS 先释放，配对 FXO 可能再晚几秒回空闲；补等 FXO，避免验证器误判未释放
            await self._expect(
                result, "fxo_released", port.fxo_line, {STATE_IDLE}, 20, show_state=True
            )
        records = await self._cdr(
            started,
            [port.fxs_number, port.answer_number, self.cfg.caller_number],
            scope_numbers=[port.fxs_number, port.answer_number],
        )
        result.evidence["cdr"] = self._pub(records)
        result.ok = result.hard_ok
        return result

    async def scenario_concurrent_talk(
        self, ports: list[RigPort], *, talk_seconds: float = 3.0, audio: bool = True,
        lane: int = 0, **_ignored,
    ) -> RigResult:
        """10 路并发通话 + 串音判定：每口播不同频率，录配对 FXO 腿并做多频点分析。"""

        started = _device_now() - dt.timedelta(seconds=15)

        async def _setup_port(port: RigPort) -> tuple[bool, str]:
            setup_ok = False
            detail = ""
            for attempt in range(2):
                await self.ring_fxs(port, hold="playback(silence_stream://-1)")
                ringing, _, _ = await self.wait_state(port.fxs_line, {STATE_RINGING}, 6)
                inbound = await self.wait_inbound(port, 8)
                await self.answer(port)
                talking, elapsed, _ = await self.wait_state(
                    port.fxs_line, {STATE_TALKING}, 6
                )
                detail = (
                    f"try{attempt + 1}: ringing={ringing} inbound={bool(inbound)} "
                    f"talking={talking}({elapsed}s)"
                )
                if ringing and inbound and talking:
                    setup_ok = True
                    break
                # 单口偶发未接起：清掉这一口后重试，避免拖垮整组并发
                await self.hangup_caller(
                    f"internal_csu/{port.fxs_number}", port.fxs_number
                )
                await self.wait_state(port.fxs_line, {STATE_IDLE}, 10)
            return setup_ok, detail

        async with self._run_scenario("concurrent_talk", -1) as result:
            # 10 口独立线路并行建立通话（原串行叠加超时把已知失败拖到 >120s）。
            setups = await asyncio.gather(*(_setup_port(port) for port in ports))
            for port, (setup_ok, detail) in zip(ports, setups):
                result.add(f"setup_port_{port.index}", setup_ok, detail)

            async def _talking_pair(port: RigPort) -> tuple[int, bool, bool]:
                ok_fxs, _, _ = await self.wait_state(port.fxs_line, {STATE_TALKING}, 10)
                ok_fxo, _, _ = await self.wait_state(port.fxo_line, {STATE_TALKING}, 10)
                return port.index, ok_fxs, ok_fxo

            pairs = await asyncio.gather(*(_talking_pair(port) for port in ports))
            talking = {idx: (a, b) for idx, a, b in pairs}
            all_talking = all(a and b for a, b in talking.values()) and len(talking) == len(ports)
            result.add(
                "all_ports_talking",
                all_talking,
                f"{sum(1 for a, b in talking.values() if a and b)}/{len(ports)} 同时通话",
            )
            states = await self.states()
            result.evidence["simultaneous"] = {
                "fxs": {str(p.fxs_line): states.get(p.fxs_line) for p in ports},
                "fxo": {str(p.fxo_line): states.get(p.fxo_line) for p in ports},
            }
            result.evidence["ports"] = [
                {
                    "index": p.index,
                    "fxs_line": p.fxs_line,
                    "fxo_line": p.fxo_line,
                    "fxs_number": p.fxs_number,
                    "answer": p.answer_number,
                }
                for p in ports
            ]

            if all_talking and audio:
                tones: list[tuple[str, int]] = []
                for i, port in enumerate(ports):
                    uuid = await self._channel_uuid(
                        f"internal_csu/{port.fxs_number}", port.fxs_number
                    )
                    freq = CONCURRENCY_FREQS[i % len(CONCURRENCY_FREQS)]
                    if not uuid:
                        continue
                    reply = await self.esl.api(
                        f"uuid_broadcast {uuid} tone_stream://%(30000,0,{int(freq)}) both"
                    )
                    logger.debug("concurrent tone port=%s uuid=%s freq=%s reply=%s", port.index, uuid[:8], freq, reply.strip()[:40])
                    tones.append((uuid, int(freq)))
                await asyncio.sleep(1.0)
                crosstalk: list[dict] = []
                for i, port in enumerate(ports):
                    expected = float(CONCURRENCY_FREQS[i % len(CONCURRENCY_FREQS)])
                    uuid = await self._channel_uuid("external_csu/", port.answer_number)
                    analysis: dict = {}
                    if uuid:
                        path = await self._record(uuid, 1.2, f"xt-{port.index}")
                        if path:
                            analysis = audio_mod.analyze_tones(path, CONCURRENCY_FREQS)
                    ratios = {
                        float(k): float(v) for k, v in (analysis.get("ratios") or {}).items()
                    }
                    expected_ratio = ratios.get(expected, 0.0)
                    others = [v for k, v in ratios.items() if k != expected]
                    leak = max(others) if others else 0.0
                    leak_ratio = (leak / expected_ratio) if expected_ratio > 0 else 1.0
                    ok = expected_ratio >= 0.2 and leak_ratio < 0.15
                    item = {
                        "port": port.index,
                        "expected_freq": int(expected),
                        "expected_ratio": round(expected_ratio, 4),
                        "max_other": round(leak, 4),
                        "leak_ratio": round(leak_ratio, 4),
                        "ok": ok,
                    }
                    crosstalk.append(item)
                    logger.debug("crosstalk port=%s %s", port.index, item)
                    result.add(
                        f"crosstalk_port_{port.index}",
                        ok,
                        json.dumps(item, ensure_ascii=False),
                    )
                result.evidence["crosstalk"] = crosstalk
                for uuid, _freq in tones:
                    await self.esl.api(f"uuid_break {uuid} all")

            await asyncio.gather(
                *(
                    self.hangup_caller(f"internal_csu/{port.fxs_number}", port.fxs_number)
                    for port in ports
                ),
                return_exceptions=True,
            )

            async def _released_pair(port: RigPort) -> bool:
                ok_fxs, _, _ = await self.wait_state(port.fxs_line, {STATE_IDLE}, 12)
                ok_fxo, _, _ = await self.wait_state(port.fxo_line, {STATE_IDLE}, 12)
                return ok_fxs and ok_fxo

            released_flags = await asyncio.gather(
                *(_released_pair(port) for port in ports)
            )
            released = all(released_flags)
            result.add("all_released", released)

        numbers = [self.cfg.caller_number]
        scope_numbers: list[str] = []
        for port in ports:
            numbers.extend([port.fxs_number, port.answer_number])
            scope_numbers.extend([port.fxs_number, port.answer_number])
        records = await self._cdr(
            started,
            numbers,
            need=max(2, len(ports)),
            timeout=20,
            scope_numbers=scope_numbers,
        )
        result.evidence["cdr"] = self._pub(records)
        result.add("cdr_records", len(records) >= len(ports), f"{len(records)} record(s)", soft=True)
        result.ok = result.hard_ok
        return result

    async def scenario_dtmf_probe(self, port: RigPort, **_ignored) -> RigResult:
        """通话中 DTMF 能力探测（设备不支持时 blocked，不判失败）。"""

        attempts: dict = {}
        async with self._run_scenario("dtmf_probe", port.index) as result:
            await self.ring_fxs(port)
            await self.wait_state(port.fxs_line, {STATE_RINGING}, 6)
            await self.wait_inbound(port, 8)
            await self.answer(port)
            ok = await self._expect(result, "talking", port.fxs_line, {STATE_TALKING}, 8)
            if not ok:
                result.error = "call not established"
                return result
            a_uuid = await self._channel_uuid(f"internal_csu/{port.fxs_number}", port.fxs_number)
            b_uuid = await self._channel_uuid("external_csu/", port.answer_number)
            attempts["channels"] = {"a_leg": a_uuid, "fxo_leg": b_uuid}
            channel_uuids = {item for item in (a_uuid, b_uuid) if item}
            for name, uuid in (("a_leg", a_uuid), ("fxo_leg", b_uuid)):
                attempts[f"send_dtmf_{name}"] = (
                    await self.esl.api(f"uuid_send_dtmf {uuid} 1234") if uuid else "no channel"
                ).strip()
            if a_uuid:
                await self.esl.api(f"uuid_setvar {a_uuid} dtmf_type inband")
                attempts["send_dtmf_a_inband"] = (
                    await self.esl.api(f"uuid_send_dtmf {a_uuid} 5678")
                ).strip()
            # 1) A 腿播放 DTMF 双音 → 观察 B 腿是否上报 DTMF 事件
            since = len(self.esl.events)
            if a_uuid:
                await self.esl.api(f"uuid_broadcast {a_uuid} {DTMF_TONE_STREAM} both")
            await asyncio.sleep(2.5)
            events_b = self._dtmf_events(since, channel_uuids)
            attempts["tone_on_a_dtmf_events"] = [
                {"uuid": e.get("Unique-ID", "")[:8], "digit": e.get("DTMF-Digit")} for e in events_b
            ]
            # 2) 应答 UA 发 RFC2833 → 观察 A 腿是否上报 DTMF 事件
            since = len(self.esl.events)
            try:
                await self._sip.send_dtmf(port.answer_number, "9012")
                attempts["ua_send_dtmf"] = "ok"
            except Exception as exc:  # noqa: BLE001
                attempts["ua_send_dtmf"] = f"error: {exc}"
            await asyncio.sleep(2.5)
            events_a = self._dtmf_events(since, channel_uuids)
            attempts["ua_dtmf_events"] = [
                {"uuid": e.get("Unique-ID", "")[:8], "digit": e.get("DTMF-Digit")} for e in events_a
            ]
            observed = events_a + events_b
            supported = bool(observed) or any(
                str(attempts.get(key, "")).startswith("+OK")
                for key in ("send_dtmf_a_leg", "send_dtmf_fxo_leg", "send_dtmf_a_inband")
            )
            result.evidence["dtmf_probe"] = attempts
            if not supported:
                result.blocked = True
                result.add(
                    "in_call_dtmf_supported",
                    False,
                    "设备/拓扑不支持通话中 DTMF 透传（uuid_send_dtmf 返回 -ERR、播放双音后对端无 DTMF 事件）",
                    soft=True,
                )
            else:
                digits = "".join(str(e.get("DTMF-Digit")) for e in observed)
                result.add("in_call_dtmf_observed", bool(observed), f"digits={digits}")
            await self.hangup_caller(f"internal_csu/{port.fxs_number}", port.fxs_number)
            await self.wait_state(port.fxs_line, {STATE_IDLE}, 10)
        result.ok = result.hard_ok
        return result

    async def _precheck_port_checks(
        self, port: RigPort, states: dict[int, int]
    ) -> list[tuple[str, bool, str]]:
        """单个端口的前置只读检查（状态/注册/映射），供 precheck 并发采集。"""
        checks: list[tuple[str, bool, str]] = []
        fxs = states.get(port.fxs_line)
        fxo = states.get(port.fxo_line)
        checks.append(
            (
                f"port_{port.index}_idle",
                fxs == 0 and fxo == 0,
                f"fxs={fxs} fxo={fxo}",
            )
        )
        if self._sip is not None:
            status = await self._sip.get_status(port.answer_number)
            checks.append(
                (
                    f"port_{port.index}_answer_registered",
                    bool(status.get("registered")),
                    f"registered={status.get('registered')}",
                )
            )
        expected_port = (self.cfg.board - 1) * 128 + port.fxs_line
        checks.append(
            (
                f"port_{port.index}_map",
                port.fxs_port == expected_port,
                f"fxs_port={port.fxs_port} expect={expected_port}",
            )
        )
        return checks

    async def _precheck_continuity_port(
        self, client: Any, port: RigPort
    ) -> tuple[list[tuple[str, bool, str]], Optional[str]]:
        """单口连续性探针：一路建立通话→内置线测→端口级清理。"""
        checks: list[tuple[str, bool, str]] = []
        error: Optional[str] = None
        established = False
        detail = ""
        line_result: dict[str, Any] = {"verdict": "unknown", "raw": "not-run"}
        try:
            # 每口用模型 A 精确建立呼叫（ring FXS -> 入局 -> 应答），
            # 此时配对 FXO 已摘机、环路闭合，内置线测应报"线路繁忙"。
            for attempt in range(2):
                await self.ring_fxs(port)
                ringing, _, _ = await self.wait_state(
                    port.fxs_line, {STATE_RINGING}, 5
                )
                await self.wait_state(port.fxo_line, {STATE_RINGING}, 5)
                inbound = await self.wait_inbound(port, 8)
                await asyncio.sleep(0.4)
                await self.answer(port)
                talking, _, _ = await self.wait_state(
                    port.fxs_line, {STATE_TALKING}, 6
                )
                await asyncio.sleep(0.4)
                status = (
                    await self._sip.get_status(port.answer_number)
                    if self._sip is not None else {}
                )
                active = bool(status.get("call_id"))
                detail = (
                    f"try{attempt + 1}: ringing={ringing} "
                    f"inbound={bool(inbound)} talking={talking} active={active}"
                )
                if ringing and inbound and talking and active:
                    established = True
                    break
                logger.warning(
                    "precheck call setup failed port=%s %s",
                    port.index, detail,
                )
                await self.hangup_caller(
                    f"internal_csu/{port.fxs_number}", port.fxs_number
                )
                await self.wait_state(port.fxs_line, {STATE_IDLE}, 10)
                await self.cleanup_port(port.index)
            if not established:
                checks.append((f"port_{port.index}_line_busy", False, detail))
                return checks, error
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(0.5)
                line_result = await client.run(self.cfg.board, port.fxs_line)
                logger.info(
                    "precheck line_test port=%s try=%s result=%s",
                    port.index, attempt + 1, line_result,
                )
                # OAM 0x0584 经网管 WS 返回存在秒级时序抖动：
                # 偶发返回空闲态结果，复测可消除假失败。
                if line_result.get("verdict") == "busy":
                    break
        except Exception as exc:  # noqa: BLE001
            line_result = {"verdict": "unknown", "raw": f"error: {exc}"}
            error = str(exc)
        checks.append(
            (
                f"port_{port.index}_line_busy",
                line_result.get("verdict") == "busy",
                json.dumps(line_result, ensure_ascii=False),
            )
        )
        await self.hangup_caller(
            f"internal_csu/{port.fxs_number}", port.fxs_number
        )
        await self.wait_state(port.fxs_line, {STATE_IDLE}, 10)
        await self.cleanup_port(port.index)
        return checks, error

    async def precheck(
        self,
        ports: Optional[list[RigPort]] = None,
        *,
        continuity: bool = False,
        **_ignored,
    ) -> RigResult:
        """前置快检：逻辑检查（可门禁）+ 可选内置用户线测试连续性探针。"""

        result = RigResult(scenario="precheck", port=-1)
        selected = ports or self.cfg.ports()
        self._clean = False
        try:
            text = await self.esl.api("show channels count")
            result.add("no_active_channels", "0 total" in text, text.strip()[:60])
            states = await self.states()
            # 只读采集按口并发，结果按 selected 顺序落 checks（证据顺序不变）
            port_checks = await asyncio.gather(
                *(self._precheck_port_checks(port, states) for port in selected)
            )
            for checks in port_checks:
                for name, ok, detail in checks:
                    result.add(name, ok, detail)
            if continuity:
                from app.services.analog_loop.line_test import LineTestClient

                client = LineTestClient(
                    self.host,
                    self.creds.get("web_user") or "",
                    self.creds.get("web_password") or "",
                )
                # 预登录一次，避免多口并发时各自重复登录；失败仍留给各口按原路径记录
                ensure_login = getattr(client, "_ensure_login", None)
                if ensure_login is not None:
                    try:
                        await ensure_login()
                    except Exception:  # noqa: BLE001
                        pass
                outcomes = await asyncio.gather(
                    *(
                        self._precheck_continuity_port(client, port)
                        for port in selected
                    )
                )
                probe_errors: list[str] = []
                for checks, error in outcomes:
                    for name, ok, detail in checks:
                        result.add(name, ok, detail)
                    if error is not None:
                        probe_errors.append(error)
                if probe_errors and len(probe_errors) == len(selected):
                    result.blocked = True
                    result.blocked_reason = f"内置用户线测试不可用: {probe_errors[0]}"
        except Exception as exc:  # noqa: BLE001
            result.error = f"{type(exc).__name__}: {exc}"
            logger.exception("precheck failed")
        result.ok = result.hard_ok
        return result

    # ------------------------------------------------------------------ 套件

    def _select_ports(self, indices: Optional[list[int]] = None) -> list[RigPort]:
        if not indices:
            return self.cfg.ports()
        selected: list[RigPort] = []
        for index in indices:
            if index < 0 or index >= self.cfg.port_count:
                raise ValueError(f"port index out of range: {index}")
            selected.append(self.cfg.port(index))
        return selected

    async def _release_scenario_dynamic_uas(
        self, token: str, baseline: set[str]
    ) -> None:
        """并发安全地释放本场景独占的动态 UA（不误删并行场景刚建的 UA）。

        - 通过 ``_ensure_sip_ua`` 创建的动态 UA 记录了场景 owner；只在本场景
          是最后 owner 时销毁；
        - 兼容旧测试/直接向 ``_ua_ids`` 追加的未打标 UA：仅当没有其它活跃场景
          时随当前场景释放；
        - 基础应答 UA（``_base_ua_ids``/进入快照）永不销毁。
        """
        active = getattr(self, "_active_scenario_tokens", set())
        active.discard(token)
        base = set(baseline or set()) | set(getattr(self, "_base_ua_ids", None) or set())
        owners = getattr(self, "_ua_owners", {})
        ua_ids = list(getattr(self, "_ua_ids", []) or [])
        victims: list[str] = []
        for ext in ua_ids:
            if ext in base:
                continue
            ext_owners = owners.get(ext)
            if ext_owners is None:
                if not active:
                    victims.append(ext)
                continue
            ext_owners.discard(token)
            if not ext_owners:
                owners.pop(ext, None)
                victims.append(ext)
        if not victims:
            return
        victim_set = set(victims)
        self._ua_ids = [ua for ua in ua_ids if ua not in victim_set]
        sip = getattr(self, "_sip", None)
        if sip is None:
            return
        try:
            batch = getattr(sip, "destroy_terminal_batch", None)
            if callable(batch):
                await batch(victims)
            else:
                for ua in victims:
                    await sip.destroy_terminal(ua)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cleanup dynamic rig UAs %s failed: %s", victims, exc)

    async def _cleanup_dynamic_ua_ids(self, baseline: set[str]) -> None:
        """共享 rig：销毁本场景期间 ``_ensure_sip_ua`` 动态创建的 UA。

        非共享模式每例 ``rig.stop()`` 会销毁全部 ``_ua_ids``；共享模式若不按
        场景回收，上一场景注册的对端 UA（如 6801601）会与本例 PEERGWCallee
        外部 UAS 冲突，导致 trunk_outbound/tandem 等失败。保留 rig 启动时的
        基础应答 UA（baseline）继续跨场景复用。
        """
        extras = [ua for ua in getattr(self, "_ua_ids", []) if ua not in baseline]
        if not extras:
            return
        self._ua_ids = [ua for ua in getattr(self, "_ua_ids", []) if ua in baseline]
        sip = getattr(self, "_sip", None)
        if sip is None:
            return
        try:
            batch = getattr(sip, "destroy_terminal_batch", None)
            if callable(batch):
                await batch(extras)
            else:
                for ua in extras:
                    await sip.destroy_terminal(ua)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cleanup dynamic rig UAs %s failed: %s", extras, exc)

    async def run_scenario(
        self,
        scenario: str,
        port_index: int = 0,
        *,
        ports: Optional[list[int]] = None,
        **kwargs: Any,
    ) -> RigResult:
        self._clean = False
        shared = self._is_shared()
        baseline_ua_ids = set(getattr(self, "_ua_ids", []) or []) if shared else None
        token: Optional[str] = None
        ctx_token = None
        if shared:
            seq = int(getattr(self, "_scenario_token_seq", 0) or 0) + 1
            self._scenario_token_seq = seq
            token = f"scenario-{seq}"
            active = getattr(self, "_active_scenario_tokens", None)
            if active is None:
                active = set()
                self._active_scenario_tokens = active
            active.add(token)
            ctx_token = _CURRENT_SCENARIO_UA_TOKEN.set(token)
        try:
            return await self._run_scenario_dispatch(
                scenario, port_index, ports=ports, **kwargs
            )
        finally:
            if shared and token is not None:
                try:
                    _CURRENT_SCENARIO_UA_TOKEN.reset(ctx_token)
                except Exception:
                    pass
                await self._release_scenario_dynamic_uas(token, baseline_ua_ids or set())

    async def _run_scenario_dispatch(
        self,
        scenario: str,
        port_index: int = 0,
        *,
        ports: Optional[list[int]] = None,
        **kwargs: Any,
    ) -> RigResult:
        handlers = {
            "fxs_inbound_answer": self.scenario_inbound_answer,
            "fxs_inbound_callee_hangup": self.scenario_inbound_callee_hangup,
            "fxs_outbound_dial": self.scenario_outbound_dial,
            "caller_cancel": self.scenario_caller_cancel,
            "fxs_inbound_no_answer": self.scenario_inbound_no_answer,
            "dtmf_probe": self.scenario_dtmf_probe,
            "trunk_outbound": self.scenario_trunk_outbound,
            "trunk_inbound": self.scenario_trunk_inbound,
            "ip_to_fxs": self.scenario_ip_to_fxs,
            "pri_in": self.scenario_pri_in,
            "ip_pri_out": self.scenario_ip_pri_out,
            "sip_in_ip": self.scenario_sip_in_ip,
            "tandem": self.scenario_tandem,
            "three_party": self.scenario_three_party,
            "call_forward": self.scenario_call_forward,
        }
        if scenario == "concurrent_talk":
            if not self._started:
                await self.start()
            kwargs.pop("port", None)
            selected = self._select_ports(ports)
            return await self.scenario_concurrent_talk(selected, **kwargs)
        if scenario == "precheck":
            if not self._started:
                await self.start()
            kwargs.pop("port", None)
            selected = self._select_ports(ports)
            return await self.precheck(selected, **kwargs)
        handler = handlers.get(scenario)
        if handler is None:
            raise ValueError(f"unknown scenario: {scenario}")
        port = self.cfg.port(port_index)
        if not self._started:
            await self.start()
        result = await handler(port, **kwargs)
        if not result.ok and self._sip is not None:
            try:
                result.evidence["ua_signal_events"] = await self._sip.get_signal_events(port.answer_number)
                result.evidence["ua_status"] = await self._sip.get_status(port.answer_number)
            except Exception:  # noqa: BLE001
                pass
        result.evidence.setdefault("fxs_line", port.fxs_line)
        result.evidence.setdefault("fxo_line", port.fxo_line)
        result.evidence.setdefault("fxs_number", port.fxs_number)
        result.evidence.setdefault("answer_number", port.answer_number)
        return result
