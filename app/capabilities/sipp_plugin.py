"""
SIPp 测试能力插件
封装 SIPp 场景执行功能
"""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.protocol.sipp_runner import SippRunner, SippScenario

logger = logging.getLogger(__name__)


class SippPlugin(BasePlugin):
    """
    SIPp 测试插件。
    封装 SIPp 场景执行、结果收集、实时状态更新功能。
    """

    def __init__(self):
        self._runner: Optional[SippRunner] = None
        self._active_scenarios: dict[str, SippScenario] = {}

    @property
    def name(self) -> str:
        return "SIPp"

    @property
    def description(self) -> str:
        return "SIPp 场景执行：运行 SIPp 测试场景并收集结果"

    @property
    def supported_domains(self) -> list[str]:
        return ["basic_call", "supplementary", "trunk"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "run_scenario",
            "run_capacity_load",
            "stop_scenario",
            "get_status",
            "list_scenarios",
        ]

    async def setup(self, **kwargs):
        """初始化 SIPp 运行器"""
        # 检查 SIPp 二进制文件
        sipp_binary = "/opt/sipp/sipp"  # 使用已知的 SIPp 二进制文件路径
        try:
            process = await asyncio.create_subprocess_exec(
                sipp_binary, "-v",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await process.communicate()
            # SIPp 的 -v 选项返回 99 表示版本信息
            if process.returncode == 0 or process.returncode == 99:
                logger.info("SIPp binary found and working")
            else:
                logger.warning("SIPp binary not working properly")
        except FileNotFoundError:
            logger.warning("SIPp binary not found in PATH")

        self._runner = SippRunner(sipp_binary=sipp_binary)
        logger.info("SippPlugin initialized")

    async def teardown(self):
        """清理资源"""
        if self._runner:
            await self._runner.stop_all()
            self._runner = None
        self._active_scenarios.clear()

    _HANDLERS: dict[str, str] = {
        "run_scenario": "_run_scenario",
        "run_capacity_load": "_run_capacity_load",
        "stop_scenario": "_stop_scenario",
        "get_status": "_get_status",
        "list_scenarios": "_list_scenarios",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}. Supported: {self.supported_actions}")
        return await getattr(self, method_name)(**kwargs)

    async def _run_scenario(
        self,
        scenario_id: str,
        scenario_file: str,
        target_ip: str,
        target_port: int = 5060,
        local_ip: Optional[str] = None,
        local_port: int = 0,
        timeout: int = 60,
        max_calls: int = 1,
        call_rate: int = 1,
        rate_period: int = 1000,
        extra_args: Optional[list] = None,
        **kwargs,
    ) -> dict:
        """执行 SIPp 场景"""
        if not self._runner:
            raise RuntimeError("SIPp runner not initialized")
        if extra_args:
            raise ValueError("extra_args is not supported")

        # 场景模板经变量替换后数值参数可能是字符串，统一收敛后再交给 SippRunner。
        try:
            target_port = int(target_port)
            local_port = int(local_port or 0)
            timeout = int(timeout)
            max_calls = int(max_calls)
            call_rate = int(call_rate)
            rate_period = int(rate_period)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"SIPp 数值参数非法: {exc}") from exc

        # 创建场景对象
        scenario = SippScenario(
            scenario_id=scenario_id,
            name=kwargs.get("name", scenario_id),
            scenario_file=scenario_file,
            description=kwargs.get("description", ""),
            parameters=kwargs.get("parameters", {}),
        )

        self._active_scenarios[scenario_id] = scenario

        try:
            # 执行场景
            result = await self._runner.run_scenario(
                scenario=scenario,
                target_ip=target_ip,
                target_port=target_port,
                local_ip=local_ip,
                local_port=local_port,
                timeout=timeout,
                max_calls=max_calls,
                call_rate=call_rate,
                rate_period=rate_period,
                extra_args=extra_args,
            )

            # 转换为字典
            return {
                "scenario_id": result.scenario_id,
                "success": result.success,
                "duration": result.duration,
                "calls_attempted": result.calls_attempted,
                "calls_completed": result.calls_completed,
                "calls_failed": result.calls_failed,
                "calls_timeout": result.calls_timeout,
                "success_rate": result.success_rate,
                "error_message": result.error_message,
                "log_file": result.log_file,
                "pcap_file": result.pcap_file,
                "response_codes": result.response_codes,
                "sip_tokens": result.sip_tokens,
                "final_status": result.final_status,
                "sip_messages": result.sip_messages,
                "sip_messages_truncated": result.sip_messages_truncated,
            }

        finally:
            self._active_scenarios.pop(scenario_id, None)

    async def _run_capacity_load(
        self,
        codec: str = "g711a",
        ncalls: Any = 100,
        concurrency: Any = 50,
        rate: Any = 50,
        talk_seconds: Any = 10,
        **kwargs,
    ) -> dict:
        """执行 PBX 注册中继容量负载（复用 sipp-repo S3 权威链路）。

        该动作不重写 SIPp XML，而是调用 ``scripts/capacity_sipp_load.py``，
        后者封装 ``/opt/sipp-repo/bin/pbx_relay_test.sh`` 并输出结构化 metrics。
        """
        if not self._runner:
            raise RuntimeError("SIPp runner not initialized")

        root = Path(__file__).resolve().parents[2]
        script = root / "scripts" / "capacity_sipp_load.py"
        key = Path(
            os.getenv("IPPBX_CAPACITY_SIPP_KEY", str(root / "data" / "keys" / "capacity_sipp"))
        ).expanduser()
        raw_dir = root / "data" / "logs" / "capacity"
        try:
            raw_dir.mkdir(parents=True, exist_ok=True)
            if not os.access(raw_dir, os.W_OK):
                raw_dir = Path("/tmp")
        except OSError:
            raw_dir = Path("/tmp")
        raw_path = raw_dir / f"{codec}_{int(ncalls)}_{int(time.time())}.log"
        cmd = [
            sys.executable, str(script),
            "--codec", str(codec),
            "--ncalls", str(int(ncalls)),
            "--concurrency", str(int(concurrency)),
            "--rate", str(int(rate)),
            "--talk", str(int(talk_seconds)),
            "--raw-out", str(raw_path),
        ]
        if key.is_file():
            cmd.extend(["--key", str(key)])

        env = os.environ.copy()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=3600)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError("capacity load 执行超时（3600s）")

        text = stdout.decode("utf-8", "ignore")
        data: dict[str, Any] | None = None
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not (line.startswith("{") and line.endswith("}")):
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            break
        if data is None:
            err = stderr.decode("utf-8", "ignore")[-800:]
            raise RuntimeError(f"capacity load 未返回 JSON metrics: {err}")

        data.setdefault("status", "passed" if data.get("success") else "failed")
        data["success"] = bool(data.get("success"))
        data["raw_log"] = str(raw_path)
        metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        if not data["success"]:
            data.setdefault(
                "message",
                "capacity load {verdict}: completed {completed}/{attempted}, failed {failed}".format(
                    verdict=metrics.get("verdict"),
                    completed=metrics.get("completed"),
                    attempted=metrics.get("attempted"),
                    failed=metrics.get("failed"),
                ),
            )
        return data

    async def _stop_scenario(self, scenario_id: str, **kwargs) -> dict:
        """停止正在执行的场景"""
        if not self._runner:
            raise RuntimeError("SIPp runner not initialized")

        success = await self._runner.stop_scenario(scenario_id)
        return {
            "scenario_id": scenario_id,
            "success": success,
            "message": "Scenario stopped" if success else "Scenario not found or already stopped",
        }

    async def _get_status(self, scenario_id: str, **kwargs) -> dict:
        """获取场景状态"""
        if not self._runner:
            raise RuntimeError("SIPp runner not initialized")

        active_scenarios = self._runner.list_active_scenarios()
        is_running = scenario_id in active_scenarios

        return {
            "scenario_id": scenario_id,
            "is_running": is_running,
            "active_scenarios": active_scenarios,
        }

    async def _list_scenarios(self, **kwargs) -> dict:
        """列出所有活跃场景"""
        if not self._runner:
            raise RuntimeError("SIPp runner not initialized")

        active_scenarios = self._runner.list_active_scenarios()
        return {
            "active_scenarios": active_scenarios,
            "count": len(active_scenarios),
        }
