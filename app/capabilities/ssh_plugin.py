"""
SSH 远程命令能力插件
执行远程命令、查询告警状态
"""

import asyncio
import logging
import re
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.capabilities.ssh_parsers import parse_ntpq_peers, parse_ping_stats

logger = logging.getLogger(__name__)

# 命令安全校验：正则预编译（execute 热路径，避免每次请求重复 compile）
_DANGEROUS_COMMAND_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r'rm\s+-rf',  # 删除命令
        r'chmod\s+777',  # 权限修改
        r'wget\s+',  # 下载命令
        r'curl\s+',  # 下载命令
        r'python\s+-c',  # Python 代码执行
        r'perl\s+-e',  # Perl 代码执行
        r'sh\s+-c',  # Shell 代码执行
        r'bash\s+-c',  # Bash 代码执行
    )
)
_MAX_COMMAND_LENGTH = 1024


class SshPlugin(BasePlugin):
    """
    SSH 远程命令插件。
    通过 SSH 连接执行远程命令，用于 IPPBX 设备管理。
    """

    def __init__(self):
        self._connections: dict[str, Any] = {}  # host -> connection

    @property
    def name(self) -> str:
        return "SshPlugin"

    @property
    def description(self) -> str:
        return "SSH 远程命令：执行远程命令、查询告警状态、设备管理"

    @property
    def supported_domains(self) -> list[str]:
        return ["alarm", "device_mgmt", "security", "system_tools"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "execute",
            "check_alarm",
            "check_link_status",
            "check_system_status",
            "inject_alarm",
            "clear_alarm",
            # F901/F902 系统工具
            "check_ntp",
            "check_ping",
            # Sprint H-C: F410 抓包 / F411 自动备份
            "capture_packets",
            "configure_auto_backup",
            "verify_backup_exists",
        ]

    async def setup(self, **kwargs):
        """初始化 SSH 插件"""
        logger.info("SshPlugin: Initialized")

    async def teardown(self):
        """清理 SSH 连接"""
        for host, conn in self._connections.items():
            try:
                if hasattr(conn, 'close'):
                    conn.close()
            except Exception:
                pass
        self._connections.clear()
        logger.info("SshPlugin: Cleaned up")

    # 动作 → 处理方法名（M12：类级 dispatch 表，原先每次 execute 现建字典）
    _HANDLERS: dict[str, str] = {
        "execute": "_execute_command",
        "check_alarm": "_check_alarm",
        "check_link_status": "_check_link_status",
        "check_system_status": "_check_system_status",
        "inject_alarm": "_inject_alarm",
        "clear_alarm": "_clear_alarm",
        "check_ntp": "_check_ntp",
        "check_ping": "_check_ping",
        # Sprint H-C
        "capture_packets": "_capture_packets",
        "configure_auto_backup": "_configure_auto_backup",
        "verify_backup_exists": "_verify_backup_exists",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}")

        return await getattr(self, method_name)(**kwargs)

    async def _get_connection(self, host: str, username: str, password: str, port: int = 22):
        """获取或创建 SSH 连接"""
        conn_key = f"{username}@{host}:{port}"

        if conn_key in self._connections:
            return self._connections[conn_key]

        try:
            import os

            import asyncssh

            from app.config import get_settings

            settings = get_settings()
            known_hosts_file = settings.ssh_known_hosts_file
            strict_checking = settings.ssh_strict_host_key_checking

            # H-D-6 / SEC-005 修复：默认启用主机密钥验证，防止 MITM 攻击
            connect_kwargs = {
                "host": host,
                "port": port,
                "username": username,
                "password": password,
            }

            if strict_checking:
                # 严格模式：使用 known_hosts 文件验证
                if os.path.exists(known_hosts_file):
                    connect_kwargs["known_hosts"] = known_hosts_file
                else:
                    # 文件不存在：传空 tuple 让 asyncssh 拒绝所有未知主机（最安全）
                    logger.warning(
                        f"SshPlugin: known_hosts file not found at {known_hosts_file}; "
                        f"all unknown hosts will be rejected"
                    )
                    connect_kwargs["known_hosts"] = ()
            else:
                # 非严格模式：关闭主机密钥校验（等同 AutoAddPolicy），记录警告
                logger.warning(
                    f"SshPlugin: strict_host_key_checking=False for {conn_key}; "
                    f"host key verification disabled — MITM protection reduced"
                )
                connect_kwargs["known_hosts"] = None

            conn = await asyncssh.connect(**connect_kwargs)
            self._connections[conn_key] = conn
            logger.info(f"SshPlugin: Connected to {conn_key}")
            return conn
        except ImportError:
            from app.config import get_settings

            if not getattr(get_settings(), "allow_mock_plugins", False):
                raise RuntimeError(
                    "asyncssh is not installed and mock plugins are disabled "
                    "(allow_mock_plugins=False). SSH operations require the real "
                    "asyncssh dependency; set IPPBX_ALLOW_MOCK_PLUGINS=true only "
                    "for local or unit-test usage."
                )
            logger.warning("asyncssh not installed, using mock mode")
            return None
        except Exception as e:
            logger.error(f"SshPlugin: Connection failed to {conn_key}: {e}")
            raise

    @staticmethod
    def _resolve_credentials(username: Optional[str], password: Optional[str]) -> tuple[str, str]:
        """SEC-013 修复：解析 SSH 凭据 — 不再使用硬编码默认值。

        优先级：
        1. 显式传入的 username/password
        2. settings.ippbx_web_user / ippbx_web_password（与 Web 管理共享凭据）

        Raises:
            ValueError: 若凭据未配置
        """
        if username and password:
            return username, password
        # 兜底从 settings 读取（与 Web 管理凭据共享）
        from app.config import get_settings
        s = get_settings()
        u = username or s.ippbx_web_user
        p = password or s.ippbx_web_password
        if not u or not p:
            raise ValueError(
                "SSH credentials not configured: provide username/password explicitly "
                "or set IPPBX_IPPBX_WEB_USER / IPPBX_IPPBX_WEB_PASSWORD"
            )
        return u, p

    async def _execute_command(
        self,
        host: Optional[str] = None,
        command: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        env: Optional[dict[str, str]] = None,
        **kwargs,
    ) -> dict:
        """
        执行远程命令

        Args:
            host: 主机地址
            command: 要执行的命令
            username: 用户名（必填，或通过 settings 配置）
            password: 密码（必填，或通过 settings 配置）
            port: SSH 端口
            timeout: 超时时间(秒)
            env: 传给远端进程的环境变量（如 MYSQL_PWD），避免口令进入命令行
        """
        # 显式校验执行契约，避免 Python 函数缺参 TypeError；空命令不得进入
        # mock 或真实 SSH，否则会制造“命令已执行”的假证据。
        missing = []
        if host is None or str(host).strip() == "":
            missing.append("host")
        if not isinstance(command, str) or command.strip() == "":
            missing.append("command")
        if missing:
            raise ValueError(
                "SshPlugin.execute missing required params: "
                f"{', '.join(missing)}. 请使用 SSH: <command> 或 "
                "structured-v1 params.command 显式声明命令。"
            )

        # SEC-013 修复：不再有默认凭据；缺失即报错
        username, password = self._resolve_credentials(username, password)

        # 安全验证：防止命令注入
        if not self._validate_command(command):
            raise ValueError(f"Invalid command: {self._redact_command(command)}")

        conn = await self._get_connection(host, username, password, port)

        if conn is None:
            # Mock 模式
            logger.info(
                "SshPlugin: Mock execute '%s' on %s",
                self._redact_command(command), host,
            )
            return {
                "host": host,
                "command": command,
                "stdout": f"[MOCK] Command executed: {command}",
                "stderr": "",
                "exit_code": 0,
                "mock": True,
            }

        try:
            run_kwargs = {"env": env} if env else {}
            result = await asyncio.wait_for(
                conn.run(command, **run_kwargs),
                timeout=timeout,
            )

            return {
                "host": host,
                "command": command,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "exit_code": result.exit_status,
            }
        except asyncio.TimeoutError:
            raise TimeoutError(
                f"Command timed out after {timeout}s: "
                f"{self._redact_command(command)}"
            )

    async def _first_command_result(
        self,
        host: str,
        commands: list[str],
        username: Optional[str],
        password: Optional[str],
        **kwargs,
    ) -> Optional[dict]:
        """依次尝试候选只读命令，返回首个 exit_code==0 且非空 stdout 的结果。"""
        for cmd in commands:
            try:
                result = await self._execute_command(
                    host=host,
                    command=cmd,
                    username=username,
                    password=password,
                    **kwargs,
                )
                if result.get("exit_code") == 0 and result.get("stdout"):
                    return result
            except Exception:
                continue
        return None

    async def _check_alarm(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        alarm_type: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """
        查询告警状态

        Args:
            host: 主机地址
            alarm_type: 告警类型过滤 (LOS/RAI/AIS 等)
        """
        # 常见告警查询命令
        commands = [
            "show alarms",
            "show alarm active",
            "display alarm all",
        ]

        alarms: list[dict] = []
        result = await self._first_command_result(host, commands, username, password, **kwargs)
        if result is not None:
            # 解析告警输出
            alarms.extend(self._parse_alarm_output(result["stdout"]))

        # 过滤告警类型
        if alarm_type:
            alarms = [a for a in alarms if alarm_type.upper() in a.get("type", "").upper()]

        return {
            "host": host,
            "alarms": alarms,
            "total": len(alarms),
        }

    async def _check_link_status(
        self,
        host: str,
        interface: str = "",
        username: Optional[str] = None,
        password: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """
        检查链路状态

        Args:
            host: 主机地址
            interface: 接口名称
        """
        commands = [
            "show interface status",
            "show e1 status",
            "display interface brief",
        ]

        if interface:
            commands = [f"show interface {interface} status"] + commands

        result = await self._first_command_result(host, commands, username, password, **kwargs)
        if result is not None:
            # 解析接口状态
            status = self._parse_interface_status(result["stdout"], interface)
            return {
                "host": host,
                "interface": interface,
                "status": status,
                "raw_output": result["stdout"],
            }

        return {
            "host": host,
            "interface": interface,
            "status": "unknown",
            "error": "Failed to get interface status",
        }

    async def _check_system_status(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """检查系统状态"""
        commands = [
            "show version",
            "show system status",
            "display version",
        ]

        result = await self._first_command_result(host, commands, username, password, **kwargs)
        if result is not None:
            return {
                "host": host,
                "status": "online",
                "version_info": result["stdout"][:500],
            }

        return {
            "host": host,
            "status": "unknown",
            "error": "Failed to get system status",
        }

    async def _inject_alarm(
        self,
        host: str,
        alarm_type: str,
        interface: str = "",
        username: Optional[str] = None,
        password: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """
        注入告警（测试用）

        Args:
            host: 主机地址
            alarm_type: 告警类型 (LOS/RAI/AIS)
            interface: 接口名称
        """
        # 模拟告警注入命令
        commands = {
            "LOS": f"simulate alarm LOS interface {interface}",
            "RAI": f"simulate alarm RAI interface {interface}",
            "AIS": f"simulate alarm AIS interface {interface}",
        }

        cmd = commands.get(alarm_type.upper())
        if not cmd:
            cmd = f"simulate alarm {alarm_type} interface {interface}"

        result = await self._execute_command(
            host=host,
            command=cmd,
            username=username,
            password=password,
            **kwargs,
        )

        return {
            "host": host,
            "alarm_type": alarm_type,
            "interface": interface,
            "injected": result.get("exit_code") == 0,
            "result": result,
        }

    async def _clear_alarm(
        self,
        host: str,
        alarm_type: str = "",
        interface: str = "",
        username: Optional[str] = None,
        password: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """清除告警"""
        if alarm_type and interface:
            cmd = f"clear alarm {alarm_type} interface {interface}"
        elif alarm_type:
            cmd = f"clear alarm {alarm_type}"
        else:
            cmd = "clear alarm all"

        result = await self._execute_command(
            host=host,
            command=cmd,
            username=username,
            password=password,
            **kwargs,
        )

        return {
            "host": host,
            "alarm_type": alarm_type,
            "interface": interface,
            "cleared": result.get("exit_code") == 0,
            "result": result,
        }

    def _parse_alarm_output(self, output: str) -> list[dict]:
        """解析告警输出"""
        alarms = []
        lines = output.strip().split("\n")

        for line in lines:
            line = line.strip()
            if not line or "alarm" not in line.lower() and "告警" not in line:
                continue

            # 尝试提取告警信息
            alarm = {"raw": line}

            # 匹配告警类型
            for atype in ["LOS", "LOF", "RAI", "AIS", "CRC", "SLIP"]:
                if atype in line.upper():
                    alarm["type"] = atype
                    break

            # 匹配告警级别
            for level in ["critical", "major", "minor", "warning"]:
                if level in line.lower():
                    alarm["level"] = level
                    break

            # 匹配时间戳
            time_match = re.search(r'\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}', line)
            if time_match:
                alarm["timestamp"] = time_match.group()

            alarm.setdefault("type", "UNKNOWN")
            alarm.setdefault("level", "unknown")
            alarms.append(alarm)

        return alarms

    def _parse_interface_status(self, output: str, interface: str) -> dict:
        """解析接口状态"""
        lines = output.strip().split("\n")

        for line in lines:
            if interface and interface not in line:
                continue

            line_lower = line.lower()
            if "up" in line_lower or "active" in line_lower or "正常" in line:
                return {"state": "up", "raw": line.strip()}
            elif "down" in line_lower or "inactive" in line_lower or "异常" in line:
                return {"state": "down", "raw": line.strip()}

        return {"state": "unknown", "raw": output[:200]}

    @staticmethod
    def _redact_command(command: str) -> str:
        """脱敏命令中的口令（-pXXX / MYSQL_PWD=XXX / --password=XXX）。"""
        command = re.sub(r"(?i)(MYSQL_PWD=)(\S+)", r"\1***", command)
        command = re.sub(r"(?i)(--password(?:=|\s+))(\S+)", r"\1***", command)
        command = re.sub(r"(?i)(\bmysql\b[^\n]*?\s-p)(\S+)", r"\1***", command)
        return command

    def _validate_command(self, command: str) -> bool:
        """
        验证命令安全性，防止命令注入

        Args:
            command: 要验证的命令

        Returns:
            True if command is safe, False otherwise
        """
        # 禁止危险的 shell 元字符
        dangerous_chars = ['|', '&', ';', '$', '`', '>', '<', '!', '\n', '\r']
        for char in dangerous_chars:
            if char in command:
                logger.warning(
                    "SshPlugin: Dangerous character '%s' found in command: %s",
                    char, self._redact_command(command),
                )
                return False

        # 禁止常见的危险命令模式（正则已模块级预编译）
        for pattern in _DANGEROUS_COMMAND_PATTERNS:
            if pattern.search(command):
                logger.warning(
                    "SshPlugin: Dangerous command pattern '%s' found in command: %s",
                    pattern.pattern, self._redact_command(command),
                )
                return False

        # 验证命令长度
        if len(command) > _MAX_COMMAND_LENGTH:
            logger.warning(
                "SshPlugin: Command too long (%s chars): %s...",
                len(command), self._redact_command(command)[:100],
            )
            return False

        return True

    # ---- F901/F902 系统工具封装 ----

    async def _check_ntp(
        self,
        host: str,
        ntp_server: str = "",
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        **kwargs,
    ) -> dict:
        """F901: NTP 时间同步校验。

        通过 SSH 执行 ``ntpq -p`` 检查 NTP 同步状态，并解析输出判断：
        - 是否存在 reachable 的 NTP peer
        - 同步源是否为预期的 ntp_server（若指定）

        Args:
            host: IPPBX 主机地址
            ntp_server: 期望的 NTP 服务器地址（可选，用于校验同步源）
        """
        # ntpq -p 是只读查询命令，安全
        result = await self._execute_command(
            host=host,
            command="ntpq -p",
            username=username,
            password=password,
            port=port,
            timeout=timeout,
            **kwargs,
        )

        stdout: str = result.get("stdout", "") or ""
        exit_code = result.get("exit_code", -1)

        peers, synchronized_peer = parse_ntpq_peers(stdout)

        # 判定
        has_sync = bool(synchronized_peer)
        server_match = True
        if ntp_server and synchronized_peer:
            server_match = ntp_server in synchronized_peer

        passed = has_sync and server_match and exit_code == 0

        return {
            "host": host,
            "ntp_server": ntp_server,
            "exit_code": exit_code,
            "peers": peers,
            "synchronized_peer": synchronized_peer,
            "has_sync": has_sync,
            "server_match": server_match,
            "passed": passed,
            "status": "passed" if passed else "failed",
            "message": (
                f"NTP synced to {synchronized_peer}"
                if has_sync
                else "NTP not synchronized"
            ),
        }

    async def _check_ping(
        self,
        host: str,
        target: str,
        count: int = 4,
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        **kwargs,
    ) -> dict:
        """F902: Ping 网络连通性测试。

        通过 SSH 在 IPPBX 主机上执行 ping 命令，校验目标网络连通性。

        Args:
            host: IPPBX 主机地址（SSH 登录主机）
            target: 被 ping 的目标地址
            count: ping 次数（默认 4）
        """
        # 校验 target 为合法 IP/域名（防注入）
        if not re.match(r'^[A-Za-z0-9.\-]+$', target):
            raise ValueError(f"Invalid ping target: {target}")
        if not isinstance(count, int) or count < 1 or count > 20:
            raise ValueError(f"Invalid ping count: {count} (must be 1-20)")

        command = f"ping -c {count} {target}"
        result = await self._execute_command(
            host=host,
            command=command,
            username=username,
            password=password,
            port=port,
            timeout=timeout,
            **kwargs,
        )

        stdout: str = result.get("stdout", "") or ""
        exit_code = result.get("exit_code", -1)

        stats = parse_ping_stats(stdout)
        transmitted = stats.transmitted
        received = stats.received
        loss_percent = stats.loss_percent
        rtt_min, rtt_avg, rtt_max = stats.rtt_min, stats.rtt_avg, stats.rtt_max

        reachable = received > 0 and exit_code == 0

        return {
            "host": host,
            "target": target,
            "transmitted": transmitted,
            "received": received,
            "loss_percent": loss_percent,
            "rtt_min_ms": rtt_min,
            "rtt_avg_ms": rtt_avg,
            "rtt_max_ms": rtt_max,
            "reachable": reachable,
            "exit_code": exit_code,
            "passed": reachable,
            "status": "passed" if reachable else "failed",
            "message": (
                f"Ping {target}: {received}/{transmitted} received, loss={loss_percent}%"
                if transmitted
                else f"Ping {target}: no stats parsed"
            ),
        }

    # ====================================================================
    # Sprint H-C: F410 抓包 / F411 自动备份
    # ====================================================================

    async def _capture_packets(
        self,
        host: str,
        interface: str,
        duration: int = 30,
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 300,
        pcap_path: str = "/tmp/ippbx_capture.pcap",
        **kwargs,
    ) -> str:
        """F410: 通过 SSH 在 IPPBX 主机上抓包并返回 pcap 文件路径。

        使用 tcpdump 在指定接口抓包 ``duration`` 秒，结果写入 ``pcap_path``。

        Args:
            host: IPPBX 主机地址
            interface: 抓包接口名（如 "eth0" "any"）
            duration: 抓包时长（秒，1-600）
            pcap_path: pcap 文件保存路径（绝对路径）

        Returns:
            成功返回 pcap 文件路径；失败返回空字符串 ""
        """
        # 安全校验：interface 必须为字母数字加下划线/点号/破折号
        if not re.match(r'^[A-Za-z0-9_.\-]+$', interface):
            logger.error(f"F410 capture_packets: invalid interface: {interface}")
            return ""
        if not re.match(r'^/[A-Za-z0-9_./\-]+$', pcap_path):
            logger.error(f"F410 capture_packets: invalid pcap_path: {pcap_path}")
            return ""
        if not isinstance(duration, int) or duration < 1 or duration > 600:
            logger.error(f"F410 capture_packets: invalid duration {duration} (must be 1-600)")
            return ""

        # tcpdump 命令：抓包 duration 秒后自动退出
        # -i 接口 -w 输出文件 -G 滚动秒数 -W 文件数 -U 不缓冲
        # 使用 timeout 命令确保进程不会卡死
        cmd = (
            f"timeout {duration} tcpdump -i {interface} -w {pcap_path} -U"
        )
        # 校验命令本身无注入风险（无 shell 元字符）
        if not self._validate_command(cmd):
            logger.error(f"F410 capture_packets: command validation failed: {cmd}")
            return ""

        # 执行时长 = 抓包时长 + 缓冲（30s）
        run_timeout = duration + 30 if duration + 30 < timeout else timeout
        try:
            result = await self._execute_command(
                host=host,
                command=cmd,
                username=username,
                password=password,
                port=port,
                timeout=run_timeout,
                **kwargs,
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"F410 capture_packets: command execution failed: {e}")
            return ""

        exit_code = result.get("exit_code", -1)
        # tcpdump 被 timeout 杀死时返回 124，视为正常
        if exit_code not in (0, 124):
            logger.error(
                f"F410 capture_packets: tcpdump exit_code={exit_code} stderr={result.get('stderr', '')}"
            )
            return ""

        # 验证 pcap 文件已生成
        verify_cmd = f"ls -l {pcap_path}"
        if not self._validate_command(verify_cmd):
            logger.error(f"F410 capture_packets: verify command validation failed: {verify_cmd}")
            return ""
        try:
            verify_result = await self._execute_command(
                host=host,
                command=verify_cmd,
                username=username,
                password=password,
                port=port,
                **kwargs,
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"F410 capture_packets: verify execution failed: {e}")
            return ""
        if verify_result.get("exit_code") != 0:
            logger.error(f"F410 capture_packets: pcap file not found at {pcap_path}")
            return ""

        logger.info(f"F410 capture_packets: pcap saved to {pcap_path} on {host}")
        return pcap_path

    async def _configure_auto_backup(
        self,
        host: str,
        time: str,
        backup_script: str = "/opt/ippbx/scripts/backup.sh",
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        **kwargs,
    ) -> bool:
        """F411: 配置 IPPBX 自动备份定时任务。

        通过 SSH 写入 crontab，每天定时执行 backup_script。

        Args:
            host: IPPBX 主机地址
            time: 备份时间，格式 "HH:MM"（24 小时制）
            backup_script: 备份脚本绝对路径

        Returns:
            True=配置成功；False=失败
        """
        # 校验时间格式
        if not re.match(r'^([01]?\d|2[0-3]):([0-5]\d)$', time):
            logger.error(f"F411 configure_auto_backup: invalid time format: {time}")
            return False
        # 校验脚本路径
        if not re.match(r'^/[A-Za-z0-9_./\-]+$', backup_script):
            logger.error(f"F411 configure_auto_backup: invalid backup_script: {backup_script}")
            return False

        hour, minute = time.split(":")
        cron_line = f"{int(minute)} {int(hour)} * * * {backup_script}"

        username, password = self._resolve_credentials(username, password)
        conn = await self._get_connection(host, username, password, port)

        if conn is None:
            # Mock 模式：直接返回 True
            logger.info(f"F411 configure_auto_backup: mock mode, cron='{cron_line}'")
            return True

        try:
            # 写入 cron 文件（使用 printf + 管道），此命令由本插件构造、可信
            # 因此绕过 _execute_command 的严格校验，直接调用 conn.run
            # 注意：printf 内 % 需转义为 %%
            cron_content = cron_line + "\\n"
            cmd = f"printf '{cron_content}' | crontab -"
            result = await asyncio.wait_for(conn.run(cmd), timeout=timeout)
            if result.exit_status != 0:
                logger.error(
                    f"F411 configure_auto_backup: crontab install failed "
                    f"exit={result.exit_status} stderr={result.stderr}"
                )
                return False
            # 验证：crontab -l 应包含 cron_line
            verify = await asyncio.wait_for(conn.run("crontab -l"), timeout=timeout)
            installed = cron_line in (verify.stdout or "")
            if not installed:
                logger.error(
                    "F411 configure_auto_backup: verify failed, "
                    "cron_line not in crontab -l output"
                )
                return False
            logger.info(
                f"F411 configure_auto_backup: installed cron '{cron_line}' on {host}"
            )
            return True
        except asyncio.TimeoutError:
            logger.error(f"F411 configure_auto_backup: timeout after {timeout}s")
            return False
        except Exception as e:  # noqa: BLE001
            logger.error(f"F411 configure_auto_backup failed: {e}", exc_info=True)
            return False

    async def _verify_backup_exists(
        self,
        host: str,
        date: str,
        backup_dir: str = "/var/ippbx/backup",
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        **kwargs,
    ) -> bool:
        """F411: 检查指定日期的备份文件是否存在。

        Args:
            host: IPPBX 主机地址
            date: 日期字符串，格式 "YYYYMMDD" 或 "YYYY-MM-DD"
            backup_dir: 备份目录

        Returns:
            True=存在；False=不存在或查询失败
        """
        # 校验日期格式
        normalized_date = date.replace("-", "")
        if not re.match(r'^\d{8}$', normalized_date):
            logger.error(f"F411 verify_backup_exists: invalid date: {date}")
            return False
        # 校验目录
        if not re.match(r'^/[A-Za-z0-9_./\-]+$', backup_dir):
            logger.error(f"F411 verify_backup_exists: invalid backup_dir: {backup_dir}")
            return False

        # 通过 ls 通配符匹配（避免 grep 管道等 shell 元字符）
        cmd = f"ls {backup_dir}/*{normalized_date}*"
        wildcard = self._validate_command(cmd)
        if not wildcard:
            # ls 通配符可能被路径校验拒绝，但实际命令是安全的；退化为不带通配符的 ls
            cmd = f"ls {backup_dir}"
            if not self._validate_command(cmd):
                logger.error(f"F411 verify_backup_exists: command validation failed: {cmd}")
                return False

        try:
            result = await self._execute_command(
                host=host,
                command=cmd,
                username=username,
                password=password,
                port=port,
                timeout=timeout,
                **kwargs,
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"F411 verify_backup_exists: ls failed: {e}")
            return False

        exit_code = result.get("exit_code", -1)
        stdout = result.get("stdout", "") or ""

        if not wildcard:
            if exit_code != 0:
                logger.error(f"F411 verify_backup_exists: ls exit_code={exit_code}")
                return False
            # 检查目录列表中是否包含 date
            found = normalized_date in stdout
            logger.info(
                f"F411 verify_backup_exists: date={normalized_date} found={found}"
            )
            return found

        if exit_code != 0:
            # ls 无匹配时也会返回非零
            logger.info(
                f"F411 verify_backup_exists: no backup for {normalized_date} "
                f"(exit={exit_code})"
            )
            return False
        found = bool(stdout.strip())
        logger.info(
            f"F411 verify_backup_exists: date={normalized_date} found={found} "
            f"files={stdout[:200]}"
        )
        return found
