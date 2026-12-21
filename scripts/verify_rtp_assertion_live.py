#!/usr/bin/env python3
"""RTP 断言真机验收：触发 IP-IP 呼叫并独立校验 result_evidence 中的 RTP 计数。

默认以 ACTIVE ``TC-SCN-001`` 为只读源，在内存编译 ``call.ip_to_ip`` 验收 spec，
再通过正式 API 创建本次运行独有的 structured-v1 临时载体。临时载体显式启用
RTP 采样；执行结束后读取最终 result 的 ``result_evidence``，用内存中的 required
RTP assertion 校验双向、零包和丢包率。源用例不变，设备配置不变。

脚本不 acquire/release 设备预约，也不操作设备配置。live 模式在创建/执行前强制
调用 atip 的只读预约门禁；Worker 仍通过正式执行管线获取数据库资源租约并落证据。

用法（实际执行前必须由操作者预约，见同名 live-plan 文档）::

    venv/bin/python scripts/verify_rtp_assertion_live.py \
      --device-id 1 --device-ip 198.51.100.6 \
      --lease-agent rtp-assertion-live --source-case-id TC-SCN-001

离线复验已归档证据（不触发呼叫、不创建/删除用例）::

    venv/bin/python scripts/verify_rtp_assertion_live.py --mode evidence-only \
      --execution-id 123 --result-id 456 --output-dir /tmp/opencode

退出码：0=RTP 验收通过且清理成功；1=执行完成但用例/RTP 证据未通过；
2=参数、预约、API、报告完整性、执行 error/cancelled/timeout 或清理失败。
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import sys
import uuid
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
    import httpx
except ImportError as exc:
    print("ERROR: 缺少 httpx 运行依赖，请使用项目 venv。", file=sys.stderr)
    raise SystemExit(2) from exc

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _scriptlib import (  # noqa: E402
    ApiError,
    ScriptError,
    api_json,
    auth_headers,
    cli_main,
    create_run_dir,
    envelope_data,
    normalize_base_url,
    poll_status,
    positive_float,
    positive_int,
    ratio,
    require_positive_int,
    sanitize,
    validate_output_dir,
    write_json,
)

_api_json = api_json
_auth_headers = auth_headers
_api_data = envelope_data
_normalize_base_url = normalize_base_url
_poll_status = poll_status
_positive_float = positive_float
_positive_int = positive_int
_ratio = ratio
_positive_object_id = require_positive_int

try:
    from app.services.assertion_engine import AssertionEngine  # noqa: E402
    from app.services.case_spec_service import compile_spec  # noqa: E402
    from atip.lease import LeaseError  # noqa: E402
    from atip.lease import require as require_device_lease
except ImportError as exc:
    print("ERROR: 应用模块导入失败，请检查项目依赖与 Python 环境。", file=sys.stderr)
    raise SystemExit(2) from exc

API_TIMEOUT = 30.0
CASE_STATUSES = frozenset({"passed", "failed", "error", "skipped", "inconclusive", "timeout"})
CASE_ERROR_STATUSES = frozenset({"error", "timeout"})
RTP_COUNTERS = ("packets_sent", "packets_received", "packets_lost")
OWNER = "rtp-assertion-live"
_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "credential",
        "credentials",
        "db_password",
        "sip_password",
        "ssh_password",
        "web_password",
        "private_key",
    }
)


def _talk_duration(value: str) -> int:
    parsed = _positive_int(value)
    if parsed > 120:
        raise argparse.ArgumentTypeError("通话保持时间不得超过 120 秒")
    return parsed


def _device_ip(value: str) -> str:
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是有效 IPv4/IPv6 地址") from exc


def _validate_output_dir(value: str) -> str:
    return validate_output_dir(value, ROOT, "--output-dir 必须位于仓库之外，禁止把真机证据写进仓库")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("live", "evidence-only"), default="live")
    parser.add_argument("--base-url", default="http://localhost:8003", help="API 根地址")
    parser.add_argument("--device-id", type=_positive_int, help="平台设备数字 ID（live 必填）")
    parser.add_argument("--device-ip", type=_device_ip, help="外部预约设备 IP（live 必填）")
    parser.add_argument("--lease-agent", default=os.environ.get("ATIP_AGENT", OWNER))
    parser.add_argument("--source-case-id", default="TC-SCN-001", help="只读 ACTIVE call.ip_to_ip 源用例")
    parser.add_argument("--talk-duration", type=_talk_duration, default=8, help="临时用例通话保持秒数")
    parser.add_argument("--min-packets-sent", type=_positive_int, default=1)
    parser.add_argument("--min-packets-received", type=_positive_int, default=1)
    parser.add_argument("--max-loss-ratio", type=_ratio, default=0.05)
    parser.add_argument("--timeout", type=_positive_float, default=900.0, help="终态轮询总超时秒数")
    parser.add_argument("--interval", type=_positive_float, default=5.0, help="状态轮询间隔秒数")
    parser.add_argument("--output-dir", default="/tmp/opencode", help="仓库外证据根目录")
    parser.add_argument("--execution-id", type=_positive_int, help="evidence-only 必填")
    parser.add_argument("--result-id", type=_positive_int, help="evidence-only 必填")
    parser.add_argument(
        "--keep-platform-records",
        action="store_true",
        help="保留临时执行/用例供 API 审计；默认在证据落盘后删除",
    )
    args = parser.parse_args(argv)
    if not args.lease_agent.strip():
        parser.error("--lease-agent 不能为空")
    args.lease_agent = args.lease_agent.strip()
    args.source_case_id = args.source_case_id.strip()
    if not args.source_case_id:
        parser.error("--source-case-id 不能为空")
    try:
        args.base_url = _normalize_base_url(args.base_url)
        args.output_dir = _validate_output_dir(args.output_dir)
    except ValueError as exc:
        parser.error(str(exc))
    if args.mode == "live":
        if args.device_id is None or args.device_ip is None:
            parser.error("live 模式必须同时提供 --device-id 和 --device-ip")
    elif args.execution_id is None or args.result_id is None:
        parser.error("evidence-only 模式必须同时提供 --execution-id 和 --result-id")
    return args


def _sanitize(value: Any) -> Any:
    return sanitize(value, _SENSITIVE_KEYS)


def _create_run_dir(output_dir: str) -> Path:
    return create_run_dir(output_dir, "rtp-assertion-live", ROOT)


def _write_json(path: Path, payload: object) -> None:
    write_json(path, payload, _sanitize)


def _check_lease(device_ip: str, agent: str) -> dict:
    try:
        info = require_device_lease(device_ip, agent)
    except LeaseError as exc:
        raise ScriptError(f"外部预约门控未通过：{exc}") from exc
    return {
        "device": info.get("device"),
        "agent": info.get("agent"),
        "expires_iso": info.get("expires_iso"),
    }


async def _device_detail(client: httpx.AsyncClient, headers: dict[str, str], device_id: int) -> dict:
    endpoint = "GET /api/device/detail"
    payload = await _api_json(client, "GET", f"/api/device/detail/{device_id}", headers=headers)
    data = _api_data(payload, dict, endpoint)
    if data.get("ip_address") is None:
        raise ScriptError("设备详情缺少 ip_address")
    return data


async def _source_case(client: httpx.AsyncClient, headers: dict[str, str], case_id: str) -> dict:
    endpoint = "GET /api/case/by-case-id"
    payload = await _api_json(
        client,
        "GET",
        f"/api/case/by-case-id/{quote(case_id, safe='')}",
        headers=headers,
    )
    data = _api_data(payload, dict, endpoint)
    _positive_object_id(data.get("id"), "源用例 id")
    if data.get("case_id") != case_id:
        raise ScriptError("源用例响应 case_id 与请求不一致")
    if data.get("status") != "已激活":
        raise ScriptError("源用例必须是已激活（ACTIVE）")
    if data.get("module") != "基本呼叫":
        raise ScriptError("源用例必须属于基本呼叫")
    if data.get("caller_interface") != "IP用户(SIP)" or data.get("callee_interface") != "IP用户(SIP)":
        raise ScriptError("源用例必须是 IP(SIP) → IP(SIP)")
    if data.get("protocol") != "SIP":
        raise ScriptError("源用例协议必须是 SIP")
    if data.get("is_concurrent") != "否":
        raise ScriptError("RTP 验收源用例不得并发")
    caller = str(data.get("caller_number") or "")
    callee = str(data.get("callee_number") or "")
    if not caller.isdigit() or not callee.isdigit() or caller == callee:
        raise ScriptError("源用例主被叫号码必须为不同的数字号码")
    return data


def _validate_source_device_bindings(source: dict, device_id: int) -> None:
    for key in ("caller_device_id", "callee_device_id"):
        value = source.get(key)
        if value not in (None, "", device_id):
            raise ScriptError(f"源用例 {key} 指向其他设备；本脚本只支持单设备 IP-IP 验收")


async def _source_slots(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    source: dict,
    talk_duration: int,
) -> dict:
    source_id = int(source["id"])
    scenario_id = source.get("scenario_id")
    spec = None
    if scenario_id:
        try:
            payload = await _api_json(client, "GET", f"/api/case/{source_id}/spec", headers=headers)
        except ApiError as exc:
            if exc.status_code != 404:
                raise
        else:
            spec = _api_data(payload, dict, "GET /api/case/{id}/spec").get("spec")
    if spec is not None:
        if not isinstance(spec, dict) or spec.get("format") != "case-spec-v2":
            raise ScriptError("源用例 spec 格式不是 case-spec-v2")
        if spec.get("scenario_id") != "call.ip_to_ip":
            raise ScriptError("源用例 spec 不是 call.ip_to_ip")
        raw_slots = spec.get("slots")
        if not isinstance(raw_slots, dict):
            raise ScriptError("源用例 spec.slots 必须是对象")
    else:
        if scenario_id not in (None, "call.ip_to_ip"):
            raise ScriptError("源用例场景不是 call.ip_to_ip")
        raw_slots = {}

    slots: dict[str, Any] = {"talk_duration": talk_duration}
    for role, number_key in (("caller", "caller_number"), ("callee", "callee_number")):
        number = str(source[number_key])
        actor = raw_slots.get(role) if isinstance(raw_slots.get(role), dict) else {}
        account = str(actor.get("account") or number)
        if str(actor.get("number") or number) != number:
            raise ScriptError(f"源 spec {role}.number 与用例号码不一致")
        if not account:
            raise ScriptError(f"源 spec {role}.account 不能为空")
        slots[role] = {"number": number, "account": account}
    return slots


def _rtp_requirement(args: argparse.Namespace) -> dict:
    return {
        "min_packets_sent": args.min_packets_sent,
        "min_packets_received": args.min_packets_received,
        "bidirectional": True,
        "max_loss_ratio": args.max_loss_ratio,
    }


def _build_acceptance_spec(args: argparse.Namespace, slots: dict, case_id: str) -> dict:
    try:
        spec = compile_spec(
            "call.ip_to_ip",
            slots,
            assertions=[{"id": "rtp_acceptance", "type": "rtp", "require": _rtp_requirement(args)}],
        )
    except (KeyError, ValueError) as exc:
        raise ScriptError(f"内存 case-spec 编译失败：{type(exc).__name__}") from exc
    # compile_spec 的 evidence 来自模板；独立验收模式在内存中显式把 RTP 设为 required。
    spec["case_id"] = case_id
    spec["evidence"] = {"required": ["rtp_acceptance"], "optional": []}
    spec["review_status"] = "approved"
    spec["needs_review"] = False
    return spec


def _new_temp_case_id() -> str:
    return f"TC-RTP-{uuid.uuid4().int % 10**12:012d}"


def _create_case_payload(args: argparse.Namespace, source: dict, spec: dict, run_id: str) -> dict:
    # compiled.steps 带执行期 plugin 字段；structured-v1 API 只接受 DSL 字段。
    steps = [{key: value for key, value in step.items() if key != "plugin"} for step in spec["compiled"]["steps"]]
    timeout = max(int(source.get("timeout_sec") or 60), args.talk_duration + 30)
    return {
        "case_id": spec["case_id"],
        "case_name": f"RTP assertion live from {source['case_id']}",
        "module": source["module"],
        "sub_function": "RTP双向媒体验收",
        "priority": source.get("priority") or "P1",
        "case_type": source.get("case_type") or "功能测试",
        "device_model": source.get("device_model") or "全系列",
        "board_type": source.get("board_type"),
        "caller_interface": "IP用户(SIP)",
        "callee_interface": "IP用户(SIP)",
        "trunk_direction": source.get("trunk_direction"),
        "protocol": "SIP",
        "access_mode": source.get("access_mode") or "SIP终端注册",
        "dtmf_mode": source.get("dtmf_mode"),
        "caller_number": source["caller_number"],
        "callee_number": source["callee_number"],
        "caller_device_id": source.get("caller_device_id"),
        "callee_device_id": source.get("callee_device_id"),
        "precondition": "操作者已预约目标设备；源用例只读；禁止修改设备配置",
        "test_steps": "\n".join(
            f"{index}. {step.get('description') or step.get('name')}" for index, step in enumerate(steps, 1)
        ),
        "steps_structured": steps,
        "expected_result": "呼叫建立并保持后，双向 RTP 包计数大于 0，丢包率不超过阈值",
        "verify_points": (
            f"packets_sent>={args.min_packets_sent}; packets_received>={args.min_packets_received}; "
            f"bidirectional=true; max_loss_ratio<={args.max_loss_ratio}"
        ),
        "verify_method": "话机状态,SIP信令,RTP媒体",
        "timeout_sec": timeout,
        "retry_count": 0,
        "is_concurrent": "否",
        "need_capture": "是",
        "status": "已激活",
        "designer": OWNER,
        "create_date": date.today().isoformat(),
        "update_date": date.today().isoformat(),
        "remark": f"owner={OWNER}; run_id={run_id}; source={source['case_id']}",
    }


async def _create_temp_case(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    payload: dict,
    run_id: str,
) -> dict:
    endpoint = "POST /api/case/create"
    response = await _api_json(client, "POST", "/api/case/create", json_body=payload, headers=headers)
    data = _api_data(response, dict, endpoint)
    case_id = _positive_object_id(data.get("id"), "临时用例 id")
    if data.get("case_id") != payload["case_id"]:
        raise ScriptError("临时用例创建响应 case_id 与请求不一致")
    return {"id": case_id, "case_id": payload["case_id"], "run_id": run_id}


def _submitted_execution(payload: dict) -> tuple[int, str]:
    data = _api_data(payload, dict, "POST /api/test/run")
    execution_id = _positive_object_id(data.get("execution_id"), "execution_id")
    batch_id = data.get("batch_id")
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise ScriptError("POST /api/test/run 未返回有效 batch_id")
    if data.get("total_cases") not in (None, 1):
        raise ScriptError("POST /api/test/run 的 total_cases 必须为 1")
    return execution_id, batch_id


def _select_final_result(detail: dict, execution_id: int, test_case_id: int) -> dict:
    data = _api_data(detail, dict, "GET /api/report/detail")
    results = data.get("results")
    if not isinstance(results, list):
        raise ScriptError("报告详情 data.results 必须是数组")
    candidates: list[dict] = []
    for result in results:
        if not isinstance(result, dict):
            raise ScriptError("报告详情包含非对象结果")
        if result.get("test_case_id") != test_case_id:
            continue
        if result.get("execution_id") not in (None, execution_id):
            raise ScriptError("报告结果 execution_id 与目标执行不一致")
        _positive_object_id(result.get("id"), "报告结果 id")
        candidates.append(result)
    if not candidates:
        raise ScriptError("报告详情缺少目标用例结果")
    final = max(candidates, key=lambda item: int(item["id"]))
    status = str(final.get("status", "")).lower()
    if status not in CASE_STATUSES:
        raise ScriptError("报告返回未知用例状态")
    return final


def _rtp_payload_stats(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    for container in (payload, payload.get("rtp_stats"), payload.get("details")):
        if isinstance(container, dict) and any(field in container for field in RTP_COUNTERS):
            return dict(container)
    return None


def _extract_rtp_evidence(
    evidence: dict,
    *,
    execution_id: int,
    result_id: int,
    test_case_id: int,
) -> dict:
    items = _api_data(evidence, list, "GET /api/report/evidence")
    if len(items) >= 5000:
        raise ScriptError("证据接口达到 5000 条上限，无法确认 RTP 证据完整性")
    candidates: list[tuple[int, dict, dict]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ScriptError("报告证据包含非对象记录")
        if item.get("execution_id") != execution_id:
            raise ScriptError("证据 execution_id 与目标执行不一致")
        if item.get("result_id") != result_id:
            raise ScriptError("证据 result_id 与目标最终结果不一致")
        if item.get("test_case_id") != test_case_id:
            raise ScriptError("证据 test_case_id 与目标用例不一致")
        assertion_type = str(item.get("assertion_type") or "").lower()
        assertion_id = str(item.get("assertion_id") or "").lower()
        payload = item.get("payload")
        payload_type = str(payload.get("assertion_type") or "").lower() if isinstance(payload, dict) else ""
        if assertion_type != "rtp" and assertion_id != "rtp" and payload_type != "rtp":
            continue
        stats = _rtp_payload_stats(payload)
        if stats is not None:
            evidence_id = _positive_object_id(item.get("id"), "证据 id")
            candidates.append((evidence_id, item, stats))
    if not candidates:
        return {
            "verifier_status": "missing",
            "assertion_status": "inconclusive",
            "message": "最终 result 的 result_evidence 中缺少可判读 rtp_stats",
            "rtp_stats": None,
            "checks": [],
        }
    _, selected, stats = max(candidates, key=lambda item: item[0])
    return {
        "verifier_status": str(selected.get("status") or "unknown").lower(),
        "assertion_status": "pending",
        "message": str(selected.get("payload", {}).get("message") or "")
        if isinstance(selected.get("payload"), dict)
        else "",
        "rtp_stats": stats,
        "checks": [],
        "evidence_id": max(candidates, key=lambda item: item[0])[0],
    }


def _evaluate_rtp(args: argparse.Namespace, slots: dict, case_id: str, extracted: dict) -> dict:
    stats = extracted.get("rtp_stats")
    if not isinstance(stats, dict):
        return extracted
    spec = _build_acceptance_spec(args, slots, case_id)
    results = AssertionEngine().evaluate(spec, {"rtp_stats": stats})
    if len(results) != 1:
        raise ScriptError("内存 RTP assertion 未产生唯一结果")
    result = results[0]
    checks = result.details.get("checks") if isinstance(result.details, dict) else []
    extracted["assertion_status"] = result.status
    extracted["message"] = result.message
    extracted["checks"] = checks if isinstance(checks, list) else []
    sent = stats.get("packets_sent")
    lost = stats.get("packets_lost")
    counters_are_ints = all(isinstance(value, int) and not isinstance(value, bool) for value in (sent, lost))
    extracted["loss_ratio"] = lost / sent if counters_are_ints and sent > 0 else None
    return extracted


def _verdict(execution_status: str | None, result: dict, rtp: dict, cleanup_status: str) -> tuple[int, str]:
    if execution_status in {"error", "cancelled", "timeout"}:
        return 2, "execution_error"
    case_status = str(result.get("status") or "unknown").lower()
    if case_status in CASE_ERROR_STATUSES:
        return 2, "case_error"
    if cleanup_status == "failed":
        return 2, "cleanup_failed"
    if execution_status not in (None, "passed") or case_status != "passed":
        return 1, "case_not_passed"
    if rtp.get("verifier_status") != "passed" or rtp.get("assertion_status") != "passed":
        return 1, "rtp_not_passed"
    return 0, "passed"


async def _cleanup_case_only(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    temp_case: dict,
) -> None:
    detail_payload = await _api_json(client, "GET", f"/api/case/detail/{temp_case['id']}", headers=headers)
    detail = _api_data(detail_payload, dict, "GET /api/case/detail")
    if detail.get("case_id") != temp_case["case_id"] or detail.get("designer") != OWNER:
        raise ScriptError("临时用例所有权校验失败，拒绝删除")
    if f"run_id={temp_case['run_id']}" not in str(detail.get("remark") or ""):
        raise ScriptError("临时用例 run_id 不匹配，拒绝删除")
    await _api_json(client, "DELETE", f"/api/case/delete/{temp_case['id']}", headers=headers)


async def _cleanup_platform_records(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    batch_id: str,
    temp_case: dict,
) -> dict:
    deleted = await _api_json(client, "DELETE", f"/api/test/delete/{quote(batch_id, safe='')}", headers=headers)
    deleted_data = _api_data(deleted, dict, "DELETE /api/test/delete")
    if deleted_data.get("deleted_execution") is not True:
        raise ScriptError("临时执行删除响应未确认 deleted_execution=true")
    await _cleanup_case_only(client, headers, temp_case)
    return {"status": "purged", "deleted_execution": True, "deleted_case": True}


async def _fetch_report(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    execution_id: int,
    result_id: int,
    run_dir: Path,
) -> tuple[dict, dict]:
    detail = await _api_json(client, "GET", f"/api/report/detail/{execution_id}", headers=headers)
    _write_json(run_dir / "report-detail.json", detail)
    evidence = await _api_json(
        client,
        "GET",
        f"/api/report/evidence/{execution_id}",
        params={"result_id": result_id},
        headers=headers,
    )
    _write_json(run_dir / "report-evidence.json", evidence)
    return detail, evidence


def _print_summary(summary: dict, run_dir: Path) -> None:
    rtp = summary["rtp"]
    stats = rtp.get("rtp_stats") or {}
    print("\nRTP 验收：")
    print(f"- case_id={summary['case_id']} result_id={summary['result_id']} case_status={summary['case_status']}")
    print(
        f"- packets_sent={stats.get('packets_sent', '-')} packets_received={stats.get('packets_received', '-')} "
        f"packets_lost={stats.get('packets_lost', '-')} loss_ratio={rtp.get('loss_ratio', '-')}"
    )
    print(f"- verifier_status={rtp.get('verifier_status')} assertion_status={rtp.get('assertion_status')}")
    print(f"- cleanup={summary['cleanup_status']} verdict={summary['verdict']} exit_code={summary['exit_code']}")
    print(f"- 证据目录: {run_dir}")


async def run_live(args: argparse.Namespace, *, transport: httpx.BaseTransport | None = None) -> int:
    run_dir = _create_run_dir(args.output_dir)
    print(f"证据目录: {run_dir}", flush=True)
    run_id = uuid.uuid4().hex
    temp_case: dict | None = None
    batch_id: str | None = None
    cleanup_status = "not_created"
    try:
        async with httpx.AsyncClient(
            base_url=args.base_url,
            timeout=API_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            headers = await _auth_headers(client)
            device = await _device_detail(client, headers, args.device_id)
            if device.get("ip_address") != args.device_ip:
                raise ScriptError("--device-ip 与平台 device-id 的 ip_address 不一致")
            lease_info = _check_lease(args.device_ip, args.lease_agent)
            _write_json(run_dir / "lease-check.json", lease_info)

            source = await _source_case(client, headers, args.source_case_id)
            _validate_source_device_bindings(source, args.device_id)
            slots = await _source_slots(client, headers, source, args.talk_duration)
            temp_case_id = _new_temp_case_id()
            spec = _build_acceptance_spec(args, slots, temp_case_id)
            create_payload = _create_case_payload(args, source, spec, run_id)
            _write_json(run_dir / "acceptance-spec.json", spec)
            _write_json(run_dir / "case-create-request.json", create_payload)

            # 创建前再次确认预约仍有效；过期时不创建临时用例。
            _write_json(run_dir / "lease-check-before-create.json", _check_lease(args.device_ip, args.lease_agent))
            temp_case = await _create_temp_case(client, headers, create_payload, run_id)
            _write_json(run_dir / "case-create.json", temp_case)
            print(f"临时用例: {temp_case['case_id']} (id={temp_case['id']})", flush=True)

            # 执行前再次确认预约；失败时只清理尚未提交执行的临时用例。
            _write_json(run_dir / "lease-check-before-run.json", _check_lease(args.device_ip, args.lease_agent))
            request_body = {
                "test_case_ids": [temp_case["id"]],
                "device_id": args.device_id,
                "triggered_by": OWNER,
                "notes": (
                    f"RTP assertion live; run_id={run_id}; source={args.source_case_id}; "
                    f"talk_duration={args.talk_duration}; max_loss_ratio={args.max_loss_ratio}"
                ),
            }
            _write_json(run_dir / "run-request.json", request_body)
            submitted = await _api_json(client, "POST", "/api/test/run", json_body=request_body, headers=headers)
            _write_json(run_dir / "run.json", submitted)
            execution_id, batch_id = _submitted_execution(submitted)
            print(f"已提交: execution_id={execution_id} batch_id={batch_id}", flush=True)

            last_status: dict = {}
            try:
                final_status = await asyncio.wait_for(
                    _poll_status(client, execution_id, batch_id, headers, args.interval, last_status),
                    timeout=args.timeout,
                )
            except asyncio.TimeoutError as exc:
                if last_status:
                    _write_json(run_dir / "status-last.json", last_status)
                raise ScriptError("轮询超时；后台执行可能仍在运行，临时记录保留，必须按恢复计划处理") from exc
            _write_json(run_dir / "status-final.json", final_status)
            status_data = final_status.get("data", final_status)
            execution_status = str(status_data.get("status", "unknown")).lower()

            detail = await _api_json(client, "GET", f"/api/report/detail/{execution_id}", headers=headers)
            _write_json(run_dir / "report-detail.json", detail)
            result = _select_final_result(detail, execution_id, temp_case["id"])
            result_id = int(result["id"])
            evidence = await _api_json(
                client,
                "GET",
                f"/api/report/evidence/{execution_id}",
                params={"result_id": result_id},
                headers=headers,
            )
            _write_json(run_dir / "report-evidence.json", evidence)
            extracted = _extract_rtp_evidence(
                evidence,
                execution_id=execution_id,
                result_id=result_id,
                test_case_id=temp_case["id"],
            )
            rtp = _evaluate_rtp(args, slots, temp_case["case_id"], extracted)

            if args.keep_platform_records:
                cleanup_status = "retained_by_request"
            else:
                try:
                    cleanup = await _cleanup_platform_records(client, headers, batch_id, temp_case)
                    cleanup_status = cleanup["status"]
                    _write_json(run_dir / "cleanup.json", cleanup)
                except ScriptError as exc:
                    cleanup_status = "failed"
                    _write_json(run_dir / "cleanup.json", {"status": cleanup_status, "error": str(exc)})

            exit_code, verdict = _verdict(execution_status, result, rtp, cleanup_status)
            summary = {
                "mode": "live",
                "run_id": run_id,
                "source_case_id": args.source_case_id,
                "case_id": temp_case["case_id"],
                "test_case_id": temp_case["id"],
                "execution_id": execution_id,
                "batch_id": batch_id,
                "result_id": result_id,
                "execution_status": execution_status,
                "case_status": str(result.get("status")).lower(),
                "case_error": result.get("error_message"),
                "device_id": args.device_id,
                "device_ip": args.device_ip,
                "lease_agent": args.lease_agent,
                "thresholds": _rtp_requirement(args),
                "rtp": rtp,
                "cleanup_status": cleanup_status,
                "verdict": verdict,
                "exit_code": exit_code,
                "evidence_counts": dict(
                    Counter(
                        str(item.get("assertion_id"))
                        for item in _api_data(evidence, list, "evidence")
                        if isinstance(item, dict)
                    )
                ),
            }
            _write_json(run_dir / "summary.json", summary)
            _print_summary(summary, run_dir)
            return exit_code
    except Exception:
        # 只有在尚未提交执行时才自动删除临时用例；已提交但未终态时保留记录。
        if temp_case is not None and batch_id is None:
            try:
                async with httpx.AsyncClient(
                    base_url=args.base_url,
                    timeout=API_TIMEOUT,
                    follow_redirects=False,
                    trust_env=False,
                    transport=transport,
                ) as cleanup_client:
                    cleanup_headers = await _auth_headers(cleanup_client)
                    await _cleanup_case_only(cleanup_client, cleanup_headers, temp_case)
                    cleanup_status = "case_purged_before_run"
            except Exception:
                cleanup_status = "cleanup_failed"
        if cleanup_status == "cleanup_failed":
            _write_json(run_dir / "cleanup.json", {"status": cleanup_status, "error": "临时用例清理失败"})
        raise


async def run_evidence_only(args: argparse.Namespace, *, transport: httpx.BaseTransport | None = None) -> int:
    run_dir = _create_run_dir(args.output_dir)
    print(f"证据目录: {run_dir}", flush=True)
    async with httpx.AsyncClient(
        base_url=args.base_url,
        timeout=API_TIMEOUT,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as client:
        headers = await _auth_headers(client)
        detail, evidence = await _fetch_report(client, headers, args.execution_id, args.result_id, run_dir)
        data = _api_data(detail, dict, "GET /api/report/detail")
        results = data.get("results") if isinstance(data.get("results"), list) else []
        matches = [item for item in results if isinstance(item, dict) and item.get("id") == args.result_id]
        if len(matches) != 1:
            raise ScriptError("报告详情未唯一匹配 --result-id")
        result = matches[0]
        if result.get("execution_id") not in (None, args.execution_id):
            raise ScriptError("报告结果 execution_id 与目标执行不一致")
        test_case_id = _positive_object_id(result.get("test_case_id"), "test_case_id")
        status = str(result.get("status", "")).lower()
        if status not in CASE_STATUSES:
            raise ScriptError("报告返回未知用例状态")
        summary_data = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        execution_status = str(summary_data.get("status") or "passed").lower()
        extracted = _extract_rtp_evidence(
            evidence,
            execution_id=args.execution_id,
            result_id=args.result_id,
            test_case_id=test_case_id,
        )
        # evidence-only 没有源 spec 槽位；RTP assertion 不依赖 slots，用最小占位编译。
        slots = {
            "caller": {"number": "100001", "account": "100001"},
            "callee": {"number": "100002", "account": "100002"},
            "talk_duration": 1,
        }
        rtp = _evaluate_rtp(args, slots, str(result.get("case_id") or test_case_id), extracted)
        exit_code, verdict = _verdict(execution_status, result, rtp, "not_applicable")
        summary = {
            "mode": "evidence-only",
            "case_id": result.get("case_id"),
            "test_case_id": test_case_id,
            "execution_id": args.execution_id,
            "result_id": args.result_id,
            "execution_status": execution_status,
            "case_status": status,
            "case_error": result.get("error_message"),
            "thresholds": _rtp_requirement(args),
            "rtp": rtp,
            "cleanup_status": "not_applicable",
            "verdict": verdict,
            "exit_code": exit_code,
        }
        _write_json(run_dir / "summary.json", summary)
        _print_summary(summary, run_dir)
        return exit_code


async def run(args: argparse.Namespace, *, transport: httpx.BaseTransport | None = None) -> int:
    if args.mode == "evidence-only":
        return await run_evidence_only(args, transport=transport)
    return await run_live(args, transport=transport)


def main(argv: list[str] | None = None) -> int:
    return cli_main(argv, parse_args, run)


if __name__ == "__main__":
    raise SystemExit(main())
