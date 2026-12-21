"""内置动作处理（R-03 拆分）。

从 TestExecutor 迁出的内置动作 dispatch 与 wait/off_hook/noop/analog_case/expect 处理。
行为保持不变；由 TestExecutor 继承混入类调用。
"""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

# 保持日志记录器名与原执行器一致，兼容既有日志过滤与 caplog 断言。
logger = logging.getLogger("app.engine.executor")

# 端口分片：worker 调度器按用例注入目标端口（0..analog_shard_port_count-1），
# 未注入时沿用步骤参数 port（兼容单测/未启用调度路径）。
CURRENT_ANALOG_PORT: ContextVar[Optional[int]] = ContextVar(
    "CURRENT_ANALOG_PORT", default=None
)
# 模拟线路逻辑车道（FWD 3 车道 / 中继场景 2 车道），由流式调度器按资源计划注入。
CURRENT_ANALOG_LANE: ContextVar[Optional[int]] = ContextVar(
    "CURRENT_ANALOG_LANE", default=None
)

# 共享 rig 缓存：按 (target_host, ssh_user) 复用，批次末 cleanup_shared_rigs 停止。
_SHARED_RIGS: dict[tuple[str, str], Any] = {}
_SHARED_RIG_LOOPS: dict[tuple[str, str], Any] = {}
_SHARED_RIG_LOCKS: dict[tuple[str, str], tuple[Any, asyncio.Lock]] = {}

# 多口/固定资源场景不参与端口分片（沿用参数端口/全部端口）。
_NON_SHARD_SCENARIOS = frozenset({
    "concurrent_talk",
    "precheck",
    "tandem",
    "call_forward",
    "fxs_outbound_dial",
    "trunk_outbound",
})


def _setting_value(name: str, default: Any) -> Any:
    """惰性读取配置（兼容测试中 get_settings 的 monkeypatch/桩对象）。"""
    try:
        from app.config import get_settings

        settings = get_settings()
    except Exception:  # noqa: BLE001 - 配置不可读时按默认
        return default
    value = getattr(settings, name, default)
    return default if value is None else value


def _setting_bool(name: str, default: bool) -> bool:
    value = _setting_value(name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _setting_int(name: str, default: int) -> int:
    value = _setting_value(name, default)
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            return int(text)
    return default


def _shared_rig_key(target_host: str, credentials: dict) -> tuple[str, str]:
    return (str(target_host or ""), str(credentials.get("ssh_user") or ""))


def _get_shared_rig_lock(key: tuple[str, str]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    entry = _SHARED_RIG_LOCKS.get(key)
    if entry is not None and entry[0] is loop:
        return entry[1]
    lock = asyncio.Lock()
    _SHARED_RIG_LOCKS[key] = (loop, lock)
    return lock


async def _get_or_create_shared_rig(target_host: str, credentials: dict):
    """按 (host, ssh_user) 获取共享 rig；同 key 首次并发仅建一个实例。"""
    key = _shared_rig_key(target_host, credentials)
    loop = asyncio.get_running_loop()
    rig = _SHARED_RIGS.get(key)
    if rig is not None and _SHARED_RIG_LOOPS.get(key) is loop:
        return rig
    if rig is not None:
        # 事件循环已变化（跨任务/测试新 loop）：旧连接不可复用，丢弃重建。
        _SHARED_RIGS.pop(key, None)
        _SHARED_RIG_LOOPS.pop(key, None)
    lock = _get_shared_rig_lock(key)
    async with lock:
        rig = _SHARED_RIGS.get(key)
        if rig is not None and _SHARED_RIG_LOOPS.get(key) is loop:
            return rig
        from app.capabilities.analog_rig import build_rig

        rig = await build_rig(
            host=target_host, credentials=credentials, shared=True
        )
        _SHARED_RIGS[key] = rig
        _SHARED_RIG_LOOPS[key] = loop
        return rig


async def flush_shared_rigs_forward() -> None:
    """前转相位结束：刷新共享 rig 的前转运行时清理（DB 残留已由各例清掉）。"""
    for _key, rig in list(_SHARED_RIGS.items()):
        flush = getattr(rig, "flush_forward_cleanup", None)
        if not callable(flush):
            continue
        try:
            await flush()
        except Exception as exc:  # noqa: BLE001 - 单个 rig 失败不阻断后续
            logger.warning("flush_shared_rigs_forward failed: %s", exc)


async def cleanup_shared_rigs() -> None:
    """批次末统一停止并清空共享 rig（幂等、异常安全）。"""
    items = list(_SHARED_RIGS.items())
    _SHARED_RIGS.clear()
    _SHARED_RIG_LOOPS.clear()
    _SHARED_RIG_LOCKS.clear()
    for key, rig in items:
        try:
            await rig.stop()
        except Exception as exc:  # noqa: BLE001 - 单个 rig 失败不阻断其它清理
            logger.warning("cleanup shared analog rig %s failed: %s", key, exc)


def _resolve_effective_analog_port(
    scenario: str,
    port_index: int,
    params: dict,
    ports: Any,
    *,
    shared: bool,
    sharding: bool,
    rig_cfg: Any,
) -> int:
    """单口场景在共享 rig + 端口分片开启时采用调度器注入端口。"""
    if not shared or not sharding:
        return port_index
    if scenario in _NON_SHARD_SCENARIOS:
        return port_index
    if ports or params.get("ports") not in (None, "", []):
        return port_index
    injected = CURRENT_ANALOG_PORT.get()
    if injected is None:
        return port_index
    try:
        candidate = int(injected)
    except (TypeError, ValueError):
        return port_index
    shard_count = _setting_int("analog_shard_port_count", 8)
    port_count = int(getattr(rig_cfg, "port_count", 0) or 0)
    if shard_count <= 0 or port_count <= 0:
        return port_index
    if 0 <= candidate < min(shard_count, port_count):
        return candidate
    return port_index


def _parse_analog_case_params(params: dict, test_case) -> tuple:
    """解析 analog_case 步骤参数（场景/端口/通话时长/额外矩阵参数）。"""
    step_name = params.get("name") or (test_case.test_steps or "")
    scenario = params.get("scenario")
    port = params.get("port")
    if scenario is None or port is None:
        import re

        text = f"{step_name} {getattr(test_case, 'test_steps', '') or ''}"
        if scenario is None:
            for candidate in (
                "fxs_inbound_answer",
                "fxs_inbound_callee_hangup",
                "fxs_outbound_dial",
                "caller_cancel",
                "fxs_inbound_no_answer",
                "trunk_outbound",
                "trunk_inbound",
            ):
                if candidate in text:
                    scenario = candidate
                    break
        if port is None:
            match = re.search(r"(?:端口|port)\s*[（(]?\s*(\d+)", text, re.IGNORECASE)
            port = int(match.group(1)) if match else 0
    scenario = scenario or "fxs_inbound_answer"
    port_index = int(port)
    talk_seconds = float(params.get("talk_seconds") or params.get("talk") or 3)
    audio = bool(params.get("audio", True))
    host = params.get("host") or None
    ports = params.get("ports")
    if isinstance(ports, str):
        ports = [int(item) for item in ports.split(",") if item.strip()]
    elif isinstance(ports, list):
        ports = [int(item) for item in ports]
    extra_params: dict = {}
    if scenario == "precheck":
        extra_params["continuity"] = bool(params.get("continuity", False))
    if scenario in ("trunk_outbound", "trunk_inbound"):
        trunk_name = params.get("trunk") or params.get("trunk_name")
        if trunk_name is None:
            trunk_name = "sip_out" if scenario == "trunk_outbound" else "sip_in"
        extra_params["trunk"] = str(trunk_name)
    # 中继矩阵场景的显式参数（汇接矩阵/入局应答侧/中继名）
    for key in ("trunk", "matrix", "out_trunk", "in_prefix", "answer_target", "callee", "caller"):
        if params.get(key) is not None:
            extra_params[key] = params.get(key)
    return scenario, port_index, talk_seconds, audio, host, ports, extra_params


class BuiltinActionsMixin:
    """内置动作 dispatch 与 handler。"""

    # ---- 内置动作 handler（dispatch 表） ----

    async def _execute_builtin(
        self, action: str, params: dict, test_case: TestCase, context: TestContext,
        device_config: Optional[dict] = None,
    ):
        """执行内置动作（dispatch 表替代长 if-elif 链）"""
        handler = self._BUILTIN_HANDLERS.get(action)
        if handler is None:
            logger.warning(f"Unknown builtin action: {action}")
            return
        await handler(self, action, params, test_case, context, device_config)

    async def _builtin_wait(self, action, params, test_case, context, device_config=None):
        duration = params.get("duration", params.get("timeout", 1))
        # 场景模板的 duration 可能来自 ${slots.*} 替换，类型是字符串；
        # asyncio.sleep 只接受数值，这里统一收敛，非法值退化为 1 秒。
        try:
            seconds = float(duration)
        except (TypeError, ValueError):
            seconds = 1.0
        await self._run_with_heartbeat(
            asyncio.sleep(max(0.0, seconds)), context, test_case, "wait"
        )

    async def _builtin_off_hook(self, action, params, test_case, context, device_config=None):
        ext = params.get("caller") or params.get("from_ua") or test_case.caller_number or ""
        logger.info(f"Off-hook: {ext}")
        await self._push_operation_log(context, f"摘机: {ext}")

    async def _builtin_noop(self, action, params, test_case, context, device_config=None):
        # verify / alarm / restore / cancel 在验证阶段或插件中处理
        pass

    async def _builtin_analog_case(self, action, params, test_case, context, device_config=None):
        """执行一次 FXS/FXO 环回场景，并把证据写入 device_config["analog_line"]。

        params:
            scenario: fxs_inbound_answer / fxs_inbound_callee_hangup /
                      fxs_outbound_dial / caller_cancel / fxs_inbound_no_answer /
                      trunk_outbound / trunk_inbound / precheck / concurrent_talk / dtmf_probe
            port: 0..N-1（默认 0）
            talk_seconds / talk: 通话保持秒数
            audio: 是否采集 1kHz 音频证据（默认 True）
            host: 设备 IP（默认取 analog_rig.yaml）
        """
        from app.capabilities.analog_rig import build_rig
        from app.services.analog_loop.config import get_rig_config

        scenario, port_index, talk_seconds, audio, host, ports, extra_params = (
            _parse_analog_case_params(params, test_case)
        )
        config = device_config if device_config is not None else context.device_config
        if config is None:
            config = context.device_config = {}

        shared_rig = _setting_bool("analog_shared_rig", True)
        sharding = _setting_bool("analog_port_sharding", True)
        rig_cfg = get_rig_config()
        port_index = _resolve_effective_analog_port(
            scenario,
            port_index,
            params,
            ports,
            shared=shared_rig,
            sharding=sharding,
            rig_cfg=rig_cfg,
        )
        target_host = host or rig_cfg.device_host
        # 仅车道化场景接收 lane 参数；其余场景方法签名/行为保持兼容。
        lane = CURRENT_ANALOG_LANE.get()
        if scenario in {
            "call_forward", "tandem", "pri_in", "trunk_outbound", "ip_pri_out",
        }:
            extra_params["lane"] = int(lane) if lane is not None else 0
        device = None
        repos = getattr(context, "repos", None)
        if repos is not None:
            device_id = (config or {}).get("device_id")
            if device_id is not None:
                try:
                    device = await repos.device.get(int(device_id))
                except (TypeError, ValueError):
                    device = None
            if device is None:
                devices, _ = await repos.device.list(page=1, page_size=200)
                for candidate in devices:
                    text = " ".join(
                        str(getattr(candidate, attr, "") or "")
                        for attr in ("name", "ssh_ip", "ip")
                    )
                    if target_host in text:
                        device = candidate
                        break
        if device is None:
            raise RuntimeError(f"analog rig device not found: {target_host}")
        credentials = repos.device.decrypt_credentials(
            device, include_sip=False, include_web=True, include_ssh=True, include_db=True
        )
        # decrypt_credentials 只返回密码；web/ssh 用户名在设备记录上，补进运行凭据
        credentials.setdefault("web_user", getattr(device, "web_user", None))
        credentials.setdefault("ssh_user", getattr(device, "ssh_user", None))
        credentials.setdefault("ssh_port", getattr(device, "ssh_port", None))
        credentials.setdefault("host", target_host)
        if shared_rig:
            rig = await _get_or_create_shared_rig(target_host, credentials)
        else:
            rig = await build_rig(host=target_host, credentials=credentials)
        try:
            result = await rig.run_scenario(
                scenario,
                port_index,
                ports=ports,
                talk_seconds=talk_seconds,
                audio=audio,
                **extra_params,
            )
        finally:
            if not shared_rig:
                await rig.stop()

        evidence = result.as_dict()
        existing = config.get("analog_line")
        if existing is None:
            config["analog_line"] = [evidence]
        elif isinstance(existing, list):
            existing.append(evidence)
        else:
            config["analog_line"] = [existing, evidence]

        status = "BLOCKED" if result.blocked else ("PASS" if result.ok else "FAIL")
        await self._push_operation_log(
            context,
            f"模拟线路: {scenario} 端口 {port_index} → {status}",
        )
        if result.blocked:
            return
        if not result.ok:
            failed = [c.name for c in result.checks if not c.ok]
            raise RuntimeError(
                f"模拟线路场景 {scenario} 端口 {port_index} 失败: {failed or result.error}"
            )

    async def _builtin_expect(self, action, params, test_case, context, device_config=None):
        # 异常分支：将期望值存入用例级设备配置，供验证器使用
        device_config = device_config if device_config is not None else context.device_config
        if device_config is None:
            device_config = context.device_config = {}
        if "expected_status" in params:
            device_config["expected_status"] = params["expected_status"]
        if "expected_end_reason" in params:
            device_config["expected_end_reason"] = params["expected_end_reason"]
        if action == "expect_timeout":
            timeout_val = params.get("timeout", 30)
            max_wait = (test_case.timeout_sec or 30) // 2
            timeout_val = min(timeout_val, max(max_wait, 1))
            logger.info(f"Waiting {timeout_val}s for timeout scenario")
            await self._run_with_heartbeat(
                asyncio.sleep(timeout_val), context, test_case, "expect_timeout"
            )
