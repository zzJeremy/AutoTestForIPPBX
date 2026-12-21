#!/usr/bin/env python3
"""按业务 case_id 触发 AssertionEngine 真机回归，并归档 API 原始报告。

脚本只读取 test_cases 的业务 ID 映射，不自行预约/释放设备租约，也不修改设备配置。
真机执行前必须由操作者按 docs/testing/sessions/2026-11-30-assertion-engine-live-plan.md
完成预约、基线记录和恢复准备。

用法：
  python scripts/verify_assertion_engine_live.py \
    --device-id 1 --case-ids TC-CALL-001 TC-CALL-003

退出码：0=全部用例 passed；1=存在 failed/inconclusive/skipped 或批次未通过；
2=参数、环境、API、报告完整性或执行状态错误。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    import httpx
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine
except ImportError as exc:
    print("ERROR: 缺少 httpx/sqlalchemy 运行依赖，请使用项目 venv。", file=sys.stderr)
    raise SystemExit(2) from exc

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _scriptlib import (  # noqa: E402
    ScriptError,
    api_json,
    auth_headers,
    cli_main,
    create_run_dir,
    envelope_data,
    normalize_base_url,
    poll_status,
    positive_float,
    require_positive_int,
    write_json,
)

_api_json = api_json
_auth_headers = auth_headers
_normalize_base_url = normalize_base_url
_positive_float = positive_float

try:
    from app.config import get_settings  # noqa: E402
    from app.models.test_case import TestCase  # noqa: E402
except ImportError as exc:
    print("ERROR: 应用模块导入失败，请检查项目依赖与 Python 环境。", file=sys.stderr)
    raise SystemExit(2) from exc

API_REQUEST_TIMEOUT = 30.0
DB_QUERY_TIMEOUT = 30.0
CASE_STATUSES = frozenset({"passed", "failed", "error", "skipped", "inconclusive", "timeout"})
CASE_ERROR_STATUSES = frozenset({"error", "timeout", "missing", "unknown"})
_DB_URL_RE = re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb)(?:\+[a-z0-9_]+)?://[^\s]+")


def _normalize_case_ids(values: list[str]) -> list[str]:
    case_ids: list[str] = []
    for value in values:
        case_ids.extend(part.strip() for part in value.split(",") if part.strip())
    if not case_ids:
        raise ValueError("至少需要一个业务 case_id")
    duplicates = sorted(case_id for case_id, count in Counter(case_ids).items() if count > 1)
    if duplicates:
        raise ValueError(f"业务 case_id 重复：{', '.join(duplicates)}")
    return case_ids


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8003", help="API 根地址")
    parser.add_argument("--device-id", type=int, required=True, help="被测设备数据库 ID（正整数）")
    parser.add_argument(
        "--case-ids",
        action="extend",
        nargs="+",
        required=True,
        metavar="CASE_ID",
        help="业务 case_id 列表；支持空格、逗号或重复指定该参数",
    )
    parser.add_argument("--timeout", type=_positive_float, default=1800.0, help="终态轮询总超时秒数")
    parser.add_argument("--interval", type=_positive_float, default=5.0, help="状态轮询间隔秒数")
    parser.add_argument("--output-dir", default="/tmp/opencode", help="仓库外的证据根目录")
    args = parser.parse_args(argv)
    if args.device_id < 1:
        parser.error("--device-id 必须为正整数")
    try:
        args.base_url = _normalize_base_url(args.base_url)
        args.case_ids = _normalize_case_ids(args.case_ids)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def _create_run_dir(output_dir: str) -> Path:
    return create_run_dir(output_dir, "assertion-engine-live", ROOT)


def _write_json(path: Path, payload: object) -> None:
    write_json(path, payload)


def _secret_values(settings: object) -> list[str]:
    values = [
        os.environ.get("IPPBX_AUTH_TOKEN", ""),
        os.environ.get("IPPBX_AUTH_PASSWORD", ""),
    ]
    for name in (
        "database_url",
        "ippbx_mysql_password",
        "device_db_password",
    ):
        value = getattr(settings, name, "")
        if isinstance(value, str) and value:
            values.append(value)
    database_url = getattr(settings, "database_url", "")
    if isinstance(database_url, str) and database_url:
        password = urlsplit(database_url).password
        if password:
            values.append(unquote(password))
    return sorted({value for value in values if value}, key=len, reverse=True)


def _redact(value: object, secrets: list[str]) -> str:
    text = "-" if value is None or value == "" else str(value)
    text = _DB_URL_RE.sub("<redacted-database-url>", text)
    for secret in secrets:
        text = text.replace(secret, "***")
    return " ".join(text.split())[:1000]


async def _resolve_case_ids(case_ids: list[str]) -> tuple[dict[str, int], list[str]]:
    """仅 SELECT test_cases.id/case_id；不创建 session 容器、不提交事务。"""
    try:
        settings = get_settings()
    except Exception as exc:
        raise ScriptError("应用 settings 读取失败；请检查环境变量与配置文件（不回显连接信息）") from exc
    database_url = getattr(settings, "database_url", "")
    if not isinstance(database_url, str) or not database_url:
        raise ScriptError("未配置 IPPBX_DATABASE_URL/settings.database_url，拒绝查询不确定的数据库")

    engine = None
    try:
        engine = create_async_engine(database_url)
        async with engine.connect() as connection:
            result = await connection.execute(
                select(TestCase.id, TestCase.case_id).where(TestCase.case_id.in_(case_ids))
            )
            rows = list(result.all())
    except Exception as exc:
        raise ScriptError("test_cases 只读查询失败；请检查数据库/驱动/权限（不回显连接信息）") from exc
    finally:
        if engine is not None:
            await engine.dispose()

    found: dict[str, int] = {}
    for row in rows:
        business_id = str(row.case_id)
        numeric_id = int(row.id)
        if business_id in found and found[business_id] != numeric_id:
            raise ScriptError(f"业务 case_id 对应多个数字 ID：{business_id}")
        found[business_id] = numeric_id
    missing = [case_id for case_id in case_ids if case_id not in found]
    if missing:
        raise ScriptError(f"test_cases 中不存在业务 case_id：{', '.join(missing)}")
    return {case_id: found[case_id] for case_id in case_ids}, _secret_values(settings)


def _envelope_data(payload: dict, expected_type: type, endpoint: str) -> object:
    return envelope_data(payload, expected_type, endpoint, "（响应正文已归档，不打印敏感详情）")


def _submitted_execution(payload: dict, expected_cases: int) -> tuple[int, str]:
    data = _envelope_data(payload, dict, "POST /api/test/run")
    execution_id = data.get("execution_id")
    batch_id = data.get("batch_id")
    if isinstance(execution_id, bool) or not isinstance(execution_id, int) or execution_id < 1:
        raise ScriptError("POST /api/test/run 未返回有效 execution_id")
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise ScriptError("POST /api/test/run 未返回有效 batch_id")
    total = data.get("total_cases")
    if total is not None and total != expected_cases:
        raise ScriptError("POST /api/test/run 的 total_cases 与提交用例数不一致")
    return execution_id, batch_id


def _positive_int(value: object) -> int:
    return require_positive_int(value, "报告中的数字 ID")


async def _poll_status(
    client: httpx.AsyncClient,
    execution_id: int,
    batch_id: str,
    headers: dict[str, str],
    interval: float,
    last_status: dict,
) -> dict:
    return await poll_status(
        client,
        execution_id,
        batch_id,
        headers,
        interval,
        last_status,
        marker_fields=("progress", "passed", "failed", "errors", "skipped", "total"),
        fallback_message="提示：当前状态 API 使用 batch_id，已从 execution_id 路由回退。",
    )
def _summarize_cases(
    detail: dict,
    evidence: dict,
    case_lookup: dict[str, int],
    secrets: list[str],
) -> list[dict]:
    detail_data = _envelope_data(detail, dict, "GET /api/report/detail")
    results = detail_data.get("results")
    if not isinstance(results, list):
        raise ScriptError("GET /api/report/detail 的 data.results 必须是数组")
    evidence_items = _envelope_data(evidence, list, "GET /api/report/evidence")
    id_to_business = {numeric_id: business_id for business_id, numeric_id in case_lookup.items()}
    results_by_case: dict[int, list[dict]] = defaultdict(list)
    evidence_by_case: dict[int, list[dict]] = defaultdict(list)

    for result in results:
        if not isinstance(result, dict):
            raise ScriptError("报告详情包含非对象结果")
        numeric_id = _positive_int(result.get("test_case_id"))
        if numeric_id not in id_to_business:
            raise ScriptError("报告详情包含本次未提交的用例结果")
        reported_business_id = result.get("case_id")
        if reported_business_id is not None and str(reported_business_id) != id_to_business[numeric_id]:
            raise ScriptError("报告详情中的 case_id 与数字 ID 映射不一致")
        _positive_int(result.get("id"))
        results_by_case[numeric_id].append(result)

    for item in evidence_items:
        if not isinstance(item, dict):
            raise ScriptError("报告证据包含非对象记录")
        numeric_id = _positive_int(item.get("test_case_id"))
        if numeric_id not in id_to_business:
            raise ScriptError("报告证据包含本次未提交的用例")
        evidence_by_case[numeric_id].append(item)

    summaries: list[dict] = []
    for business_id, numeric_id in case_lookup.items():
        case_results = results_by_case.get(numeric_id, [])
        if case_results:
            # 报告按结果 ID 倒序返回；取最大 ID 的用例终态，避免把重试前的失败当成最终状态。
            final_result = max(case_results, key=lambda row: int(row["id"]))
            status = str(final_result.get("status", "unknown")).lower()
            if status not in CASE_STATUSES:
                raise ScriptError(f"报告返回未知用例状态：{_redact(status, secrets)}")
            error = _redact(final_result.get("error_message"), secrets)
            result_id = int(final_result["id"])
        else:
            status = "missing"
            error = "报告缺少该用例的最终结果"
            result_id = None
        case_evidence = evidence_by_case.get(numeric_id, [])
        evidence_statuses = Counter(
            _redact(str(item.get("status", "unknown")).lower(), secrets) for item in case_evidence
        )
        summaries.append(
            {
                "case_id": business_id,
                "test_case_id": numeric_id,
                "result_id": result_id,
                "status": status,
                "error": error,
                "evidence_count": len(case_evidence),
                "evidence_status_counts": dict(sorted(evidence_statuses.items())),
            }
        )
    return summaries


def _exit_code(execution_status: str, cases: list[dict]) -> int:
    if execution_status in {"error", "cancelled", "timeout"}:
        return 2
    if any(case["status"] in CASE_ERROR_STATUSES for case in cases):
        return 2
    if any(case["status"] != "passed" for case in cases):
        return 1
    return 0 if execution_status == "passed" else 1


def _print_summary(execution_id: int, batch_id: str, execution_status: str, cases: list[dict], run_dir: Path) -> None:
    print("\n用例结果：")
    for case in cases:
        evidence_statuses = (
            ",".join(f"{status}={count}" for status, count in case["evidence_status_counts"].items()) or "none"
        )
        print(
            f"- {case['case_id']} (id={case['test_case_id']}): "
            f"status={case['status']}; error={case['error']}; "
            f"evidence={case['evidence_count']} [{evidence_statuses}]"
        )
    totals = Counter(case["status"] for case in cases)
    rendered = ", ".join(f"{status}={count}" for status, count in sorted(totals.items()))
    print(f"批次: execution_id={execution_id} batch_id={batch_id} status={execution_status}")
    print(f"用例汇总: {rendered}")
    print(f"证据目录: {run_dir}")


async def run(args: argparse.Namespace) -> int:
    run_dir = _create_run_dir(args.output_dir)
    print(f"证据目录: {run_dir}", flush=True)
    try:
        case_lookup, secrets = await asyncio.wait_for(_resolve_case_ids(args.case_ids), timeout=DB_QUERY_TIMEOUT)
    except asyncio.TimeoutError as exc:
        raise ScriptError("test_cases 只读查询超时；未提交任何测试执行") from exc
    resolved = ", ".join(f"{business_id}->{numeric_id}" for business_id, numeric_id in case_lookup.items())
    print(f"业务 case_id 解析: {resolved}", flush=True)

    notes = (
        "AssertionEngine live regression; "
        f"device_id={args.device_id}; case_ids={','.join(args.case_ids)}; "
        f"created_at={datetime.now(timezone.utc).isoformat()}"
    )
    request_body = {
        "test_case_ids": list(case_lookup.values()),
        "device_id": args.device_id,
        "triggered_by": "assertion_engine_live",
        "notes": notes,
    }
    _write_json(run_dir / "run-request.json", request_body)

    async with httpx.AsyncClient(
        base_url=args.base_url,
        timeout=API_REQUEST_TIMEOUT,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        headers = await _auth_headers(client)
        submitted = await _api_json(client, "POST", "/api/test/run", json_body=request_body, headers=headers)
        _write_json(run_dir / "run.json", submitted)
        execution_id, batch_id = _submitted_execution(submitted, len(case_lookup))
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
            raise ScriptError(
                f"轮询超时（{args.timeout:g}s）；后台执行可能仍在运行，请保留预约并按恢复计划处理"
            ) from exc
        _write_json(run_dir / "status-final.json", final_status)
        status_data = final_status.get("data", final_status)
        execution_status = str(status_data.get("status", "unknown")).lower()

        detail = await _api_json(client, "GET", f"/api/report/detail/{execution_id}", headers=headers)
        _write_json(run_dir / "report-detail.json", detail)
        evidence = await _api_json(client, "GET", f"/api/report/evidence/{execution_id}", headers=headers)
        _write_json(run_dir / "report-evidence.json", evidence)

    cases = _summarize_cases(detail, evidence, case_lookup, secrets)
    exit_code = _exit_code(execution_status, cases)
    summary = {
        "execution_id": execution_id,
        "batch_id": batch_id,
        "execution_status": execution_status,
        "exit_code": exit_code,
        "cases": cases,
        "totals": dict(sorted(Counter(case["status"] for case in cases).items())),
    }
    _write_json(run_dir / "summary.json", summary)
    _print_summary(execution_id, batch_id, execution_status, cases, run_dir)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    return cli_main(argv, parse_args, run, render_error=lambda exc: _redact(exc, []))


if __name__ == "__main__":
    raise SystemExit(main())
