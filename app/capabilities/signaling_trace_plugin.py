"""
信令跟踪能力插件
调用底层抓包或 IPPBX API 获取信令跟踪数据
"""

import asyncio
import json
import logging
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.core.errors import DependencyUnavailableError, InvalidInputError, NotFoundError

logger = logging.getLogger(__name__)

_PCAP_MAGICS = {
    b"\xd4\xc3\xb2\xa1",  # little-endian microseconds
    b"\xa1\xb2\xc3\xd4",  # big-endian microseconds
    b"\x4d\x3c\xb2\xa1",  # little-endian nanoseconds
    b"\xa1\xb2\x3c\x4d",  # big-endian nanoseconds
    b"\xa1\xb2\xcd\x34",  # modified pcap
}
_PCAPNG_MAGIC = b"\x0a\xd0\xd0\x0a"
_DEFAULT_CAPTURE_KEY = "__default__"


@dataclass
class _CapturePartition:
    """按 case_id/capture_id 隔离的抓包状态（process/pcap/traces）。"""

    process: Optional[subprocess.Popen] = None
    pcap_file: Optional[str] = None
    capture_files: list[str] = field(default_factory=list)
    traces: list[dict] = field(default_factory=list)


class SignalingTracePlugin(BasePlugin):
    """
    信令跟踪插件。
    调用 tcpdump/tshark 抓包或 IPPBX API 获取信令数据。
    解析并保存到数据库。
    """

    def __init__(self):
        self._captures: dict[str, _CapturePartition] = {}
        self._pcap_dir = "data/pcap"

    # ---- 向后兼容的单抓包属性（默认分区） ----

    def _partition(self, key: str) -> _CapturePartition:
        key = str(key)
        state = self._captures.get(key)
        if state is None:
            state = _CapturePartition()
            self._captures[key] = state
        return state

    def _default_partition(self) -> _CapturePartition:
        return self._partition(_DEFAULT_CAPTURE_KEY)

    @property
    def _process(self) -> Optional[subprocess.Popen]:
        state = self._captures.get(_DEFAULT_CAPTURE_KEY)
        return state.process if state is not None else None

    @_process.setter
    def _process(self, value: Optional[subprocess.Popen]) -> None:
        self._default_partition().process = value

    @property
    def _traces(self) -> list[dict]:
        state = self._captures.get(_DEFAULT_CAPTURE_KEY)
        return state.traces if state is not None else self._default_partition().traces

    @_traces.setter
    def _traces(self, value: list[dict]) -> None:
        self._default_partition().traces = list(value)

    @property
    def _capture_files(self) -> list[str]:
        state = self._captures.get(_DEFAULT_CAPTURE_KEY)
        return (
            state.capture_files
            if state is not None
            else self._default_partition().capture_files
        )

    @_capture_files.setter
    def _capture_files(self, value: list[str]) -> None:
        self._default_partition().capture_files = list(value)

    @staticmethod
    def _capture_key_from_kwargs(kwargs: dict) -> str:
        for name in ("capture_id", "case_id"):
            value = kwargs.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return _DEFAULT_CAPTURE_KEY

    def _find_partition_for_file(self, source: Path) -> str:
        resolved = str(source)
        matches = [
            key
            for key, state in self._captures.items()
            if state.pcap_file == resolved or resolved in state.capture_files
        ]
        if not matches:
            return _DEFAULT_CAPTURE_KEY
        non_default = [key for key in matches if key != _DEFAULT_CAPTURE_KEY]
        return non_default[0] if non_default else matches[0]

    @property
    def name(self) -> str:
        return "SignalingTrace"

    @property
    def description(self) -> str:
        return "信令跟踪：SIP/SS7 抓包、解析、导出"

    @property
    def supported_domains(self) -> list[str]:
        return ["basic_call", "trunk"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "start_capture",
            "stop_capture",
            "get_traces",
            "parse_pcap",
            "export_pcap",
            "clear",
        ]

    async def setup(self, **kwargs):
        """初始化"""
        from app.config import get_settings

        settings = get_settings()
        self._pcap_dir = settings.pcap_dir
        self._pcap_root().mkdir(parents=True, exist_ok=True)

        logger.info("SignalingTracePlugin: Initialized")

    async def teardown(self):
        """清理资源（停止所有分区仍在运行的抓包进程）"""
        await self._stop_all_captures()
        logger.info("SignalingTracePlugin: Cleaned up")

    _HANDLERS: dict[str, str] = {
        "start_capture": "_start_capture",
        "stop_capture": "_stop_capture",
        "get_traces": "_get_traces",
        "parse_pcap": "_parse_pcap",
        "export_pcap": "_export_pcap",
        "clear": "_clear",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}")
        return await getattr(self, method_name)(**kwargs)

    def _pcap_root(self) -> Path:
        """返回已解析的抓包根目录。"""
        return Path(self._pcap_dir).expanduser().resolve()

    def _resolve_pcap_path(self, value: str | Path) -> Path:
        """将路径解析到 pcap_dir 内，拒绝绝对路径逃逸、../ 和符号链接逃逸。"""
        root = self._pcap_root()
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            raise InvalidInputError(
                "PCAP path must stay within the configured pcap_dir",
                details={"path": str(value)},
            )
        return resolved

    def _require_pcap_file(self, value: str | Path) -> Path:
        path = self._resolve_pcap_path(value)
        if not path.is_file():
            raise NotFoundError(
                f"PCAP file not found: {path}",
                details={"path": str(path)},
            )
        return path

    @staticmethod
    def _read_valid_pcap(path: Path) -> bytes:
        """读取真实 PCAP 字节，拒绝空文件、JSON 或其他伪装内容。"""
        try:
            content = path.read_bytes()
        except FileNotFoundError as exc:
            raise NotFoundError(
                f"PCAP file not found: {path}",
                details={"path": str(path)},
            ) from exc

        magic = content[:4]
        minimum_size = 28 if magic == _PCAPNG_MAGIC else 24
        if len(content) < minimum_size or magic not in _PCAP_MAGICS | {_PCAPNG_MAGIC}:
            raise InvalidInputError(
                "File does not contain valid PCAP bytes",
                details={"path": str(path)},
            )
        return content

    async def _start_capture(
        self,
        interface: str = "any",
        port: int = 5060,
        protocol: str = "sip",
        **kwargs,
    ) -> dict:
        """开始抓包（按 case_id/capture_id 分区隔离）"""
        self.validate_params("start_capture", {"interface": interface, "port": port}, [])
        capture_key = self._capture_key_from_kwargs(kwargs)
        state = self._partition(capture_key)
        if state.process is not None:
            await self._stop_capture_internal(capture_key)

        # 生成 pcap 文件名；微秒避免同一秒内多次抓包相互覆盖。
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        root = self._pcap_root()
        root.mkdir(parents=True, exist_ok=True)
        pcap_file = self._resolve_pcap_path(root / f"capture_{timestamp}.pcap")
        suffix = 1
        while pcap_file.exists():
            pcap_file = self._resolve_pcap_path(
                root / f"capture_{timestamp}_{suffix}.pcap"
            )
            suffix += 1

        # 构建 tcpdump 命令
        cmd = [
            "tcpdump",
            "-i", interface,
            "-w", str(pcap_file),
            "port", str(port),
            "-n",
        ]

        try:
            # 后台启动 tcpdump
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            logger.error("tcpdump is not installed")
            raise DependencyUnavailableError(
                "tcpdump is not installed",
                details={"dependency": "tcpdump"},
            ) from exc
        except Exception:
            logger.exception("Failed to start capture")
            raise

        state.process = process
        state.pcap_file = str(pcap_file)
        state.capture_files.append(str(pcap_file))
        logger.info(
            "SignalingTrace: Capture started on %s:%s (capture=%s)",
            interface, port, capture_key,
        )
        return {
            "status": "started",
            "interface": interface,
            "port": port,
            "pcap_file": str(pcap_file),
            "pid": process.pid,
        }

    async def _stop_capture(self, **kwargs) -> dict:
        """停止抓包（默认停止 kwargs 指定分区；无指定时停止默认分区）"""
        return await self._stop_capture_internal(self._capture_key_from_kwargs(kwargs))

    async def _stop_capture_internal(self, capture_key: str = _DEFAULT_CAPTURE_KEY) -> dict:
        """停止指定分区的抓包进程；等待放到线程避免阻塞事件循环。"""
        state = self._captures.get(str(capture_key))
        process = state.process if state is not None else None
        if process is not None:
            try:
                process.terminate()
                await asyncio.to_thread(process.wait, timeout=5)
                pid = process.pid
                state.process = None
                logger.info("SignalingTrace: Capture stopped (pid=%s)", pid)
                return {"status": "stopped", "pid": pid}
            except Exception as e:
                logger.error("Failed to stop capture: %s", e)
                state.process = None
                return {"status": "error", "error": str(e)}
        return {"status": "not_running"}

    async def _stop_all_captures(self) -> None:
        for capture_key in list(self._captures.keys()):
            state = self._captures.get(capture_key)
            if state is None or state.process is None:
                continue
            result = await self._stop_capture_internal(capture_key)
            if isinstance(result, dict) and result.get("status") == "error":
                logger.warning(
                    "SignalingTrace: Failed to stop capture %s: %s",
                    capture_key, result.get("error"),
                )

    async def _get_traces(self, **kwargs) -> list[dict]:
        """获取指定分区已捕获的信令（无指定时读默认分区）"""
        capture_key = self._capture_key_from_kwargs(kwargs)
        state = self._captures.get(capture_key)
        return state.traces if state is not None else []

    async def _parse_pcap(self, pcap_file: str, **kwargs) -> list[dict]:
        """解析 pcap 文件；只接受 tshark 实际输出的 JSON 数据。"""
        self.validate_params("parse_pcap", {"pcap_file": pcap_file}, ["pcap_file"])
        source = self._require_pcap_file(pcap_file)
        explicit_key = kwargs.get("capture_id") or kwargs.get("case_id")
        if explicit_key is not None and str(explicit_key).strip():
            capture_key = str(explicit_key).strip()
        else:
            capture_key = self._find_partition_for_file(source)
        trace_state = self._partition(capture_key)

        cmd = [
            "tshark",
            "-r", str(source),
            "-T", "json",
            "-Y", "sip",
        ]

        try:
            result = await asyncio.to_thread(
                subprocess.run, cmd, capture_output=True, text=True, timeout=30
            )
        except FileNotFoundError as exc:
            logger.error("tshark is not installed")
            raise DependencyUnavailableError(
                "tshark is not installed",
                details={"dependency": "tshark"},
            ) from exc

        if result.returncode != 0:
            detail = result.stderr.strip() or "no diagnostics"
            raise RuntimeError(f"tshark exited with code {result.returncode}: {detail}")

        stdout = result.stdout or ""
        if not stdout.strip():
            raise ValueError("tshark returned empty JSON output")
        try:
            packets = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise ValueError("tshark returned invalid JSON output") from exc
        if not isinstance(packets, list):
            raise ValueError("tshark output must be a JSON array")

        traces = []
        for packet in packets:
            trace = self._parse_tshark_packet(packet)
            if trace:
                traces.append(trace)
                trace_state.traces.append(trace)

        if not traces:
            logger.info("SignalingTrace: No SIP messages found in %s", source)
        else:
            logger.info(
                "SignalingTrace: Parsed %s SIP messages from %s", len(traces), source
            )
        return traces

    async def _export_pcap(
        self,
        output_file: Optional[str] = None,
        source_file: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        """导出真实 PCAP 字节；单个文件直接复制，多个已抓文件用 mergecap 合并。"""
        capture_key = self._capture_key_from_kwargs(kwargs)
        if source_file is not None:
            sources = [self._require_pcap_file(source_file)]
        else:
            state = self._captures.get(capture_key)
            capture_files = list(state.capture_files) if state is not None else []
            if not capture_files:
                raise NotFoundError("No PCAP capture files available for export")
            sources = [self._require_pcap_file(path) for path in capture_files]

        # 在调用外部工具前验证所有输入，确保不存在文件和伪装内容不会被导出。
        source_contents = [self._read_valid_pcap(path) for path in sources]

        if output_file:
            destination = self._resolve_pcap_path(output_file)
        else:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
            destination = self._resolve_pcap_path(
                self._pcap_root() / f"export_{timestamp}.pcap"
            )
        if destination.exists() and not destination.is_file():
            raise InvalidInputError("output_file must point to a regular file")
        destination.parent.mkdir(parents=True, exist_ok=True)

        if len(sources) == 1:
            content = source_contents[0]
            destination.write_bytes(content)
        else:
            content = self._merge_pcaps(sources, destination)

        logger.info("SignalingTrace: Exported %s bytes to %s", len(content), destination)
        return content

    def _merge_pcaps(self, sources: list[Path], destination: Path) -> bytes:
        cmd = [
            "mergecap",
            "-F", "pcap",
            "-w", str(destination),
            *(str(source) for source in sources),
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        except FileNotFoundError as exc:
            logger.error("mergecap is not installed")
            raise DependencyUnavailableError(
                "mergecap is not installed",
                details={"dependency": "mergecap"},
            ) from exc

        if result.returncode != 0:
            detail = result.stderr.strip() or "no diagnostics"
            raise RuntimeError(f"mergecap exited with code {result.returncode}: {detail}")
        return self._read_valid_pcap(destination)

    async def _clear(self, **kwargs) -> dict:
        """清空指定分区的信令记录（无指定时清默认分区）"""
        capture_key = self._capture_key_from_kwargs(kwargs)
        state = self._captures.get(capture_key)
        traces = state.traces if state is not None else []
        count = len(traces)
        traces.clear()
        logger.info("SignalingTrace: Cleared %s traces", count)
        return {"status": "cleared", "count": count}

    def _parse_tshark_packet(self, packet: dict) -> Optional[dict]:
        """解析 tshark JSON 输出；缺失字段保持为空，不生成模拟值。"""
        try:
            if not isinstance(packet, dict):
                return None
            layers = packet.get("_source", {}).get("layers", {})
            if not isinstance(layers, dict):
                return None
            sip = layers.get("sip", {})
            if not isinstance(sip, dict) or not sip:
                return None

            method = sip.get("sip.Method", sip.get("sip.Status-Code"))
            status_code = sip.get("sip.Status-Code")
            ip = layers.get("ip", {})
            transport = layers.get("tcp") or layers.get("udp") or {}
            frame = layers.get("frame", {})

            timestamp = None
            epoch = frame.get("frame.time_epoch")
            if epoch is not None:
                try:
                    timestamp = datetime.fromtimestamp(float(epoch), timezone.utc).isoformat()
                except (TypeError, ValueError, OverflowError, OSError):
                    logger.warning("Ignoring invalid tshark frame.time_epoch: %r", epoch)

            return {
                "protocol": "sip",
                "direction": "unknown",
                "source_ip": ip.get("ip.src"),
                "dest_ip": ip.get("ip.dst"),
                "source_port": transport.get("tcp.srcport", transport.get("udp.srcport")),
                "dest_port": transport.get("tcp.dstport", transport.get("udp.dstport")),
                "method": method,
                "status_code": int(status_code) if status_code else None,
                "raw_message": str(sip),
                "timestamp": timestamp,
            }
        except Exception:
            logger.exception("Failed to parse a tshark packet")
            return None
