"""
配置生效验证器

通过 SSH 连接到 IPPBX 设备，组合三层策略验证"应用/一键应用"动作
是否真正将配置下发到单板生效：

1. 第一层 UI 操作日志验证（ippbx.log_operation_YYYYMMDD 分表）
2. 第二层 配置数据库验证（ippbx 库各业务表）
3. 第三层 FreeSwitch / CSU 实际状态验证（fs_cli / state_* 表）

设计依据：docs/web_automation/06_配置生效验证机制.md
数据来源：198.51.100.1 实机 SSH 探查（Buildroot Linux aarch64, IPPBX）
"""
import asyncio
import logging
import re
import shlex
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.config import setting_or

logger = logging.getLogger(__name__)

# 设备本地时区（Buildroot 默认 CST，UTC+8），用于 log_operation 时间匹配
DEVICE_TZ = timezone(timedelta(hours=8))


def _unverified(notify_api: str, *, status: str, error: str) -> dict:
    """构造「未验证」结果：三层明细保持 None，避免调用方误判为通过。"""
    return {
        "notify_api": notify_api,
        "verified": False,
        "status": status,
        "log_verified": False,
        "db_verified": None,
        "fs_verified": None,
        "error": error,
    }


class ConfigApplier:
    """
    配置生效验证器。

    通过项目现有 SshPlugin 执行 SSH 命令到 IPPBX 设备，
    组合三层策略验证"应用/一键应用"动作真正生效。

    使用示例::

        applier = ConfigApplier(
            ssh_host="198.51.100.1",
            ssh_user="root",
            ssh_password="ExampleSshPass01",
        )
        result = await applier.verify_apply(
            notify_api="notifyUpdateRoute",
            expect_record={"prefix": "6", "route_id": 1},
        )
        assert result["log_verified"] and result["db_verified"]
    """

    # OAM 动作名 → (日志关键词, 数据库表, 关键字段, fs_cli 验证命令)
    # notify_api 名与 NotifyCSUController 路由一致
    # 数据来源：/var/www/web/app/controller/NotifyCSUController.js
    VERIFY_MAP = {
        "notifyUpdateBoard":      ("应用部件配置",     "sys_board",          "board",      None),
        "notifyUpdateSignaling":  ("应用信令配置",     "sys_netgate",        "ng_id",      "sofia status"),
        "notifyUpdateGateway":    ("应用网关配置",     "call_gateway",       "gw_id",      "sofia status"),
        "notifyUpdateFxPort":     ("应用FXS端口配置",  "num_attribute",      "number",     None),
        "notifyUpdateBusiness":   ("应用号码业务",     "num_business",       "number",     None),
        "notifyUpdateParam":      ("应用呼叫配置",     "call_param",         "param_name", "sofia status"),
        "notifyUpdateCodec":      ("应用编解码配置",   "call_codec",         "codec_name", "sofia status"),
        "notifyUpdateRtpParam":   ("应用RTP配置",      "call_param",         "param_name", "sofia status"),
        # call_timer 主键为 (id, type)：单一 key_field 会命中错误的 timer 行，故用复合键
        "notifyUpdateTimer":      ("应用定时器配置",   "call_timer",         ("id", "type"), None),
        "notifyUpdateDMAP":       ("应用数图配置",     "call_digitmap",      "id",         None),
        "notifyUpdateDMAPLong":   ("应用数图（长途）", "call_digitmap_long", "id",         None),
        "notifyUpdateMirror":     ("镜像功能",         None,                 None,         None),
        "notifyUpdatePickupGroup":("应用代接群配置",   "num_pickup_group",   "group_id",   None),
        "notifyUpdateRingGroup":  ("应用连选群配置",   "num_ringing_group",  "group_id",   None),
        "notifyUpdateAllowList":  ("应用白名单",       "call_allow_list",    "id",         None),
        "notifyUpdateBlockList":  ("应用黑名单",       "call_block_list",    "id",         None),
        "notifyUpdateRoute":      ("应用路由配置",     "route_plan",         "plan_id",    None),
        "notifyUpdateAAConfig":   ("应用AA配置",       "aa_list",            "aa_id",      None),
        "notifyUpdateAAScript":   ("应用AA脚本",       "aa_script_list",     "script_id",  None),
        "notifyUpdateVoiceFile":  ("应用语音文件",     "sys_voice_list",     "voc_id",     None),
        "notifyUpdateNumRestrictionList": ("应用呼叫限制", "num_restriction_list", "id", None),
        "notifyFirewall":         ("应用系统防火墙",   "sys_firewall",       "rule_id",    None),
        # 一键应用：6 步串行（restart 3 个 external + rescan 2 个 internal + CSU 全量更新）
        "notifyAll":              ("一键应用",         None,                 None,         "sofia status"),
        # 一键重启：触发整机重启，无 DB/fs_cli 验证，仅靠设备恢复检测
        "notifyRestart":          ("一键重启",         None,                 None,         None),
    }

    def __init__(
        self,
        ssh_host: str,
        ssh_user: str,
        ssh_password: str,
        db_user: str | None = None,
        db_password: str | None = None,
        db_name: str = "ippbx",
        ssh_port: int = 22,
        ssh_plugin: Any = None,
    ):
        """
        Args:
            ssh_host: IPPBX 设备 IP，如 "198.51.100.1"
            ssh_user / ssh_password: SSH 账号密码（实测 ExampleUser/ExampleSshPass01）
            db_user / db_password / db_name: MySQL 账号与库（实测 ExampleUser/ExampleSshPass01/ippbx）
            ssh_port: SSH 端口
            ssh_plugin: SSH 执行插件（SshPlugin 实例，需提供 async execute(action="execute", ...)）。
                由调用方注入，本模块不依赖 engine.plugin_registry。
        """
        db_user = setting_or(db_user, "device_db_user")
        db_password = setting_or(db_password, "device_db_password")
        self.ssh_host = ssh_host
        self.ssh_user = ssh_user
        self.ssh_password = ssh_password
        self.ssh_port = ssh_port
        self.db_user = db_user
        self.db_password = db_password
        self.db_name = db_name
        self.ssh_plugin = ssh_plugin

    # ============================================================
    # 公共入口
    # ============================================================

    async def verify_apply(
        self,
        notify_api: str,
        expect_record: Optional[dict] = None,
        occurred_at: Optional[datetime] = None,
        timeout: int = 30,
    ) -> dict:
        """
        验证某次"应用"动作是否生效。三层组合验证：

        - 第一层（必做）：查 log_operation 分表，匹配 "<动作名> 成功"
        - 第二层（expect_record 提供时做）：查业务表，验证记录字段值
        - 第三层（VERIFY_MAP 配置了 fs_cli 命令时做）：查 FreeSwitch 状态

        Args:
            notify_api: NotifyCSUController 的 API 名，如 "notifyUpdateRoute"
            expect_record: 期望的数据库记录，如 {"number": "633000", "fxs_port": 0}
                           verify=True 时若提供则做 DB 字段值匹配
            occurred_at: 触发应用的大致时间，默认当前时间
            timeout: 等待生效的最大秒数（轮询查询，每 3s 一次）

        Returns:
            {
                "notify_api": str,
                "log_verified": bool,        # 操作日志是否包含成功记录
                "db_verified": Optional[bool], # 数据库记录是否匹配（None=未做）
                "fs_verified": Optional[bool], # FreeSwitch 状态是否正常（None=未做）
                "log_details": {...},
                "db_details": {...},
                "fs_details": {...},
            }
        """
        if not notify_api:
            logger.error("verify_apply called without NOTIFY_API; refusing to verify")
            return _unverified(
                notify_api,
                status="skipped",
                error="NOTIFY_API is required for apply verification",
            )

        verify_info = self.VERIFY_MAP.get(notify_api)
        if verify_info is None:
            logger.error("Unknown notify_api %s, no verify strategy", notify_api)
            return _unverified(
                notify_api,
                status="error",
                error=f"unknown notify_api: {notify_api}",
            )

        log_keyword, db_table, db_key_field, fs_cmd = verify_info
        occurred_at = occurred_at or datetime.now(DEVICE_TZ)

        result: dict = {
            "notify_api": notify_api,
            "verified": False,
            "status": "inconclusive",
            "log_verified": False,
            "db_verified": None,
            "fs_verified": None,
            "log_details": {},
            "db_details": {},
            "fs_details": {},
        }

        # 轮询查询，直到全部验证通过或超时
        deadline = datetime.now() + timedelta(seconds=timeout)
        poll_interval = 3

        while datetime.now() < deadline:
            # 第一层：日志验证
            if not result["log_verified"]:
                log_result = await self._verify_log(log_keyword, occurred_at)
                result["log_verified"] = log_result["verified"]
                result["log_details"] = log_result

            # 第二层：数据库验证
            if not result["db_verified"] and db_table and expect_record:
                db_result = await self._verify_db_record(
                    db_table, db_key_field, expect_record
                )
                result["db_verified"] = db_result["verified"]
                result["db_details"] = db_result

            # 第三层：FreeSwitch 验证
            if not result["fs_verified"] and fs_cmd:
                fs_result = await self._verify_fs_status(fs_cmd)
                result["fs_verified"] = fs_result["verified"]
                result["fs_details"] = fs_result

            # 全部已验证项都通过即可返回（未配置的项视为跳过）
            all_pass = result["log_verified"]
            if db_table and expect_record:
                all_pass = all_pass and result["db_verified"]
            if fs_cmd:
                all_pass = all_pass and result["fs_verified"]

            if all_pass:
                result["verified"] = True
                result["status"] = "verified"
                logger.info("Apply verified for %s: %s", notify_api, result)
                return result

            await asyncio.sleep(poll_interval)

        # 超时：保留各层明细，但绝不能返回 verified=True（日志层偶然通过也不行）。
        result["verified"] = False
        result["status"] = "timeout"
        logger.warning(
            "Apply verification timeout for %s after %ss: %s",
            notify_api, timeout, result,
        )
        return result

    async def verify_one_key_apply(
        self,
        occurred_at: Optional[datetime] = None,
        timeout: int = 60,
    ) -> dict:
        """
        验证一键应用（notifyAll）。

        一键应用内部 6 步串行：
          1. fs_cli -x 'sofia profile external_csu restart'
          2. fs_cli -x 'sofia profile external restart'
          3. fs_cli -x 'sofia profile external2 restart'
          4. fs_cli -x 'sofia profile internal rescan'
          5. fs_cli -x 'sofia profile internal_csu rescan'
          6. TCP 通知 CSU: MSG_OAM_CMD_UPDATE_ALL

        任一步失败 Node.js 抛异常，HTTP 接口返回错误，操作日志无"成功"记录。
        因此验证策略：查日志有"一键应用 成功" + fs_cli 查 5 个 profile 都 RUNNING。
        """
        occurred_at = occurred_at or datetime.now(DEVICE_TZ)
        result = await self.verify_apply(
            notify_api="notifyAll",
            expect_record=None,
            occurred_at=occurred_at,
            timeout=timeout,
        )

        # 一键应用额外验证 5 个 profile 都 RUNNING
        fs_extra = await self._verify_all_profiles_running()
        result["fs_details"]["all_profiles_running"] = fs_extra
        if not fs_extra["verified"]:
            result["fs_verified"] = False

        all_pass = bool(result.get("log_verified")) and fs_extra["verified"]
        if result.get("fs_verified") is False:
            all_pass = False
        result["verified"] = all_pass
        if not all_pass and result.get("status") == "verified":
            result["status"] = "inconclusive"
        return result

    async def verify_reboot_recovery(self, max_wait: int = 180) -> dict:
        """
        验证一键重启后设备恢复。

        一键重启（notifyRestart）触发整机重启，设备短暂不可达。
        验证序列：
          1. SSH 可达（设备启动完成）
          2. state_board 表有单板状态记录（CSU 上报）
          3. fs_cli 查询 sofia status 正常返回（FreeSwitch 启动）
        """
        result: dict = {
            "recovered": False,
            "ssh_reachable": False,
            "boards_reported": False,
            "freeswitch_running": False,
            "details": {},
        }

        deadline = datetime.now() + timedelta(seconds=max_wait)
        poll_interval = 10

        while datetime.now() < deadline:
            try:
                # 1. SSH 可达性
                ssh_ok = await self._ssh_exec("echo alive")
                if not ssh_ok.get("exit_code") == 0:
                    raise RuntimeError("SSH not ready")

                result["ssh_reachable"] = True

                # 2. state_board 表有数据
                boards = await self._ssh_exec(
                    self._mysql_command(
                        "SELECT COUNT(*) AS c FROM state_board", extra="-s"
                    ),
                    env=self._mysql_env(),
                )
                count_match = re.search(r"(\d+)", boards.get("stdout", ""))
                if count_match and int(count_match.group(1)) > 0:
                    result["boards_reported"] = True
                else:
                    raise RuntimeError("Boards not reported yet")

                # 3. FreeSwitch 启动
                fs = await self._ssh_exec("fs_cli -x 'sofia status'")
                if "RUNNING" in fs.get("stdout", ""):
                    result["freeswitch_running"] = True
                else:
                    raise RuntimeError("FreeSwitch not running")

                result["recovered"] = True
                logger.info("Device recovered after reboot: %s", result)
                return result

            except Exception as e:
                logger.debug("Reboot recovery poll: %s", e)
                await asyncio.sleep(poll_interval)

        logger.error("Device did not recover within %ss after reboot", max_wait)
        return result

    # ============================================================
    # 第一层：操作日志验证
    # ============================================================

    async def _verify_log(
        self, log_keyword: str, occurred_at: datetime
    ) -> dict:
        """
        查 log_operation 当日分表，匹配 action 包含 "<关键词> 成功"
        且时间在 occurred_at 前后 60s 内的记录。

        log_operation 分表命名：log_operation_YYYYMMDD（按日）
        action 字段格式："<动作名> <结果>"，如 "应用路由配置 成功"、"一键应用 成功"
        """
        date_str = occurred_at.strftime("%Y%m%d")
        table = f"log_operation_{date_str}"

        # 时间窗口：前后 60s（容忍时钟偏差与处理延迟）
        time_start = (occurred_at - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")
        time_end = (occurred_at + timedelta(seconds=120)).strftime("%Y-%m-%d %H:%M:%S")

        sql = (
            f"SELECT datetime, username, action FROM {table} "
            f"WHERE action LIKE '%{log_keyword}%' "
            f"AND action LIKE '%成功%' "
            f"AND datetime BETWEEN '{time_start}' AND '{time_end}' "
            f"ORDER BY id DESC LIMIT 5"
        )

        result = await self._ssh_exec(
            self._mysql_command(sql), env=self._mysql_env()
        )
        stdout = result.get("stdout", "")

        details = {
            "table": table,
            "keyword": log_keyword,
            "time_window": [time_start, time_end],
            "raw_output": stdout,
        }

        # 有数据行（首行是列名，第二条起是数据）即视为日志验证通过
        lines = [ln for ln in stdout.splitlines() if ln.strip()]
        if len(lines) >= 2:
            details["matched_records"] = lines[1:]
            return {"verified": True, **details}

        details["error"] = result.get("stderr", "")
        return {"verified": False, **details}

    # ============================================================
    # 第二层：配置数据库验证
    # ============================================================

    async def _verify_db_record(
        self,
        table: str,
        key_field: Optional[str] | tuple[str, ...],
        expect_record: dict,
    ) -> dict:
        """
        查业务表，验证 expect_record 中的字段值匹配。

        expect_record 示例：{"number": "633000", "fxs_port": 0}
        key_field 可为单字段或复合键元组（如 call_timer 的 ("id", "type")）；
        WHERE 用真实主键定位记录，避免复合主键表命中错误行。
        """
        if not expect_record:
            return {"verified": None, "reason": "no expect_record provided"}

        # 复合键：只保留 expect_record 中实际给出的键；单键沿用旧行为
        if isinstance(key_field, (tuple, list)):
            where_fields = [k for k in key_field if k in expect_record]
        else:
            where_fields = [key_field] if key_field and key_field in expect_record else []
        if not where_fields:
            where_fields = [next(iter(expect_record))]

        def sql_value(value):
            if isinstance(value, str):
                return "'" + value.replace("'", "''") + "'"
            return str(value)

        where_clause = " AND ".join(
            f"{field}={sql_value(expect_record[field])}" for field in where_fields
        )

        select_fields = ",".join(expect_record.keys())
        sql = (
            f"SELECT {select_fields} FROM {table} "
            f"WHERE {where_clause} LIMIT 1"
        )
        result = await self._ssh_exec(
            self._mysql_command(sql), env=self._mysql_env()
        )
        stdout = result.get("stdout", "")

        details = {
            "table": table,
            "sql": sql,
            "raw_output": stdout,
            "expect_record": expect_record,
        }

        lines = [ln for ln in stdout.splitlines() if ln.strip()]
        if len(lines) < 2:
            details["error"] = "no record found"
            return {"verified": False, **details}

        # 解析列名与值
        headers = [h.strip() for h in lines[0].split("\t")]
        values = [v.strip() for v in lines[1].split("\t")]
        # 容错解析：列名/值数量不一致时按较短者截断，保持既有行为
        actual = dict(zip(headers, values, strict=False))

        details["actual_record"] = actual

        # 逐字段比对（字符串化比较，容忍类型差异）
        for k, expect_v in expect_record.items():
            actual_v = actual.get(k, "")
            if str(expect_v).strip() != str(actual_v).strip():
                details["mismatch_field"] = k
                details["mismatch"] = {"expect": expect_v, "actual": actual_v}
                return {"verified": False, **details}

        return {"verified": True, **details}

    # ============================================================
    # 第三层：FreeSwitch 状态验证
    # ============================================================

    async def _verify_fs_status(self, fs_cmd: str) -> dict:
        """
        执行 fs_cli 命令验证 FreeSwitch 状态。

        对于 "sofia status"，期望至少一个 profile 显示 RUNNING。
        """
        full_cmd = f"fs_cli -x '{fs_cmd}'"
        result = await self._ssh_exec(full_cmd)
        stdout = result.get("stdout", "")

        details = {
            "fs_cmd": fs_cmd,
            "raw_output": stdout[:500],  # 限制长度
        }

        if not stdout.strip():
            details["error"] = result.get("stderr", "") or "empty output"
            return {"verified": False, **details}

        if fs_cmd == "sofia status":
            # 期望至少一个 profile 是 RUNNING
            if "RUNNING" in stdout:
                # 解析 profile 与 gateway 状态
                profile_lines = [
                    ln for ln in stdout.splitlines()
                    if "profile" in ln and "RUNNING" in ln
                ]
                gateway_lines = [
                    ln for ln in stdout.splitlines()
                    if "gateway" in ln
                ]
                details["running_profiles"] = len(profile_lines)
                details["gateway_count"] = len(gateway_lines)
                return {"verified": True, **details}
            details["error"] = "no RUNNING profile found"
            return {"verified": False, **details}

        # 其他 fs_cli 命令默认无错误即通过
        return {"verified": True, **details}

    async def _verify_all_profiles_running(self) -> dict:
        """验证 5 个 Sofia profile 都 RUNNING（一键应用专用）"""
        result = await self._ssh_exec("fs_cli -x 'sofia status'")
        stdout = result.get("stdout", "")

        expected_profiles = [
            "external", "external2", "external_csu",
            "internal", "internal_csu",
        ]
        running_profiles = []
        for line in stdout.splitlines():
            if "profile" in line and "RUNNING" in line:
                for p in expected_profiles:
                    if p in line:
                        running_profiles.append(p)

        missing = [p for p in expected_profiles if p not in running_profiles]
        return {
            "verified": len(missing) == 0,
            "expected": expected_profiles,
            "running": running_profiles,
            "missing": missing,
        }

    # ============================================================
    # MySQL / SSH 执行封装（复用 SshPlugin）
    # ============================================================

    def _mysql_command(self, sql: str, extra: str = "") -> str:
        """构造 MySQL 只读查询命令：使用配置的 db_user，口令不进 argv。"""
        extra_part = f" {extra}" if extra else ""
        return (
            f'mysql -u{self.db_user} {self.db_name}{extra_part} '
            f'-e "{sql}"'
        )

    def _mysql_env(self) -> Optional[dict]:
        """口令通过 SSH 进程环境变量传递，不拼进命令行/日志。"""
        if not self.db_password:
            return None
        return {"MYSQL_PWD": self.db_password}

    @staticmethod
    def _redact_command(command: str) -> str:
        """兜底脱敏：日志里永远不出现 MySQL 口令。"""
        command = re.sub(r"(?i)(MYSQL_PWD=)(\S+)", r"\1***", command)
        command = re.sub(r"(?i)(--password(?:=|\s+))(\S+)", r"\1***", command)
        command = re.sub(r"(?i)(\bmysql\b[^\n]*?\s-p)(\S+)", r"\1***", command)
        return command

    async def _ssh_exec(
        self,
        command: str,
        timeout: int = 30,
        env: Optional[dict] = None,
    ) -> dict:
        """
        通过注入的 SshPlugin 执行命令。

        Returns:
            SshPlugin._execute_command 的返回：{"host","command","stdout","stderr","exit_code"}
        """
        ssh_plugin = self.ssh_plugin
        if ssh_plugin is None:
            logger.error(
                "SshPlugin not provided to ConfigApplier, cannot exec: %s",
                self._redact_command(command),
            )
            return {
                "host": self.ssh_host,
                "command": command,
                "stdout": "",
                "stderr": "SshPlugin not provided",
                "exit_code": -1,
            }

        kwargs = {
            "action": "execute",
            "host": self.ssh_host,
            "username": self.ssh_user,
            "password": self.ssh_password,
            "port": self.ssh_port,
            "command": command,
            "timeout": timeout,
        }
        if env:
            kwargs["env"] = env

        try:
            result = await ssh_plugin.execute(**kwargs)
            # 部分 Buildroot sshd 不转发 asyncssh 的 env 请求，mysql 因此报
            # "using password: NO"。仅在确认是该环境限制时以内联 MYSQL_PWD 重试一次；
            # 口令不落盘、日志经 _redact_command 脱敏。
            if (
                env
                and "MYSQL_PWD" in env
                and result.get("exit_code") != 0
                and "using password: NO" in str(result.get("stderr", ""))
            ):
                inline = f"MYSQL_PWD={shlex.quote(env['MYSQL_PWD'])} {command}"
                fallback_kwargs = dict(kwargs)
                fallback_kwargs["command"] = inline
                fallback_kwargs.pop("env", None)
                logger.warning(
                    "SSH env not forwarded by device; retry with inline MYSQL_PWD: %s",
                    self._redact_command(inline),
                )
                result = await ssh_plugin.execute(**fallback_kwargs)
            return result
        except Exception as e:
            logger.error(
                "SSH exec failed on %s: %s | cmd=%s",
                self.ssh_host, e, self._redact_command(command), exc_info=True,
            )
            return {
                "host": self.ssh_host,
                "command": command,
                "stdout": "",
                "stderr": str(e),
                "exit_code": -1,
            }
