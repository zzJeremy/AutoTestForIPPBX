"""运行时证据采集（R-03 拆分）。

从 TestExecutor 迁出的抓包/PBX 日志/RTP/话机状态/Web 上下文/信令/证据落库逻辑。
行为保持不变；由 TestExecutor 继承混入类调用。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional
from zoneinfo import ZoneInfo

from app.engine.executor_state import _PHONE_STATUS_ACTIONS, _SIP_VERIFY_METHODS
from app.engine.verification import _status_has_evidence
from app.models.test_case import YesNo

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.engine.executor_state import _StepRunState
    from app.models.test_case import TestCase
    from app.services.pbx_log.session import UgLogSessionManager

# 保持日志记录器名与原执行器一致，兼容既有日志过滤与 caplog 断言。
logger = logging.getLogger("app.engine.executor")


class RuntimeEvidenceMixin:
    """运行时证据采集与持久化。"""

    @staticmethod
    def _declared_verify_methods(test_case: TestCase) -> set[str]:
        raw = getattr(test_case, "verify_method", None) or ""
        if isinstance(raw, str):
            return {part.strip().lower() for part in re.split(r"[,;、/]", raw) if part.strip()}
        if isinstance(raw, (list, tuple, set)):
            return {str(part).strip().lower() for part in raw if str(part).strip()}
        return set()

    def _requires_signaling_capture(self, test_case: TestCase) -> bool:
        return bool(
            getattr(test_case, "need_capture", None) == YesNo.YES
            or self._declared_verify_methods(test_case) & _SIP_VERIFY_METHODS
        )

    @staticmethod
    def _requires_phone_status(test_case: TestCase) -> bool:
        raw = getattr(test_case, "verify_method", None) or ""
        return "话机状态" in str(raw) or "phone_status" in str(raw).lower()

    @staticmethod
    def _requires_rtp(test_case: TestCase) -> bool:
        raw = getattr(test_case, "verify_method", None) or ""
        return "rtp" in str(raw).lower()

    @staticmethod
    def _reset_evidence_state(test_case: TestCase, context: TestContext, device_config: dict) -> None:
        """清理本用例上一次重试/执行留下的证据，避免跨用例假绿。"""
        for config in (device_config, getattr(context, "device_config", None)):
            if not isinstance(config, dict):
                continue
            for key in (
                "expected_end_reason", "expected_status", "rtp_stats",
                "rtp_collection_error", "phone_status_list", "ua_signal_events",
                "phone_status_collection_error", "case_started_at", "last_call_id",
                "web_context", "web_context_history", "web_collection_error",
                "web_screenshot_path", "pbx_log_session", "pbx_log_summary",
                "analog_line", "cleanup_timings",
            ):
                config.pop(key, None)
            for mapping_key in ("capture_data", "capture_states", "capture_errors"):
                mapping = config.get(mapping_key)
                if isinstance(mapping, dict):
                    mapping.pop(test_case.case_id, None)

    @staticmethod
    def _record_capture_error(test_case: TestCase, context: TestContext, message: str) -> None:
        config = getattr(context, "device_config", None)
        if isinstance(config, dict):
            config.setdefault("capture_errors", {})[test_case.case_id] = message
        logger.warning("Capture evidence unavailable: %s", message)

    @staticmethod
    def _pbx_log_paths(settings) -> tuple[Path, Path, Path]:
        base = Path(settings.pbx_log_dir or str(Path(settings.data_dir) / "pbx_log"))
        spool = base / "spool"
        state = Path(settings.pbx_log_receiver_state_file or str(base / "receiver_state.json"))
        return base, spool, state

    def _pbx_log_manager(self, context: TestContext, settings) -> "UgLogSessionManager":
        from app.services.pbx_log.es import EsClient
        from app.services.pbx_log.session import UgLogSessionManager

        base, spool, _ = self._pbx_log_paths(settings)
        es = None
        if settings.pbx_log_es_enabled:
            es = EsClient(
                base_url=settings.pbx_log_es_url,
                log_index=settings.pbx_log_es_index,
                timeout=settings.pbx_log_es_timeout_sec,
                max_events=settings.pbx_log_es_max_events,
            )
        return UgLogSessionManager(
            context.repos,
            pbx_log_dir=base,
            spool_dir=spool,
            tz=ZoneInfo(getattr(settings, "device_timezone", "Asia/Shanghai")),
            window_slack_sec=settings.pbx_log_window_slack_sec,
            max_events=settings.pbx_log_max_events_per_session,
            es_client=es,
        )

    async def _discover_pbx_boards(
        self,
        context: TestContext,
        settings,
        device_id: int,
    ) -> list:
        from app.services.pbx_log.boards import merge_boards
        from app.services.pbx_log.es import EsClient

        device = await context.repos.device.get(device_id)
        if device is None:
            return []
        cached = self._pbx_log_board_cache.get(device_id)
        if cached is not None and (time.monotonic() - cached[0]) < 600:
            return cached[1]
        discovered = []
        if settings.pbx_log_es_enabled:
            es = EsClient(
                base_url=settings.pbx_log_es_url,
                log_index=settings.pbx_log_es_index,
                timeout=settings.pbx_log_es_timeout_sec,
                max_events=settings.pbx_log_es_max_events,
            )
            result = await es.discover_boards(device_ip=device.ip_address, days=7)
            if result.ok:
                discovered.extend(result.items)
        merged = merge_boards(discovered)
        self._pbx_log_board_cache[device_id] = (time.monotonic(), merged)
        return merged

    @staticmethod
    def _device_id(device_config: dict) -> Optional[int]:
        """用例级设备配置里的 device_id，非法值按未配置处理。"""
        value = device_config.get("device_id")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    async def _load_pbx_boards(
        self,
        context: TestContext,
        settings,
        device_id: int,
        device_config: dict,
    ) -> list:
        board_cache = device_config.setdefault("pbx_log_boards_by_device", {})
        boards = board_cache.get(str(device_id))
        if isinstance(boards, list) and boards and isinstance(boards[0], dict):
            from app.services.pbx_log.boards import BoardInfo

            boards = [
                BoardInfo(
                    name=str(item.get("name") or "unknown"),
                    board_type=str(item.get("board_type") or "unknown"),
                    ip=item.get("ip"),
                    ssh_ip=item.get("ssh_ip"),
                    slot=item.get("slot"),
                    source=str(item.get("source") or "es"),
                )
                for item in boards
                if isinstance(item, dict)
            ]
        elif not isinstance(boards, list):
            boards = await self._discover_pbx_boards(context, settings, device_id)
            board_cache[str(device_id)] = [
                {
                    "name": board.name,
                    "board_type": board.board_type,
                    "ip": board.ip,
                    "ssh_ip": board.ssh_ip,
                    "slot": board.slot,
                    "source": board.source,
                }
                for board in boards
            ]
        return boards

    async def _build_pbx_board_map(
        self,
        context: TestContext,
        device_id: int,
        boards: list,
    ) -> dict:
        board_map = {}
        for board in boards:
            entry = {"name": board.name, "board_type": board.board_type}
            if board.ip:
                board_map[str(board.ip)] = entry
            if board.ssh_ip:
                board_map.setdefault(str(board.ssh_ip), entry)
        try:
            device = await context.repos.device.get(device_id)
            if device is not None:
                # 主控直送平台时无 BOARD[] 标签，按设备管理 IP 归属 CSU。
                board_map.setdefault(
                    str(device.ip_address),
                    {"name": "csu_master", "board_type": "csu"},
                )
        except Exception:  # noqa: BLE001
            pass
        return board_map

    async def _start_pbx_log(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: dict,
    ) -> bool:
        """为用例开启日志采集会话（失败不阻断用例）。"""
        from app.config import get_settings
        from app.services.pbx_log.boards import boards_for_case

        settings = get_settings()
        if not getattr(settings, "pbx_log_enabled", False):
            return False
        if device_config.get("pbx_log_session"):
            return False
        methods = self._declared_verify_methods(test_case)
        requested = bool(methods & {"pbx日志", "pbx_log"})
        auto_relevant = bool(methods & {"sip信令", "cdr话单", "rtp媒体", "话机状态"})
        if not requested and not (settings.pbx_log_auto_capture and auto_relevant):
            return False

        device_id = self._device_id(device_config)
        if not device_id:
            return False

        try:
            # 单飞：并发用例同时首次进入时只做一次 ES 板位发现/DB upsert。
            # 否则多个协程同时对同一 pbx_log_board 行 update 会串行阻塞数秒，
            # 挤占 30s 超时窗口导致后续用例还没开始步骤就被超时。
            lock = getattr(self, "_pbx_log_board_lock_obj", None)
            if lock is None:
                lock = asyncio.Lock()
                self._pbx_log_board_lock_obj = lock
            async with lock:
                boards = await self._load_pbx_boards(context, settings, device_id, device_config)
                manager = self._pbx_log_manager(context, settings)
                if boards and device_id not in self._pbx_log_boards_persisted:
                    await manager.persist_boards(device_id, boards)
                    self._pbx_log_boards_persisted.add(device_id)

            board_map = await self._build_pbx_board_map(context, device_id, boards)
            # 关注全部已发现板；priority_boards 只用于报告排序，不能拿它缩小证据范围。
            board_names = sorted({board.name for board in boards if board.name != "unknown"})
            priority, scope_detail = boards_for_case(
                board_type=getattr(test_case.board_type, "value", test_case.board_type),
                caller_interface=getattr(
                    test_case.caller_interface, "value", test_case.caller_interface
                ),
                callee_interface=getattr(
                    test_case.callee_interface, "value", test_case.callee_interface
                ),
                protocol=getattr(test_case.protocol, "value", test_case.protocol),
            )
            match_keys = [
                str(value)
                for value in (
                    getattr(test_case, "caller_number", None),
                    getattr(test_case, "callee_number", None),
                    device_config.get("last_call_id"),
                )
                if value not in (None, "")
            ]
            base, spool, state_file = self._pbx_log_paths(settings)
            details = {
                **scope_detail,
                "priority_boards": priority,
                "receiver_state_file": str(state_file),
                "receiver_alive": state_file.exists(),
                "es_enabled": settings.pbx_log_es_enabled,
            }
            session = await manager.start_session(
                execution_id=context.execution_id,
                test_case_id=test_case.id,
                device_id=device_id,
                case_code=test_case.case_id,
                boards=board_names,
                board_map=board_map,
                match_keys=match_keys,
                profile=settings.pbx_log_default_profile,
                source_mode="mixed" if settings.pbx_log_es_enabled else "network",
                started_at=device_config.get("case_started_at"),
                details=details,
            )
            device_config["pbx_log_session"] = {
                "key": session.session_key,
                "id": session.id,
                "active": True,
            }
            logger.info("PBX 日志采集会话已建立: %s", session.session_key)
            return True
        except Exception as exc:  # noqa: BLE001 - 日志模块不能改变产品用例结论
            logger.warning("PBX 日志采集会话建立失败: %s", exc)
            device_config["pbx_log_session"] = {
                "active": False,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            }
            return False

    async def _collect_pbx_log_files(
        self,
        context: TestContext,
        device_config: dict,
        settings,
    ) -> tuple[list, list[str]]:
        """disp=1：只读 SSH 读取单板日志文件。"""
        from app.services.device_access import ssh_params_from_device
        from app.services.pbx_log.file_source import collect_board_files, sources_from_rows

        device_id = self._device_id(device_config)
        if not device_id:
            return [], []
        rows, _ = await context.repos.pbx_log_board.list(
            page=1, page_size=50, device_id=device_id
        )
        if not rows:
            return [], []
        device = await context.repos.device.get(device_id)
        if device is None:
            return [], []
        credentials = context.repos.device.decrypt_credentials(
            device, include_sip=False, include_web=False, include_ssh=True
        )
        params = ssh_params_from_device(device, credentials)
        sources = sources_from_rows(rows, main_host=params["host"])
        if not sources:
            return [], []
        records, errors = await collect_board_files(
            sources,
            main_host=params["host"],
            username=params["username"],
            password=params["password"],
            now=datetime.now(timezone.utc),
            tz=ZoneInfo(getattr(settings, "device_timezone", "Asia/Shanghai")),
        )
        if errors:
            logger.warning("PBX 日志文件读取部分失败: %s", "; ".join(errors[:3]))
        return records, errors

    async def _finalize_pbx_log(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: dict,
        *,
        error: str | None = None,
    ) -> None:
        """结束日志会话并生成验证摘要；重复调用安全。

        同时作为用例收尾页面证据（含全页截图）后台任务的统一收割点：
        必须在验证/证据定型前 await 并安全处理异常，确保验证器看到与改造前
        相同的 web_context / screenshot_path。
        """
        try:
            from app.config import get_settings

            settings = get_settings()
            state = device_config.get("pbx_log_session")
            if not isinstance(state, dict) or not state.get("active") or not state.get("key"):
                return
            state["active"] = False
            manager = None
            file_records: list = []
            file_errors: list[str] = []
            try:
                try:
                    file_records, file_errors = await self._collect_pbx_log_files(
                        context, device_config, settings
                    )
                except Exception as exc:  # noqa: BLE001
                    file_errors = [f"文件日志读取失败: {type(exc).__name__}"]
                manager = self._pbx_log_manager(context, settings)
                combined_error = "; ".join(filter(None, [error, *file_errors]))
                summary = await manager.finalize_session(
                    state["key"], error=combined_error or None, extra_records=file_records
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("PBX 日志会话收尾失败: %s", exc)
                summary = {
                    "ok": False,
                    "session_key": state.get("key"),
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                }
            finally:
                if manager is not None:
                    await manager.aclose()
            device_config["pbx_log_summary"] = summary
            state["summary"] = summary
        finally:
            await self._harvest_pending_case_web_contexts(test_case, device_config)

    async def _start_capture(self, test_case: TestCase, context: TestContext) -> bool:
        """声明 SIP 验证时自动抓包，并保留 pcap 路径供验证前解析。"""
        plugin = self.registry.get("SignalingTrace")
        if plugin is None:
            self._record_capture_error(test_case, context, "SignalingTrace 插件不可用")
            return False
        try:
            result = await plugin.execute("start_capture", case_id=test_case.case_id)
        except Exception as exc:
            self._record_capture_error(test_case, context, str(exc))
            return False
        config = context.device_config
        config.setdefault("capture_states", {})[test_case.case_id] = {
            "active": True,
            "start_result": result if isinstance(result, dict) else {},
        }
        config.setdefault("capture_errors", {}).pop(test_case.case_id, None)
        if isinstance(result, dict) and result.get("status") == "error":
            config["capture_states"][test_case.case_id]["active"] = False
            self._record_capture_error(
                test_case, context, str(result.get("error") or "抓包启动失败")
            )
            return False
        return True

    async def _stop_capture(self, test_case: TestCase, context: TestContext):
        """停止并解析抓包；证据必须在 VerificationRunner 运行前落盘。"""
        config = context.device_config
        capture_state = (config.get("capture_states") or {}).get(test_case.case_id) or {}
        if not capture_state.get("active"):
            return
        plugin = self.registry.get("SignalingTrace")
        if plugin is None:
            capture_state["active"] = False
            self._record_capture_error(test_case, context, "SignalingTrace 插件不可用")
            return
        try:
            stop_result = await plugin.execute("stop_capture", case_id=test_case.case_id)
        except Exception as exc:
            capture_state["active"] = False
            self._record_capture_error(test_case, context, str(exc))
            return
        capture_state["active"] = False
        start_result = capture_state.get("start_result") or {}
        pcap_file = start_result.get("pcap_file")
        if isinstance(stop_result, dict):
            pcap_file = pcap_file or stop_result.get("pcap_file")
        capture_data = {"stop_result": stop_result}
        if isinstance(stop_result, dict) and stop_result.get("status") == "error":
            error = str(stop_result.get("error") or "抓包停止失败")
            capture_data["collection_error"] = error
            self._record_capture_error(test_case, context, error)
        elif not pcap_file:
            error = "抓包未返回 pcap_file，无法解析 SIP 证据"
            capture_data["collection_error"] = error
            self._record_capture_error(test_case, context, error)
        else:
            try:
                traces = await plugin.execute("parse_pcap", pcap_file=pcap_file)
                capture_data["pcap_file"] = str(pcap_file)
                capture_data["traces"] = traces if isinstance(traces, list) else []
                config.setdefault("capture_errors", {}).pop(test_case.case_id, None)
            except Exception as exc:
                capture_data["collection_error"] = str(exc)
                self._record_capture_error(test_case, context, str(exc))
        config.setdefault("capture_data", {})[test_case.case_id] = capture_data

    @staticmethod
    def _rtp_counter_total(stats: dict) -> int:
        """返回用于比较累计快照的 RTP 包总数；异常字段按 0 处理。"""
        total = 0
        for key in ("packets_sent", "packets_received"):
            try:
                total += max(0, int(stats.get(key, 0) or 0))
            except (TypeError, ValueError):
                continue
        return total

    @classmethod
    def _merge_rtp_snapshots(cls, snapshots: list[dict]) -> dict:
        """按 UA 保留累计计数的最大值，避免把同一媒体流重复相加。"""
        merged: dict = {}
        counter_fields = (
            "packets_sent", "packets_received", "packets_lost",
            "bytes_sent", "bytes_received",
        )
        for snapshot in snapshots:
            for key, value in snapshot.items():
                if key not in counter_fields:
                    merged[key] = value
                    continue
                try:
                    current = int(merged.get(key, 0) or 0)
                    candidate = int(value or 0)
                except (TypeError, ValueError):
                    continue
                merged[key] = max(current, candidate)
        return merged

    async def _collect_rtp_stats(
        self, test_case, context, state, *, ua_id: Optional[str] = None,
    ) -> None:
        """通话保持/挂机前自动采样 RTP；能力缺失显式记录，由验证器 skipped。"""
        if not self._requires_rtp(test_case):
            return
        candidates = [str(ua_id)] if ua_id else sorted(state.call_uas)
        if not candidates and state.last_active_ua:
            # 兼容旧调用方/默认链；真实 call/answer 会优先写入 call_uas。
            candidates = [str(state.last_active_ua)]
        if not candidates:
            state.device_config["rtp_collection_error"] = "未找到可采样的活动 UA"
            return
        plugin = self.registry.get("SipTerminal")
        if plugin is None or not hasattr(plugin, "get_rtp_stats"):
            state.device_config["rtp_collection_error"] = "SipTerminal 不支持 RTP 统计采样"
            return

        errors: list[str] = []
        sampled = False
        for active_ua in candidates:
            try:
                stats = await plugin.get_rtp_stats(active_ua)
            except Exception as exc:
                logger.warning("RTP stats collection failed for %s: %s", active_ua, exc)
                errors.append(f"{active_ua}: {exc}")
                continue
            if not isinstance(stats, dict) or not stats:
                errors.append(f"{active_ua}: 空数据")
                continue
            sampled = True
            previous = state.rtp_stats_by_ua.get(active_ua, {})
            # pjsua2 累计计数不应下降。挂机/换流后的零值不能抹掉通话中已取到的正计数。
            if previous and self._rtp_counter_total(stats) < self._rtp_counter_total(previous):
                logger.info("RTP stats for %s decreased; retaining previous snapshot", active_ua)
                continue
            state.rtp_stats_by_ua[active_ua] = dict(stats)

        if not sampled:
            state.device_config["rtp_collection_error"] = "; ".join(errors) or "RTP 采样返回空数据"
            return
        merged = self._merge_rtp_snapshots(list(state.rtp_stats_by_ua.values()))
        state.device_config["rtp_stats"] = merged
        state.device_config.pop("rtp_collection_error", None)
        logger.info(
            "RTP stats sampled for %s: tx=%s rx=%s",
            ",".join(candidates), merged.get("packets_sent"), merged.get("packets_received"),
        )

    @staticmethod
    def _store_phone_collection_error(state: "_StepRunState", message: str) -> None:
        if state.device_config.get("phone_status_list"):
            return
        state.device_config["phone_status_collection_error"] = message
        logger.warning("Phone status evidence unavailable: %s", message)

    async def _collect_phone_status(
        self, test_case, action: str, params: dict, result_data,
        context: TestContext, state: "_StepRunState",
    ) -> None:
        """呼叫/摘机等动作成功后采集 SipManager 状态与信令历史快照。"""
        if action not in _PHONE_STATUS_ACTIONS or not self._requires_phone_status(test_case):
            return
        data = result_data if isinstance(result_data, dict) else {}
        ua_id = str(
            data.get("ua_id") or data.get("extension") or data.get("from_ua")
            or params.get("ua_id") or params.get("from_ua")
            or params.get("extension") or params.get("caller")
            or state.last_active_ua
            or (test_case.caller_number if action in {"call", "off_hook"} else "")
            or ""
        )
        if not ua_id:
            return
        plugin = self.registry.get("SipTerminal")
        if plugin is None:
            self._store_phone_collection_error(state, "SipTerminal/SipManager 不可用")
            return
        try:
            status = await plugin.execute("status", ua_id=ua_id)
        except Exception as exc:
            # SipManager 重启后 UA 状态可能已丢失，先尝试重新注册再回读状态
            err_str = str(exc)
            if "not found" in err_str.lower():
                logger.warning(f"UA {ua_id} not found during status collection, attempting registration")
                try:
                    # 尝试从 params / state / device_config 提取凭据进行注册
                    ext = params.get("extension") or params.get("from_ua") or params.get("ua_id") or ua_id
                    pwd = params.get("password") or state.device_config.get("sip_password", "")
                    reg = params.get("registrar") or state.device_config.get("sip_registrar")
                    await plugin.execute("register", extension=ext, password=pwd, registrar=reg)
                    status = await plugin.execute("status", ua_id=ua_id)
                except Exception as exc2:
                    self._store_phone_collection_error(state, f"{ua_id}: {exc}; 重新注册失败: {exc2}")
                    return
            else:
                self._store_phone_collection_error(state, f"{ua_id}: {exc}")
                return
        if not isinstance(status, dict) or not status:
            self._store_phone_collection_error(state, f"{ua_id}: 空状态响应")
            return

        snapshot = dict(status)
        snapshot["ua_id"] = str(snapshot.get("ua_id") or ua_id)
        try:
            event_result = await plugin.execute("get_signal_events", ua_id=ua_id)
        except Exception:
            event_result = None
        if isinstance(event_result, dict):
            events = event_result.get("signal_events") or event_result.get("events") or []
        elif isinstance(event_result, list):
            events = event_result
        else:
            events = []
        events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
        # hangup 结果自带释放前采集的事件；SipManager 回读为空时用它补齐呼叫历史。
        if not events and isinstance(data.get("signal_events"), list):
            events = [event for event in data["signal_events"] if isinstance(event, dict)]
        if not _status_has_evidence(snapshot) and not events:
            self._store_phone_collection_error(state, f"{ua_id}: 空状态响应")
            return

        snapshots = {
            str(item.get("ua_id")): item
            for item in state.device_config.get("phone_status_list", [])
            if isinstance(item, dict) and item.get("ua_id")
        }
        previous = snapshots.get(snapshot["ua_id"], {})
        history = list(previous.get("call_state_history") or [])
        for event in events:
            event_state = str(event.get("state") or "").lower()
            if event_state and event_state not in {"tsx", "null", "error"} and (
                not history or history[-1] != event_state
            ):
                history.append(event_state)
        if history:
            snapshot["call_state_history"] = history
            snapshot["call_state"] = history[-1]
        elif previous.get("call_state_history"):
            snapshot["call_state_history"] = previous["call_state_history"]
            snapshot["call_state"] = previous.get("call_state", "")

        snapshots[snapshot["ua_id"]] = snapshot
        state.device_config["phone_status_list"] = list(snapshots.values())
        if events:
            ua_events = state.device_config.setdefault("ua_signal_events", {})
            ua_events[snapshot["ua_id"]] = events
        state.device_config.pop("phone_status_collection_error", None)
        logger.info("Phone status sampled for %s after %s", snapshot["ua_id"], action)

    @staticmethod
    def _web_context_has_evidence(web_context: dict) -> bool:
        return bool(
            web_context.get("page_title")
            or web_context.get("page_url")
            or web_context.get("url")
            or web_context.get("page_text")
            or web_context.get("dom_elements")
        )

    @classmethod
    def _store_web_context(cls, state: "_StepRunState", web_context: dict, action: str) -> None:
        """把动作/用例快照写入用例级证据配置，并保留可审计历史。"""
        if not isinstance(web_context, dict):
            return
        snapshot = dict(web_context)
        snapshot.setdefault("action", action)
        history = state.device_config.setdefault("web_context_history", [])
        history.append(snapshot)
        state.device_config["web_context"] = snapshot
        if cls._web_context_has_evidence(snapshot):
            state.device_config.pop("web_collection_error", None)
        elif snapshot.get("collection_error"):
            state.device_config["web_collection_error"] = str(snapshot["collection_error"])

        if snapshot.get("screenshot_path"):
            state.device_config["web_screenshot_path"] = str(snapshot["screenshot_path"])

    @staticmethod
    def _remember_web_target(state: "_StepRunState", device_id=None, page_id=None) -> None:
        """只保留最近一次操作目标，避免 PBX 会话与通用 WebPage 页面串线。"""
        if device_id:
            state.web_device_id = str(device_id)
            state.web_page_id = None
        elif page_id:
            state.web_page_id = str(page_id)
            state.web_device_id = None

    def _start_case_web_context_capture(
        self, test_case: TestCase, state: "_StepRunState",
    ) -> bool:
        """启动用例收尾页面证据后台任务（含全页截图），已启动则复用。"""
        if state.web_device_id is None and state.web_page_id is None:
            return False
        plugin = self.registry.get("PBXWeb")
        capture = getattr(plugin, "capture_context", None)
        if not callable(capture):
            return False
        pending = self._pending_web_context_registry()
        key = id(state)
        if key in pending:
            return True
        started = time.time()
        task = asyncio.create_task(
            self._run_case_web_context_capture(capture, test_case, state),
            name=f"pbx-case-end-capture:{getattr(test_case, 'case_id', '')}",
        )
        pending[key] = (task, test_case, state, started)
        return True

    def _pending_web_context_registry(self) -> dict[int, tuple]:
        registry = getattr(self, "_pending_case_web_contexts", None)
        if registry is None:
            registry = {}
            self._pending_case_web_contexts = registry
        return registry

    async def _run_case_web_context_capture(
        self, capture, test_case: TestCase, state: "_StepRunState",
    ) -> tuple[object, float]:
        """后台执行用例收尾页面证据采集（DOM 快照 + 全页截图，命名/内容不变）。"""
        started = time.time()
        try:
            web_context = await capture(
                device_id=state.web_device_id,
                page_id=state.web_page_id,
                action="case_end",
                name=f"{test_case.case_id}_case_end",
            )
        except Exception as exc:
            logger.warning("PBXWeb case-end context capture failed: %s", exc)
            web_context = {"action": "case_end", "collection_error": str(exc)}
        return web_context, time.time() - started

    def _record_case_web_context(
        self, test_case: TestCase, state: "_StepRunState",
        web_context, duration: float,
    ) -> None:
        if not isinstance(web_context, dict):
            return
        self._store_web_context(state, web_context, "case_end")
        state.step_results.append({
            "step": "case_web_context",
            "action": "pbx_capture_context",
            "status": "passed",
            "duration": duration,
            "params": {
                "device_id": state.web_device_id,
                "page_id": state.web_page_id,
            },
            "web_context": web_context,
            "data": {"web_context": web_context},
        })

    async def _finish_pending_case_web_context(self, entry) -> None:
        task, test_case, state, started = entry
        try:
            web_context, duration = await task
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            try:
                await task
            except BaseException:
                pass
            raise
        except Exception as exc:
            logger.warning("PBXWeb case-end context capture failed: %s", exc)
            web_context = {"action": "case_end", "collection_error": str(exc)}
            duration = time.time() - started
        except BaseException:
            if not task.done():
                task.cancel()
            try:
                await task
            except BaseException:
                pass
            raise
        self._record_case_web_context(test_case, state, web_context, duration)

    async def _harvest_case_web_context(self, state: "_StepRunState") -> None:
        """显式收割指定用例状态的收尾页面证据后台任务（幂等）。"""
        pending = getattr(self, "_pending_case_web_contexts", None)
        if not pending:
            return
        entry = pending.pop(id(state), None)
        if entry is not None:
            await self._finish_pending_case_web_context(entry)

    async def _harvest_pending_case_web_contexts(
        self, test_case: TestCase, device_config: dict,
    ) -> None:
        """收割当前用例的收尾页面证据后台任务，保证任务不悬挂、异常有兜底。"""
        pending = getattr(self, "_pending_case_web_contexts", None)
        if not pending:
            return
        keys = [
            key
            for key, (_task, pending_case, pending_state, _started) in pending.items()
            if pending_case is test_case
            and (
                pending_state.device_config is device_config
                or pending_state.device_config == device_config
            )
        ]
        for key in keys:
            entry = pending.pop(key, None)
            if entry is not None:
                await self._finish_pending_case_web_context(entry)

    async def _capture_plugin_web_context(
        self,
        plugin,
        plugin_name: str,
        action: str,
        params: dict,
        result_data,
        state: "_StepRunState",
    ):
        """优先消费插件返回的结构化快照；旧/非字典结果回退到显式采集。"""
        if plugin_name != "PBXWeb":
            return result_data, None

        device_id = params.get("device_id")
        page_id = params.get("page_id")
        if isinstance(result_data, dict):
            device_id = result_data.get("device_id") or device_id
            page_id = result_data.get("page_id") or page_id
        self._remember_web_target(state, device_id=device_id, page_id=page_id)

        web_context = result_data.get("web_context") if isinstance(result_data, dict) else None
        if not isinstance(web_context, dict):
            capture = getattr(plugin, "capture_context", None)
            if callable(capture):
                capture_kwargs = {
                    "device_id": device_id,
                    "page_id": page_id,
                    "action": action,
                }
                if action in {"screenshot", "pbx_screenshot"} and isinstance(result_data, dict):
                    screenshot_path = result_data.get("screenshot_path") or result_data.get("path")
                    if screenshot_path:
                        capture_kwargs["screenshot_path"] = screenshot_path
                try:
                    web_context = await capture(**capture_kwargs)
                except Exception as exc:
                    logger.warning("PBXWeb context capture failed (action=%s): %s", action, exc)
                    web_context = {"action": action, "collection_error": str(exc)}
            if isinstance(result_data, dict) and isinstance(web_context, dict):
                result_data = {**result_data, "web_context": web_context}

        if isinstance(web_context, dict):
            session_id = str(web_context.get("session_id") or "")
            if session_id.startswith("pbx-session:"):
                if not device_id:
                    self._remember_web_target(
                        state, device_id=session_id.removeprefix("pbx-session:")
                    )
            elif web_context.get("page_id") and not page_id:
                self._remember_web_target(state, page_id=web_context["page_id"])
            self._store_web_context(state, web_context, action)
        return result_data, web_context

    async def _capture_case_web_context(self, test_case: TestCase, state: "_StepRunState") -> None:
        """用例收尾采集最终页面；无 PBXWeb 目标或采集能力时不制造额外结果。

        采集/全页截图放到后台 asyncio 任务，立即返回与后续抓包停止/PBX 日志收尾
        重叠；任务由 _finalize_pbx_log 的显式收割点统一 await、异常兜底并写回
        与改造前完全一致的 web_context / screenshot_path / step_results。
        """
        self._start_case_web_context_capture(test_case, state)

    async def _collect_all_signal_events(
        self, test_case: TestCase, state: "_StepRunState", context: TestContext,
    ) -> None:
        """收尾前采集主被叫双方的 SIP 事件（含 pjsua2 DTMF），供验证器使用。"""
        plugin = self.registry.get("SipTerminal")
        if plugin is None:
            logger.warning("collect_all_signal_events: SipTerminal plugin unavailable")
            return
        slots = (getattr(test_case, "steps", None) or {}).get("slots") or {}
        caller = slots.get("caller") if isinstance(slots.get("caller"), dict) else {}
        callee = slots.get("callee") if isinstance(slots.get("callee"), dict) else {}
        ua_ids = {
            str(caller.get("number") or getattr(test_case, "caller_number", "") or ""),
            str(callee.get("number") or getattr(test_case, "callee_number", "") or ""),
        }
        ua_ids.discard("")
        collected = state.device_config.setdefault("ua_signal_events", {})
        for ua_id in ua_ids:
            try:
                result = await plugin.execute("get_signal_events", ua_id=ua_id)
            except Exception as exc:
                logger.debug("collect signal events failed for %s: %s", ua_id, exc)
                continue
            # FUNC-036：plugin 返回键为 signal_events，需兼容两种键名
            events = (
                result.get("signal_events") or result.get("events")
                if isinstance(result, dict) else result
            )
            if isinstance(result, dict):
                ua_digits = result.get("dtmf_digits") or []
                # 只取一份权威收号序列（优先 dtmf_digits，缺失时回退事件里的 dtmf）；
                # 且 state/context 可能指向同一 device_config dict，避免重复 extend
                # 造成 "1234" 变 "12341234"。
                digits = list(ua_digits)
                if not digits and isinstance(events, list):
                    digits = [
                        str(ev.get("digit"))
                        for ev in events
                        if isinstance(ev, dict) and ev.get("state") == "dtmf" and ev.get("digit")
                    ]
                if digits:
                    digits = [str(d) for d in digits if d]
                    targets = [state.device_config]
                    if context.device_config is not state.device_config:
                        targets.append(context.device_config)
                    for target in targets:
                        target.setdefault("dtmf_digits", []).extend(digits)
                    logger.info("Collected UA DTMF digits from %s: %s", ua_id, digits)
            if isinstance(events, list) and events:
                collected[ua_id] = events
            else:
                logger.info("No signal events for %s during final collection", ua_id)

    async def _persist_evidence(
        self,
        context: TestContext,
        test_case: TestCase,
        result,
        verify_result: Optional[dict],
    ) -> None:
        """把验证器明细落库为 result_evidence（失败不影响用例结论）。

        R-06：内联行同时写入 digest/sha256/size_bytes/mime_type/storage 元数据，
        与 EvidenceStore 的 canonical JSON 摘要口径一致；大 payload 可后续用
        ``scripts/evidence_backfill.py --apply --offload`` 迁出到对象存储。
        """
        try:
            import hashlib
            import json

            from app.models.result_evidence import ResultEvidence

            details = verify_result.get("details") if isinstance(verify_result, dict) else None
            if not isinstance(details, list) or not details:
                return
            rows: list[ResultEvidence] = []
            for item in details:
                if not isinstance(item, dict):
                    continue
                verifier = str(item.get("verifier") or item.get("name") or "unknown")
                canonical = json.dumps(
                    item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
                ).encode("utf-8")
                digest = hashlib.sha256(canonical).hexdigest()
                rows.append(
                    ResultEvidence(
                        result_id=getattr(result, "id", None),
                        execution_id=context.execution_id,
                        test_case_id=test_case.id,
                        assertion_id=verifier[:80],
                        assertion_type=verifier[:30],
                        status=str(item.get("status") or "inconclusive")[:20],
                        source="verifier",
                        payload=item,
                        digest=digest,
                        sha256=digest,
                        size_bytes=len(canonical),
                        mime_type="application/json",
                        storage="inline",
                        uri=None,
                    )
                )
            if rows:
                # 用保存点隔离证据写入：失败只回滚本次插入，不污染主事务。
                async with context.repos.session.begin_nested():
                    context.repos.session.add_all(rows)
        except Exception as exc:  # 证据写入失败不能改变用例判定
            logger.warning("写入 result_evidence 失败（不影响用例结论）: %s", exc)

