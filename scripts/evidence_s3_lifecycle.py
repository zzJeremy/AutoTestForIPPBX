#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-06 S3/MinIO 证据桶生命周期（lifecycle）规则管理（默认 dry-run）。

用法：
    venv/bin/python scripts/evidence_s3_lifecycle.py --dry-run
    venv/bin/python scripts/evidence_s3_lifecycle.py --apply --days 90
    venv/bin/python scripts/evidence_s3_lifecycle.py --apply --days 30 --noncurrent-days 15
    venv/bin/python scripts/evidence_s3_lifecycle.py --get
    venv/bin/python scripts/evidence_s3_lifecycle.py --delete

行为：
- 配置复用 ``S3EvidenceStore`` 同一组环境变量（endpoint/bucket/access/secret/
  region/prefix），凭据只从环境读取，不写日志/输出；
- ``--dry-run`` 只输出计划/规则摘要，不发送任何网络请求；配置缺失时仍输出
  ``config_ready=false`` 与 ``missing_config``，退出码 0；配置存在但非法时退出 2；
- ``--apply`` / ``--get`` / ``--delete`` 配置缺失或非法一律 fail-closed（退出 2）；
- ``--days <= 0`` 表示禁用生命周期规则：跳过且不发送请求；
- 默认输出 JSON 摘要（``--json`` 为兼容别名），任何错误信息均脱敏，不回显密钥。

退出码：0 成功（含 dry-run/跳过）/ 2 配置、网络或 S3 请求失败 / 3 用法或参数非法。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.services.evidence_store import (  # noqa: E402
    DEFAULT_S3_LIFECYCLE_RULE_ID,
    ConfigurationError,
    EvidenceStoreError,
    S3EvidenceStore,
    get_bucket_lifecycle_abort_days,
    get_bucket_lifecycle_days,
    get_bucket_lifecycle_noncurrent_days,
    normalize_lifecycle_prefix,
)

REQUIRED_ENV = (
    "IPPBX_EVIDENCE_S3_ENDPOINT",
    "IPPBX_EVIDENCE_S3_BUCKET",
    "IPPBX_EVIDENCE_S3_ACCESS_KEY",
    "IPPBX_EVIDENCE_S3_SECRET_KEY",
)
_SECRET_ENV = ("IPPBX_EVIDENCE_S3_SECRET_KEY", "IPPBX_EVIDENCE_S3_ACCESS_KEY")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="管理证据桶 S3/MinIO 生命周期规则（默认 dry-run）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅输出规则计划（默认，不发请求）")
    mode.add_argument("--apply", action="store_true", help="PUT 生命周期规则")
    mode.add_argument("--get", action="store_true", help="GET 并解析生命周期规则")
    mode.add_argument("--delete", action="store_true", help="DELETE 生命周期规则")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="对象过期天数（默认读 IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS 或 90；0 表示禁用）",
    )
    parser.add_argument(
        "--noncurrent-days",
        type=int,
        default=None,
        help="非当前版本过期天数（可选，默认读 IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS 或 0=不配置）",
    )
    parser.add_argument(
        "--abort-days",
        type=int,
        default=None,
        help="未完成分片上传清理天数（默认读 IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS 或 7；0=不配置）",
    )
    parser.add_argument(
        "--prefix",
        default=None,
        help="显式覆盖生命周期前缀（默认使用 store prefix / IPPBX_EVIDENCE_S3_PREFIX）",
    )
    parser.add_argument(
        "--rule-id",
        default=None,
        help=f"规则 ID（默认读 IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID 或 {DEFAULT_S3_LIFECYCLE_RULE_ID}）",
    )
    parser.add_argument(
        "--backend",
        choices=("s3", "local"),
        default="s3",
        help="存储后端（生命周期仅支持 s3）",
    )
    parser.add_argument("--json", action="store_true", help="JSON 输出（默认即 JSON）")
    return parser


def resolve_mode(args: argparse.Namespace) -> str:
    if args.apply:
        return "apply"
    if args.get:
        return "get"
    if args.delete:
        return "delete"
    return "dry_run"


def _redact(text: str) -> str:
    result = str(text)
    for env_name in _SECRET_ENV:
        secret = os.environ.get(env_name, "").strip()
        if secret:
            result = result.replace(secret, "***")
    return result


def _sanitized_endpoint(raw: str) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_text = f":{port}" if port is not None else ""
    return f"{parsed.scheme}://{host}{port_text}"


def _plan_prefix(args: argparse.Namespace) -> str:
    if args.prefix is not None:
        raw = args.prefix
    else:
        raw = os.environ.get("IPPBX_EVIDENCE_S3_PREFIX", "").strip() or "evidence"
    return str(raw).strip().strip("/")


def inspect_config(
    args: argparse.Namespace,
) -> tuple[S3EvidenceStore | None, dict[str, Any]]:
    """检查 S3 配置并尝试构造 store（不发起网络请求）。"""
    missing = [
        name for name in REQUIRED_ENV if not os.environ.get(name, "").strip()
    ]
    info: dict[str, Any] = {
        "config_ready": False,
        "missing_config": missing,
        "config_error": None,
        "bucket": None,
        "prefix": _plan_prefix(args),
        "region": None,
        "endpoint": _sanitized_endpoint(
            os.environ.get("IPPBX_EVIDENCE_S3_ENDPOINT", "")
        ),
    }
    if missing:
        return None, info
    try:
        store = S3EvidenceStore(prefix=args.prefix)
    except ConfigurationError as exc:
        info["config_error"] = _redact(
            f"{type(exc).__name__}: {exc}"
        )
        return None, info
    info.update(
        config_ready=True,
        missing_config=[],
        bucket=store.bucket,
        prefix=store.prefix,
        region=store.region,
        endpoint=_sanitized_endpoint(store.endpoint),
    )
    return store, info


def _base_summary(mode: str, dry_run: bool, info: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": False,
        "action": mode,
        "dry_run": dry_run,
        "backend": "s3",
        "skipped": False,
        "request_sent": False,
        "blocked": False,
        "config_ready": info.get("config_ready", False),
        "missing_config": list(info.get("missing_config") or []),
        "config_error": info.get("config_error"),
        "bucket": info.get("bucket"),
        "prefix": info.get("prefix"),
        "region": info.get("region"),
        "endpoint": info.get("endpoint"),
        "rule": None,
        "rules": None,
        "rules_present": None,
        "deleted": None,
        "error": None,
    }


def _rule_summary(
    *,
    days: int,
    noncurrent_days: int,
    abort_days: int,
    rule_id: str,
    prefix: str,
) -> dict[str, Any]:
    return {
        "id": rule_id,
        "prefix": normalize_lifecycle_prefix(prefix),
        "status": "Enabled" if days > 0 else "Disabled",
        "expiration_days": days,
        "noncurrent_version_expiration_days": (
            noncurrent_days if noncurrent_days > 0 else None
        ),
        "abort_incomplete_multipart_upload_days": (
            abort_days if abort_days > 0 else None
        ),
    }


def _mark_blocked(
    summary: dict[str, Any], code: int, error: str
) -> tuple[int, dict[str, Any]]:
    summary["ok"] = False
    summary["blocked"] = True
    summary["error"] = _redact(error)
    return code, summary


def execute(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    mode = resolve_mode(args)
    dry_run = mode == "dry_run"
    store, info = inspect_config(args)
    summary = _base_summary(mode, dry_run, info)

    if mode in ("dry_run", "apply"):
        try:
            days = get_bucket_lifecycle_days(args.days)
            noncurrent = get_bucket_lifecycle_noncurrent_days(args.noncurrent_days)
            abort = get_bucket_lifecycle_abort_days(args.abort_days)
        except ConfigurationError as exc:
            return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
        rule_id = (
            args.rule_id
            or os.environ.get("IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID", "").strip()
            or DEFAULT_S3_LIFECYCLE_RULE_ID
        )
        if mode == "dry_run":
            if store is None and not info.get("missing_config"):
                return _mark_blocked(
                    summary,
                    2,
                    info.get("config_error") or "S3 配置无效",
                )
            prefix_source = store.prefix if store is not None else info.get("prefix")
            try:
                rule = _rule_summary(
                    days=days,
                    noncurrent_days=noncurrent,
                    abort_days=abort,
                    rule_id=rule_id,
                    prefix=str(prefix_source or ""),
                )
            except EvidenceStoreError as exc:
                return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
            summary["rule"] = rule
            summary["skipped"] = days <= 0
            summary["ok"] = True
            return 0, summary

        # apply
        if days <= 0:
            try:
                rule = _rule_summary(
                    days=days,
                    noncurrent_days=noncurrent,
                    abort_days=abort,
                    rule_id=rule_id,
                    prefix=str(
                        store.prefix if store is not None else (info.get("prefix") or "")
                    ),
                )
            except EvidenceStoreError as exc:
                return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
            summary["rule"] = rule
            summary["skipped"] = True
            summary["ok"] = True
            return 0, summary
        if store is None:
            missing = info.get("missing_config") or []
            error = (
                "S3 配置缺失: " + ", ".join(missing)
                if missing
                else str(info.get("config_error") or "S3 配置无效")
            )
            return _mark_blocked(summary, 2, error)
        try:
            result = store.put_bucket_lifecycle(
                days=days,
                noncurrent_days=noncurrent,
                abort_incomplete_days=abort,
                rule_id=rule_id,
            )
        except EvidenceStoreError as exc:
            return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
        summary["rule"] = result.get("rule")
        summary["skipped"] = bool(result.get("skipped"))
        summary["request_sent"] = bool(result.get("request_sent"))
        summary["ok"] = True
        return 0, summary

    if store is None:
        missing = info.get("missing_config") or []
        error = (
            "S3 配置缺失: " + ", ".join(missing)
            if missing
            else str(info.get("config_error") or "S3 配置无效")
        )
        return _mark_blocked(summary, 2, error)

    if mode == "get":
        try:
            rules = store.get_bucket_lifecycle()
        except EvidenceStoreError as exc:
            return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
        summary["rules_present"] = rules is not None
        summary["rules"] = rules if rules is not None else []
        summary["request_sent"] = True
        summary["ok"] = True
        return 0, summary

    # delete
    try:
        deleted = store.delete_bucket_lifecycle()
    except EvidenceStoreError as exc:
        return _mark_blocked(summary, 2, f"{type(exc).__name__}: {exc}")
    summary["deleted"] = bool(deleted)
    summary["request_sent"] = True
    summary["ok"] = True
    return 0, summary


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0

    if args.backend != "s3":
        print("configuration error: --backend 仅支持 s3（生命周期规则仅适用于 S3）", file=sys.stderr)
        return 3
    for flag, value in (
        ("--days", args.days),
        ("--noncurrent-days", args.noncurrent_days),
        ("--abort-days", args.abort_days),
    ):
        if value is not None and value < 0:
            print(f"{flag} 不能为负数", file=sys.stderr)
            return 3
    if args.rule_id is not None and not args.rule_id.strip():
        print("--rule-id 不能为空", file=sys.stderr)
        return 3
    if args.prefix is not None:
        try:
            normalize_lifecycle_prefix(args.prefix)
        except EvidenceStoreError as exc:
            print(f"invalid: {_redact(str(exc))}", file=sys.stderr)
            return 3

    try:
        code, summary = execute(args)
    except Exception as exc:  # 兜底：任何未预期异常统一脱敏并 blocked
        print(f"error: {type(exc).__name__}: {_redact(str(exc))}", file=sys.stderr)
        return 2

    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    if not summary.get("ok"):
        print(
            f"error: {summary.get('error') or 'lifecycle operation failed'}",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
