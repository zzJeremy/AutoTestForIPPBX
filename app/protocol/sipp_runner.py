"""
SIPp 测试运行器
负责执行 SIPp 测试场景并收集结果
"""

import asyncio
import ipaddress
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

_PARAM_NAME_RE = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_-]*$")
_PARAM_VALUE_RE = re.compile(r"^[a-zA-Z0-9_./:=@][a-zA-Z0-9_./:=@-]*$")
_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SIP_LOG_TOKEN_RE = re.compile(
    r"^(?:(?P<method>INVITE|ACK|BYE|CANCEL|REGISTER|OPTIONS|INFO|PRACK|UPDATE|REFER|SUBSCRIBE|NOTIFY)"
    r"\s+\S+\s+SIP/2\.0|SIP/2\.0\s+(?P<code>\d{3}))\b",
    re.MULTILINE,
)
_SIPP_SEPARATOR_RE = re.compile(r"^-{10,}(?:\s+\d{4}-\d{2}-\d{2}T\S+)?\s*$")
_SIPP_MESSAGE_MARKER_RE = re.compile(
    r"^(?:Unexpected\s+)?(?:UDP|TCP|TLS|SCTP)\s+message\s+"
    r"(?P<direction>sent|received)(?:\s+\[\d+\]\s+bytes)?:\s*$",
    re.IGNORECASE,
)
_SIP_REQUEST_LINE_RE = re.compile(
    r"^(?P<method>[A-Z][A-Z0-9!#$%&'*+.^_`|~-]*)\s+(?P<request_uri>\S+)\s+SIP/2\.0$",
    re.IGNORECASE,
)
_SIP_STATUS_LINE_RE = re.compile(
    r"^SIP/2\.0\s+(?P<status_code>[1-6]\d{2})(?:\s+.*)?$",
    re.IGNORECASE,
)
_SIP_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_DEFAULT_SIP_MESSAGE_LIMIT = 2000
_SIP_MESSAGE_LIMIT_ENV = "IPPBX_SIPP_MAX_MESSAGES"
_SCENARIO_DIR_ENV = "IPPBX_SIPP_SCENARIO_DIR"


def _scenario_roots(settings=None) -> list[Path]:
    """Return the directories SIPp scenario files may be loaded from."""
    configured = os.getenv(_SCENARIO_DIR_ENV, "")
    roots = [
        Path(item.strip()).expanduser().resolve()
        for item in configured.split(",")
        if item.strip()
    ]
    if roots:
        return roots
    settings = settings or get_settings()
    roots = [(Path(settings.data_dir) / "scenarios").resolve()]
    repo_scenarios = Path(__file__).resolve().parents[2] / "test_scenarios"
    if repo_scenarios.is_dir():
        roots.append(repo_scenarios.resolve())
    return roots


def validate_scenario_id(scenario_id: str) -> str:
    """Validate the identifier used in SIPp log file names."""
    if not isinstance(scenario_id, str) or not scenario_id:
        raise ValueError("scenario_id is required")
    if scenario_id in (".", "..") or not _SAFE_IDENTIFIER_RE.fullmatch(scenario_id):
        raise ValueError("scenario_id contains invalid characters")
    return scenario_id


def resolve_scenario_path(scenario_file: str, settings=None) -> str:
    """Resolve a scenario file and enforce that it stays inside an allowed root."""
    if not isinstance(scenario_file, str) or not scenario_file.strip():
        raise ValueError("scenario_file is required")
    raw = scenario_file.strip()
    if "\x00" in raw:
        raise ValueError("scenario_file contains invalid characters")

    roots = _scenario_roots(settings)
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidates = [(root / candidate).resolve() for root in roots]
        candidate = next((item for item in candidates if item.is_file()), candidates[0])
    candidate = candidate.resolve()

    if not any(candidate == root or candidate.is_relative_to(root) for root in roots):
        raise ValueError("scenario_file must be within the allowed scenario directory")
    if not candidate.is_file():
        raise FileNotFoundError("Scenario file not found")
    return str(candidate)


def _validate_port(value: int, name: str, allow_zero: bool = False) -> int:
    return _validate_range(value, name, 0 if allow_zero else 1, 65535)


def _validate_range(value: int, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _validate_sip_message_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("sip_message_limit must be a positive integer")
    return value


def _validate_target_ip(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    host = value.strip()
    try:
        ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid IP address") from exc
    return host


def validate_sipp_request(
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
    settings=None,
) -> None:
    """Validate every externally supplied SIPp execution parameter."""
    validate_scenario_id(scenario_id)
    resolve_scenario_path(scenario_file, settings)
    _validate_target_ip(target_ip, "target_ip")
    _validate_port(target_port, "target_port")
    if local_ip is not None and local_ip != "":
        _validate_target_ip(local_ip, "local_ip")
    _validate_port(local_port, "local_port", allow_zero=True)
    _validate_range(timeout, "timeout", 1, 86400)
    _validate_range(max_calls, "max_calls", 1, 1_000_000)
    _validate_range(call_rate, "call_rate", 1, 100_000)
    _validate_range(rate_period, "rate_period", 1, 60000)
    if extra_args:
        raise ValueError("extra_args is not supported")


class SippScenario:
    """SIPp 测试场景"""

    def __init__(
        self,
        scenario_id: str,
        name: str,
        scenario_file: str,
        description: str = "",
        parameters: Optional[Dict[str, Any]] = None,
    ):
        self.scenario_id = scenario_id
        self.name = name
        self.scenario_file = scenario_file
        self.description = description
        self.parameters = parameters or {}


class SippResult:
    """SIPp 测试结果"""

    def __init__(
        self,
        scenario_id: str,
        success: bool,
        duration: float,
        calls_attempted: int = 0,
        calls_completed: int = 0,
        calls_failed: int = 0,
        calls_timeout: int = 0,
        error_message: Optional[str] = None,
        log_file: Optional[str] = None,
        pcap_file: Optional[str] = None,
        response_codes: Optional[list[str]] = None,
        sip_tokens: Optional[list[str]] = None,
        final_status: Optional[str] = None,
        sip_messages: Optional[list[Dict[str, Any]]] = None,
        sip_messages_truncated: bool = False,
    ):
        self.scenario_id = scenario_id
        self.success = success
        self.duration = duration
        self.calls_attempted = calls_attempted
        self.calls_completed = calls_completed
        self.calls_failed = calls_failed
        self.calls_timeout = calls_timeout
        self.error_message = error_message
        self.log_file = log_file
        self.pcap_file = pcap_file
        self.response_codes = list(response_codes or [])
        self.sip_tokens = list(sip_tokens or [])
        self.final_status = final_status
        self.sip_messages = list(sip_messages or [])
        self.sip_messages_truncated = sip_messages_truncated

    @property
    def success_rate(self) -> float:
        """成功率"""
        if self.calls_attempted == 0:
            return 0.0
        return self.calls_completed / self.calls_attempted * 100


class SippRunner:
    """
    SIPp 测试运行器。
    负责执行 SIPp 测试场景并收集结果。

    使用方式:
        runner = SippRunner()
        result = await runner.run_scenario(scenario, target_ip="198.51.100.1")
    """

    def __init__(
        self,
        sipp_binary: str = "/opt/sipp/sipp",
        sip_message_limit: Optional[int] = None,
    ):
        if sip_message_limit is None:
            configured = os.getenv(_SIP_MESSAGE_LIMIT_ENV, "").strip()
            try:
                sip_message_limit = int(configured) if configured else _DEFAULT_SIP_MESSAGE_LIMIT
                _validate_sip_message_limit(sip_message_limit)
            except ValueError:
                logger.warning(
                    "Invalid %s=%r; using default %d",
                    _SIP_MESSAGE_LIMIT_ENV,
                    configured,
                    _DEFAULT_SIP_MESSAGE_LIMIT,
                )
                sip_message_limit = _DEFAULT_SIP_MESSAGE_LIMIT
        self.sipp_binary = sipp_binary
        self.sip_message_limit = _validate_sip_message_limit(sip_message_limit)
        self.settings = get_settings()
        self._active_processes: Dict[str, asyncio.subprocess.Process] = {}

    async def run_scenario(
        self,
        scenario: SippScenario,
        target_ip: str,
        target_port: int = 5060,
        local_ip: Optional[str] = None,
        local_port: int = 0,
        timeout: int = 60,
        max_calls: int = 1,
        call_rate: int = 1,
        rate_period: int = 1000,
        extra_args: Optional[list] = None,
    ) -> SippResult:
        """
        执行 SIPp 测试场景

        Args:
            scenario: SIPp 测试场景
            target_ip: 目标 IP 地址
            target_port: 目标端口
            local_ip: 本地 IP 地址
            local_port: 本地端口
            timeout: 超时时间(秒)
            max_calls: 最大呼叫数
            call_rate: 呼叫速率
            rate_period: 速率周期(毫秒)
            extra_args: 已禁用，传入非空值会报错

        Returns:
            SippResult 对象
        """
        start_time = datetime.now(timezone.utc)
        scenario_id = scenario.scenario_id

        logger.info(f"Starting SIPp scenario: {scenario_id} ({scenario.name})")
        logger.info(f"Target: {target_ip}:{target_port}")

        # 准备日志目录
        log_dir = Path(self.settings.data_dir) / "sipp_logs"
        log_dir.mkdir(parents=True, exist_ok=True)

        # 构建 SIPp 命令
        cmd = self._build_command(
            scenario=scenario,
            target_ip=target_ip,
            target_port=target_port,
            local_ip=local_ip,
            local_port=local_port,
            timeout=timeout,
            max_calls=max_calls,
            call_rate=call_rate,
            rate_period=rate_period,
            log_dir=str(log_dir),
            extra_args=extra_args,
        )

        logger.info(f"SIPp command: {' '.join(cmd)}")

        try:
            # 执行 SIPp
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            self._active_processes[scenario_id] = process

            # 等待执行完成
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=timeout + 10,  # 额外 10 秒缓冲
            )
            self._active_processes.pop(scenario_id, None)

            # 解析结果
            duration = (datetime.now(timezone.utc) - start_time).total_seconds()
            result = self._parse_result(
                scenario_id=scenario_id,
                return_code=process.returncode,
                stdout=stdout.decode("utf-8", errors="ignore"),
                stderr=stderr.decode("utf-8", errors="ignore"),
                duration=duration,
                log_dir=str(log_dir),
            )

            logger.info(
                f"SIPp scenario {scenario_id} completed: "
                f"success={result.success}, "
                f"calls={result.calls_completed}/{result.calls_attempted}, "
                f"duration={result.duration:.2f}s"
            )

            return result

        except asyncio.TimeoutError:
            logger.error(f"SIPp scenario {scenario_id} timed out after {timeout}s")
            # 终止进程
            if scenario_id in self._active_processes:
                process = self._active_processes[scenario_id]
                try:
                    process.terminate()
                    await asyncio.sleep(1)
                    if process.returncode is None:
                        process.kill()
                except Exception:
                    pass
                del self._active_processes[scenario_id]

            duration = (datetime.now(timezone.utc) - start_time).total_seconds()
            return SippResult(
                scenario_id=scenario_id,
                success=False,
                duration=duration,
                error_message=f"Timeout after {timeout}s",
            )

        except Exception as e:
            self._active_processes.pop(scenario_id, None)
            logger.error(f"SIPp scenario {scenario_id} failed: {e}")
            duration = (datetime.now(timezone.utc) - start_time).total_seconds()
            return SippResult(
                scenario_id=scenario_id,
                success=False,
                duration=duration,
                error_message=str(e),
            )

    def _build_command(
        self,
        scenario: SippScenario,
        target_ip: str,
        target_port: int,
        local_ip: Optional[str],
        local_port: int,
        timeout: int,
        max_calls: int,
        call_rate: int,
        rate_period: int,
        log_dir: str,
        extra_args: Optional[list] = None,
    ) -> list:
        """构建 SIPp 命令"""
        validate_sipp_request(
            scenario_id=scenario.scenario_id,
            scenario_file=scenario.scenario_file,
            target_ip=target_ip,
            target_port=target_port,
            local_ip=local_ip,
            local_port=local_port,
            timeout=timeout,
            max_calls=max_calls,
            call_rate=call_rate,
            rate_period=rate_period,
            extra_args=extra_args,
            settings=self.settings,
        )

        cmd = [self.sipp_binary]

        # 目标地址
        cmd.append(f"{target_ip}:{target_port}")

        # 场景文件（已校验位于允许目录内）
        scenario_file = resolve_scenario_path(scenario.scenario_file, self.settings)

        cmd.extend(["-sf", scenario_file])

        # 本地地址
        if local_ip:
            if local_port > 0:
                cmd.extend(["-i", local_ip, "-p", str(local_port)])
            else:
                cmd.extend(["-i", local_ip])

        # 呼叫参数
        cmd.extend(["-m", str(max_calls)])
        cmd.extend(["-r", str(call_rate)])
        cmd.extend(["-rp", str(rate_period)])

        # 超时
        cmd.extend(["-timeout", str(timeout)])

        # 日志文件
        log_file = os.path.join(log_dir, f"{scenario.scenario_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        cmd.extend(["-trace_msg", "-message_file", f"{log_file}_messages.log"])
        cmd.extend(["-trace_screen", "-screen_file", f"{log_file}_screen.log"])
        cmd.extend(["-trace_err", "-error_file", f"{log_file}_errors.log"])

        # 统计输出
        cmd.extend(["-trace_stat", "-stf", f"{log_file}_stats.csv"])

        # 先统一校验所有参数，再构造命令行或注入文件，避免把未校验内容写盘。
        validated_params: dict[str, str] = {}
        for key, value in scenario.parameters.items():
            if not _PARAM_NAME_RE.fullmatch(str(key)):
                raise ValueError(f"Invalid parameter name: {key}")
            str_value = str(value)
            if not _PARAM_VALUE_RE.fullmatch(str_value):
                raise ValueError(f"Invalid parameter value for {key}: {str_value}")
            validated_params[str(key)] = str_value

        # XML 中的 [field0]/[field1] 只能通过 SIPp 注入文件提供。
        # 值白名单已排除逗号/分号/换行，因此可安全生成单行 CSV。
        field_keys = sorted(
            (key for key in validated_params if re.fullmatch(r"field\d+", key)),
            key=lambda key: int(key[5:]),
        )
        if field_keys:
            indices = [int(key[5:]) for key in field_keys]
            if indices != list(range(len(field_keys))):
                raise ValueError("SIPp field parameters must be contiguous starting from field0")
            injection_path = Path(log_dir) / (
                f"{scenario.scenario_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_injection.csv"
            )
            injection_path.write_text(
                "SEQUENTIAL;" + ";".join(field_keys) + "\n"
                + ";".join(validated_params[key] for key in field_keys) + "\n",
                encoding="utf-8",
            )
            cmd.extend(["-inf", str(injection_path)])

        for key, str_value in validated_params.items():
            if key in field_keys:
                continue
            if key == "auth_username":
                cmd.extend(["-au", str_value])
                continue
            if key == "auth_password":
                cmd.extend(["-ap", str_value])
                continue
            if key == "expect_failure":
                # 仅平台判定用，不传给 SIPp。
                continue
            # 普通泛型参数使用 SIPp 的 `-key <name> <value>`。
            cmd.extend(["-key", key, str_value])

        return cmd

    def _parse_result(
        self,
        scenario_id: str,
        return_code: int,
        stdout: str,
        stderr: str,
        duration: float,
        log_dir: str,
    ) -> SippResult:
        """解析 SIPp 执行结果"""
        # SIPp 返回码:
        # 0: 所有呼叫成功
        # 1: 至少一个呼叫失败
        # 2: 超时
        # 97: 退出信号
        # 99: 错误

        success = return_code == 0
        error_message = None

        if return_code == 1:
            error_message = "At least one call failed"
        elif return_code == 2:
            error_message = "Timeout"
        elif return_code == 97:
            error_message = "Exit signal received"
        elif return_code == 99:
            error_message = "Error"
        elif return_code != 0:
            error_message = f"Unknown return code: {return_code}"

        # 解析统计信息
        calls_attempted, calls_completed, calls_failed, calls_timeout = self._parse_statistics(
            scenario_id, log_dir
        )

        # 查找本次最新的日志文件，避免同 scenario_id 多次运行串用旧响应码。
        files = sorted(
            Path(log_dir).glob(f"{scenario_id}_*"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        log_file = next(
            (str(path) for path in files if path.name.endswith("_messages.log")),
            None,
        )
        pcap_file = next(
            (str(path) for path in files if path.name.endswith(".pcap")),
            None,
        )

        sip_tokens = self._parse_sip_tokens(log_file)
        final_status = next(
            (token for token in reversed(sip_tokens) if re.fullmatch(r"[1-6]\d{2}", token)),
            None,
        )
        sip_messages, sip_messages_truncated = self._parse_sip_messages(
            log_file,
            max_messages=self.sip_message_limit,
        )
        return SippResult(
            scenario_id=scenario_id,
            success=success,
            duration=duration,
            calls_attempted=calls_attempted,
            calls_completed=calls_completed,
            calls_failed=calls_failed,
            calls_timeout=calls_timeout,
            error_message=error_message,
            log_file=log_file,
            pcap_file=pcap_file,
            response_codes=self._parse_response_codes(log_file),
            sip_tokens=sip_tokens,
            final_status=final_status,
            sip_messages=sip_messages,
            sip_messages_truncated=sip_messages_truncated,
        )

    @staticmethod
    def _read_log(log_file: Optional[str]) -> Optional[str]:
        """读取 SIPp messages.log；缺失或不可读时返回 None 并记录 warning。"""
        if not log_file:
            return None
        try:
            return Path(log_file).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.warning("Failed to read SIPp message log %s: %s", log_file, exc)
            return None

    @staticmethod
    def _parse_response_codes(log_file: Optional[str]) -> list[str]:
        """从 SIPp messages.log 提取实际收到的 SIP 状态码（保序去重）。"""
        content = SippRunner._read_log(log_file)
        if content is None:
            return []
        codes = re.findall(r"^SIP/2\.0\s+(\d{3})\b", content, flags=re.MULTILINE)
        return list(dict.fromkeys(codes))

    @staticmethod
    def _parse_sip_tokens(log_file: Optional[str]) -> list[str]:
        """从 messages.log 提取有序 SIP 方法与状态码，供 require_sequence 判定。"""
        content = SippRunner._read_log(log_file)
        if content is None:
            return []
        tokens: list[str] = []
        for match in _SIP_LOG_TOKEN_RE.finditer(content):
            tokens.append(match.group("method") or match.group("code"))
        return tokens

    @staticmethod
    def _header_value(headers: Dict[str, str], name: str) -> str:
        """按 SIP 头域不区分大小写的规则取值。"""
        expected = name.lower()
        return next((value for key, value in headers.items() if key.lower() == expected), "")

    @staticmethod
    def _parse_sip_message_section(
        direction: str,
        lines: list[str],
    ) -> Optional[Dict[str, Any]]:
        """解析一个已隔离的 SIPp 报文段；起始行或头域分隔符缺失时跳过。"""
        start = 0
        while start < len(lines) and not lines[start].strip():
            start += 1
        if start >= len(lines):
            return None

        start_line = lines[start].strip()
        request = _SIP_REQUEST_LINE_RE.fullmatch(start_line)
        response = _SIP_STATUS_LINE_RE.fullmatch(start_line)
        if not request and not response:
            return None

        headers: Dict[str, str] = {}
        header_names: Dict[str, str] = {}
        last_header_key: Optional[str] = None
        body_start: Optional[int] = None
        index = start + 1
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                body_start = index + 1
                break
            if line.startswith((" ", "\t")):
                if last_header_key is not None:
                    headers[last_header_key] = (
                        f"{headers[last_header_key]} {line.strip()}".strip()
                    )
                else:
                    logger.debug("Skipping SIP header continuation without a preceding header")
                index += 1
                continue

            name, separator, value = line.partition(":")
            name = name.strip()
            if not separator or not _SIP_HEADER_NAME_RE.fullmatch(name):
                last_header_key = None
                logger.debug("Skipping malformed SIP header line in structured message")
                index += 1
                continue

            normalized_name = name.lower()
            if normalized_name in header_names:
                last_header_key = header_names[normalized_name]
                existing = headers[last_header_key]
                headers[last_header_key] = f"{existing}, {value.strip()}" if existing else value.strip()
            else:
                last_header_key = name
                header_names[normalized_name] = name
                headers[name] = value.strip()
            index += 1

        if body_start is None:
            logger.debug("Skipping SIP message section without a header/body separator")
            return None

        body_lines = lines[body_start:]
        # SIPp 在每条报文后额外写一个空行；仅移除该日志分隔，保留正文自身的空行。
        if body_lines and body_lines[-1] == "":
            body_lines = body_lines[:-1]

        return {
            "direction": direction,
            "method": request.group("method").upper() if request else None,
            "status_code": int(response.group("status_code")) if response else None,
            "call_id": SippRunner._header_value(headers, "Call-ID"),
            "cseq": SippRunner._header_value(headers, "CSeq"),
            "request_uri": request.group("request_uri") if request else "",
            "headers": headers,
            "body": "\n".join(body_lines),
        }

    @staticmethod
    def _parse_sip_messages(
        log_file: Optional[str],
        max_messages: int = _DEFAULT_SIP_MESSAGE_LIMIT,
    ) -> tuple[list[Dict[str, Any]], bool]:
        """流式解析 messages.log，返回 ``(消息列表, 是否因上限截断)``。

        只解析带 sent/received 标记的 SIPp 报文段（包括 Unexpected received），
        无法解析的段落跳过并记录 debug。达到上限后遇到下一条有效报文即停止读文件。
        """
        _validate_sip_message_limit(max_messages)
        if not log_file:
            return [], False

        messages: list[Dict[str, Any]] = []
        direction: Optional[str] = None
        section_lines: list[str] = []
        section_start_line = 0

        def flush_section() -> Optional[Dict[str, Any]]:
            nonlocal direction, section_lines
            if direction is None:
                return None
            message = SippRunner._parse_sip_message_section(direction, section_lines)
            if message is None and any(line.strip() for line in section_lines):
                logger.debug(
                    "Skipping unparsable SIPp message section in %s at line %d",
                    log_file,
                    section_start_line,
                )
            direction = None
            section_lines = []
            return message

        def collect(message: Optional[Dict[str, Any]]) -> bool:
            if message is None:
                return False
            if len(messages) >= max_messages:
                return True
            messages.append(message)
            return False

        try:
            with Path(log_file).open("r", encoding="utf-8", errors="replace") as stream:
                for line_number, raw_line in enumerate(stream, start=1):
                    line = raw_line.rstrip("\r\n")
                    if _SIPP_SEPARATOR_RE.fullmatch(line):
                        if collect(flush_section()):
                            return messages, True
                        continue

                    marker = _SIPP_MESSAGE_MARKER_RE.fullmatch(line)
                    if marker:
                        if collect(flush_section()):
                            return messages, True
                        direction = marker.group("direction").lower()
                        section_start_line = line_number
                        section_lines = []
                        continue

                    if direction is not None:
                        section_lines.append(line)

            if collect(flush_section()):
                return messages, True
        except OSError as exc:
            logger.warning("Failed to read SIPp message log %s: %s", log_file, exc)
            return [], False

        return messages, False

    def _parse_statistics(
        self,
        scenario_id: str,
        log_dir: str,
    ) -> tuple:
        """解析 SIPp 统计信息"""
        stats_files = sorted(
            Path(log_dir).glob(f"{scenario_id}_*_stats.csv"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        stats_file = str(stats_files[0]) if stats_files else None

        if not stats_file or not os.path.exists(stats_file):
            return 0, 0, 0, 0

        try:
            with open(stats_file, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()

            if len(lines) < 2:
                return 0, 0, 0, 0

            headers = [item.strip() for item in lines[0].strip().split(";")]
            required = (
                "OutgoingCall(C)",
                "SuccessfulCall(C)",
                "FailedCall(C)",
                "FailedTimeoutOnRecv(C)",
                "FailedTimeoutOnSend(C)",
            )
            missing = [name for name in required if name not in headers]
            if missing:
                logger.warning("SIPp statistics CSV missing columns: %s", missing)
                return 0, 0, 0, 0

            index = {name: headers.index(name) for name in required}
            for line in reversed(lines[1:]):
                fields = line.strip().split(";")
                try:
                    attempted = int(fields[index["OutgoingCall(C)"]])
                    completed = int(fields[index["SuccessfulCall(C)"]])
                    failed = int(fields[index["FailedCall(C)"]])
                    timed_out = int(fields[index["FailedTimeoutOnRecv(C)"]]) + int(
                        fields[index["FailedTimeoutOnSend(C)"]]
                    )
                except (ValueError, IndexError):
                    continue
                return attempted, completed, failed, timed_out

        except OSError as e:
            logger.warning("Failed to read statistics file %s: %s", stats_file, e)

        return 0, 0, 0, 0

    async def stop_scenario(self, scenario_id: str) -> bool:
        """停止正在执行的场景"""
        if scenario_id in self._active_processes:
            process = self._active_processes[scenario_id]
            try:
                process.terminate()
                await asyncio.sleep(1)
                if process.returncode is None:
                    process.kill()
                del self._active_processes[scenario_id]
                logger.info(f"Stopped SIPp scenario: {scenario_id}")
                return True
            except Exception as e:
                logger.error(f"Failed to stop scenario {scenario_id}: {e}")
                return False
        return False

    async def stop_all(self) -> None:
        """停止所有正在执行的场景"""
        for scenario_id in list(self._active_processes.keys()):
            await self.stop_scenario(scenario_id)

    def list_active_scenarios(self) -> list:
        """列出正在执行的场景"""
        return list(self._active_processes.keys())
