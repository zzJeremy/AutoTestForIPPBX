#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-06 S3/MinIO 证据存储端到端冒烟工具（默认 dry-run，不联网）。

用法：
    venv/bin/python scripts/evidence_s3_smoke.py --dry-run
    venv/bin/python scripts/evidence_s3_smoke.py --execute --part-size 5242880
    venv/bin/python scripts/evidence_s3_smoke.py --execute --verify-presigned-fetch --json
    venv/bin/python scripts/evidence_s3_smoke.py --execute --keep --json

执行步骤（--execute，均通过 ``S3EvidenceStore``）：
1. PUT 小对象（JSON）并校验 sha256；
2. HEAD exists 为真；
3. verify(uri, sha256) 为真；
4. GET 字节比对；
5. put_stream 分片（multipart）上传并校验 sha256/大小；
6. iter_get 分块读取并逐字节比对；
7. list_objects 包含已上传 URI；
8. presigned_get_url 结构校验（可选 --verify-presigned-fetch 实际 GET 下载并比对内容）；
9. DELETE 清理对象（--keep 时跳过）；
10. exists 复核为假（--keep 时跳过）。

行为：
- 默认 dry-run：只输出计划与配置检查结果，不发送任何网络请求；
- 配置复用 ``S3EvidenceStore`` 环境变量（endpoint/bucket/access/secret/region/
  prefix/part_size）；输出不包含密钥/凭据，endpoint 仅显示去 userinfo 的 host；
- 任何步骤失败后中止后续步骤并尽力清理已创建对象（--keep 除外）；
- 默认输出 JSON 摘要（每步 status/ok/duration_ms、sha256、cleanup 状态）。

退出码：0 全部通过（或 dry-run）/ 1 步骤失败或清理失败 / 2 配置缺失/非法或网络
不可达 / 3 参数非法。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.services.evidence_store import (  # noqa: E402
    DEFAULT_S3_PART_SIZE,
    ConfigurationError,
    EvidenceStoreError,
    S3EvidenceStore,
)

REQUIRED_ENV = (
    "IPPBX_EVIDENCE_S3_ENDPOINT",
    "IPPBX_EVIDENCE_S3_BUCKET",
    "IPPBX_EVIDENCE_S3_ACCESS_KEY",
    "IPPBX_EVIDENCE_S3_SECRET_KEY",
)
_SECRET_ENV = ("IPPBX_EVIDENCE_S3_SECRET_KEY", "IPPBX_EVIDENCE_S3_ACCESS_KEY")
DEFAULT_CHUNK_SIZE = 64 * 1024
_STEP_NAMES = (
    "put",
    "exists",
    "verify",
    "get",
    "put_stream",
    "iter_get",
    "list_objects",
    "presigned_url",
    "delete",
    "exists_after_delete",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="S3/MinIO 证据存储端到端冒烟（默认 dry-run，不联网）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只输出计划，不发送请求（默认）")
    mode.add_argument("--execute", action="store_true", help="执行端到端往返冒烟")
    parser.add_argument(
        "--part-size",
        type=int,
        default=None,
        help=f"multipart 分片字节数（默认读 IPPBX_EVIDENCE_S3_PART_SIZE 或 {DEFAULT_S3_PART_SIZE}）",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="流式读取分块字节数",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="保留上传对象（跳过 delete/exists_after_delete）",
    )
    parser.add_argument(
        "--verify-presigned-fetch",
        action="store_true",
        help="对 presigned URL 发起真实 HTTP GET 并校验状态码/内容一致性",
    )
    parser.add_argument("--json", action="store_true", help="JSON 输出（默认即 JSON）")
    return parser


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


def resolve_part_size(explicit: int | None) -> int:
    if explicit is not None:
        if isinstance(explicit, bool) or explicit < 1:
            raise ValueError("--part-size 必须为正整数（字节）")
        return explicit
    raw = os.environ.get("IPPBX_EVIDENCE_S3_PART_SIZE", "").strip()
    if not raw:
        return DEFAULT_S3_PART_SIZE
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(
            "IPPBX_EVIDENCE_S3_PART_SIZE 必须为正整数（字节）"
        ) from exc
    if value < 1:
        raise ConfigurationError("IPPBX_EVIDENCE_S3_PART_SIZE 必须为正整数（字节）")
    return value


def _plan_prefix() -> str:
    raw = os.environ.get("IPPBX_EVIDENCE_S3_PREFIX", "").strip() or "evidence"
    return str(raw).strip().strip("/")


def inspect_config(
    part_size: int,
) -> tuple[S3EvidenceStore | None, dict[str, Any]]:
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name, "").strip()]
    info: dict[str, Any] = {
        "config_ready": False,
        "missing_config": missing,
        "config_error": None,
        "bucket": None,
        "prefix": _plan_prefix(),
        "region": None,
        "endpoint": _sanitized_endpoint(
            os.environ.get("IPPBX_EVIDENCE_S3_ENDPOINT", "")
        ),
        "part_size": part_size,
    }
    if missing:
        return None, info
    try:
        store = S3EvidenceStore(part_size=part_size)
    except ConfigurationError as exc:
        info["config_error"] = _redact(f"{type(exc).__name__}: {exc}")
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


def _small_payload() -> bytes:
    return b'{"smoke":"s3-evidence","ok":true}'


def _stream_payload(part_size: int) -> bytes:
    total = part_size + 1
    pattern = b"ippbx-evidence-s3-smoke-"
    return (pattern * (total // len(pattern) + 1))[:total]


def _iter_payload(data: bytes, chunk_size: int):
    size = max(1, int(chunk_size))
    for offset in range(0, len(data), size):
        yield data[offset:offset + size]


def _is_network_error(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    if isinstance(exc, EvidenceStoreError):
        message = str(exc)
        if "S3 请求失败" in message or "ConnectionError" in message:
            return True
    return False


def _validate_presigned_url(
    url: str | None, *, store: S3EvidenceStore, uri: str
) -> dict[str, Any]:
    if not url:
        raise EvidenceStoreError("预签名 URL 为空")
    parsed = urlsplit(url)
    if parsed.scheme != store.scheme or parsed.netloc != store.netloc:
        raise EvidenceStoreError("预签名 URL scheme/host 与配置不匹配")
    if parsed.username is not None or parsed.password is not None:
        raise EvidenceStoreError("预签名 URL 不允许包含 userinfo")
    bucket_prefix = f"s3://{store.bucket}/"
    if not uri.startswith(bucket_prefix):
        raise EvidenceStoreError("证据 URI 与 bucket 不匹配")
    key = uri[len(bucket_prefix):]
    if parsed.path != f"/{store.bucket}/{key}":
        raise EvidenceStoreError("预签名 URL 路径不匹配")
    query = parse_qs(parsed.query, keep_blank_values=True)
    required = (
        "X-Amz-Algorithm",
        "X-Amz-Credential",
        "X-Amz-Date",
        "X-Amz-Expires",
        "X-Amz-SignedHeaders",
        "X-Amz-Signature",
    )
    for name in required:
        values = query.get(name)
        if not values or len(values) != 1 or not values[0]:
            raise EvidenceStoreError(f"预签名 URL 缺少参数: {name}")
    if query["X-Amz-Algorithm"][0] != "AWS4-HMAC-SHA256":
        raise EvidenceStoreError("预签名 URL 算法非 AWS4-HMAC-SHA256")
    credential = query["X-Amz-Credential"][0]
    if not credential.startswith(f"{store.access_key}/") or not credential.endswith(
        "/s3/aws4_request"
    ):
        raise EvidenceStoreError("预签名 URL Credential 结构非法")
    try:
        expires = int(query["X-Amz-Expires"][0])
    except ValueError as exc:
        raise EvidenceStoreError("预签名 URL X-Amz-Expires 非整数") from exc
    if not (1 <= expires <= 7 * 24 * 3600):
        raise EvidenceStoreError("预签名 URL X-Amz-Expires 超出范围")
    signed_headers = [
        part.strip() for part in query["X-Amz-SignedHeaders"][0].split(";") if part.strip()
    ]
    if "host" not in signed_headers:
        raise EvidenceStoreError("预签名 URL SignedHeaders 缺少 host")
    signature = query["X-Amz-Signature"][0]
    if len(signature) != 64 or any(ch not in "0123456789abcdef" for ch in signature):
        raise EvidenceStoreError("预签名 URL Signature 非 64 位十六进制")
    secret_key = getattr(store, "_secret_key", "") or os.environ.get(
        "IPPBX_EVIDENCE_S3_SECRET_KEY", ""
    )
    if secret_key and secret_key in url:
        raise EvidenceStoreError("预签名 URL 泄露密钥")
    return {
        "algorithm": "AWS4-HMAC-SHA256",
        "expires": expires,
        "signed_headers": signed_headers,
        "signature_len": len(signature),
        "host": parsed.netloc,
    }


def _fetch_presigned_url(
    url: str, *, expected: bytes, timeout: float
) -> dict[str, Any]:
    """实际 HTTP GET 预签名 URL（禁用环境代理，避免 localhost 被代理劫持）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            status = int(getattr(response, "status", response.getcode()))
            body = response.read()
    except urllib.error.HTTPError as exc:
        raise EvidenceStoreError(
            f"预签名 URL GET 返回 HTTP {exc.code}"
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise EvidenceStoreError(
            f"S3 请求失败（预签名 GET）: {type(reason).__name__}"
        ) from exc
    if status != 200:
        raise EvidenceStoreError(f"预签名 URL GET 返回 HTTP {status}")
    if body != expected:
        raise EvidenceStoreError("预签名 URL 下载内容与上传内容不一致")
    return {
        "fetched": True,
        "http_status": status,
        "fetched_bytes": len(body),
        "fetched_match": True,
    }


def _planned_steps(args: argparse.Namespace) -> list[dict[str, Any]]:
    steps = []
    for name in _STEP_NAMES:
        if args.keep and name in ("delete", "exists_after_delete"):
            status = "skipped"
            detail = "keep=True"
        else:
            status = "planned"
            detail = None
        steps.append(
            {
                "name": name,
                "ok": None,
                "status": status,
                "duration_ms": None,
                "detail": detail,
            }
        )
    return steps


def _base_summary(
    args: argparse.Namespace,
    *,
    dry_run: bool,
    part_size: int,
    info: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "dry_run" if dry_run else "not_started",
        "dry_run": dry_run,
        "execute": not dry_run,
        "backend": "s3",
        "config_ready": info.get("config_ready", False),
        "missing_config": list(info.get("missing_config") or []),
        "config_error": info.get("config_error"),
        "bucket": info.get("bucket"),
        "prefix": info.get("prefix"),
        "region": info.get("region"),
        "endpoint": info.get("endpoint"),
        "part_size": part_size,
        "chunk_size": args.chunk_size,
        "keep": bool(args.keep),
        "verify_presigned_fetch": bool(getattr(args, "verify_presigned_fetch", False)),
        "request_sent": False,
        "sha256": None,
        "steps": [],
        "cleanup": {
            "status": "not_started",
            "removed": [],
            "kept_uris": [],
            "errors": [],
        },
        "error": None,
        "blocked_reason": None,
    }


def _mark_blocked(
    summary: dict[str, Any], error: str
) -> tuple[int, dict[str, Any]]:
    summary["ok"] = False
    summary["status"] = "blocked"
    summary["error"] = _redact(error)
    summary["blocked_reason"] = summary["error"]
    return 2, summary


def _cleanup(store: S3EvidenceStore, args: argparse.Namespace, ctx: dict[str, Any]) -> dict[str, Any]:
    created = list(ctx["created_uris"])
    pending = list(ctx["pending_uris"])
    cleanup: dict[str, Any] = {
        "status": "not_started",
        "removed": list(ctx["removed_uris"]),
        "kept_uris": [],
        "errors": [],
    }
    if not created:
        cleanup["status"] = "nothing_to_delete"
        return cleanup
    if args.keep:
        cleanup["status"] = "kept"
        cleanup["kept_uris"] = pending
        return cleanup
    if not pending:
        cleanup["status"] = "deleted"
        return cleanup
    errors: list[str] = []
    for uri in pending:
        try:
            store.delete(uri)
            ctx["removed_uris"].append(uri)
            ctx["pending_uris"].remove(uri)
        except Exception as exc:  # 清理是 best-effort，但失败必须可见
            errors.append(_redact(f"{type(exc).__name__}: {exc}"))
    cleanup["removed"] = list(ctx["removed_uris"])
    cleanup["kept_uris"] = list(ctx["pending_uris"])
    cleanup["errors"] = errors
    if errors:
        cleanup["status"] = "cleanup_failed"
    elif ctx["removed_uris"]:
        cleanup["status"] = "deleted"
    else:
        cleanup["status"] = "nothing_to_delete"
    return cleanup


def execute_smoke(
    args: argparse.Namespace,
    *,
    store: S3EvidenceStore,
    part_size: int,
    small_data: bytes,
    stream_data: bytes,
    small_sha: str,
    stream_sha: str,
    summary: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    ctx: dict[str, Any] = {
        "small_stored": None,
        "stream_stored": None,
        "created_uris": [],
        "pending_uris": [],
        "removed_uris": [],
    }

    def _stored_detail(item: Any) -> dict[str, Any]:
        return {
            "uri": item.uri,
            "sha256": item.sha256,
            "size_bytes": item.size_bytes,
        }

    def step_put():
        stored = store.put("smoke/small", small_data, mime_type="application/json")
        if stored.sha256 != small_sha or stored.size_bytes != len(small_data):
            raise EvidenceStoreError("put 返回的 sha256/size 与本地计算不一致")
        ctx["small_stored"] = stored
        ctx["created_uris"].append(stored.uri)
        ctx["pending_uris"].append(stored.uri)
        summary["request_sent"] = True
        return _stored_detail(stored)

    def step_exists():
        uri = ctx["small_stored"].uri
        if store.exists(uri) is not True:
            raise EvidenceStoreError("exists 返回 False")
        return {"uri": uri, "exists": True}

    def step_verify():
        stored = ctx["small_stored"]
        if store.verify(stored.uri, stored.sha256) is not True:
            raise EvidenceStoreError("verify 返回 False")
        return {"uri": stored.uri, "verified": True}

    def step_get():
        stored = ctx["small_stored"]
        data = store.get(stored.uri)
        if data != small_data:
            raise EvidenceStoreError("get 返回字节与上传内容不一致")
        return {"uri": stored.uri, "bytes": len(data), "match": True}

    def step_put_stream():
        stored = store.put_stream(
            "smoke/stream",
            _iter_payload(stream_data, min(part_size, 64 * 1024)),
            mime_type="application/octet-stream",
            max_bytes=len(stream_data),
        )
        if stored.sha256 != stream_sha or stored.size_bytes != len(stream_data):
            raise EvidenceStoreError("put_stream 返回的 sha256/size 与本地计算不一致")
        ctx["stream_stored"] = stored
        ctx["created_uris"].append(stored.uri)
        ctx["pending_uris"].append(stored.uri)
        return {
            **_stored_detail(stored),
            "part_size": part_size,
            "parts": (len(stream_data) + part_size - 1) // part_size,
        }

    def step_iter_get():
        stored = ctx["stream_stored"]
        total = 0
        chunks = 0
        buffer = bytearray()
        for chunk in store.iter_get(stored.uri, chunk_size=args.chunk_size):
            if not isinstance(chunk, (bytes, bytearray, memoryview)):
                raise EvidenceStoreError("iter_get 返回非 bytes 分块")
            if len(chunk) > args.chunk_size:
                raise EvidenceStoreError("iter_get 分块超过 chunk_size")
            buffer.extend(chunk)
            total += len(chunk)
            chunks += 1
        if bytes(buffer) != stream_data or total != len(stream_data):
            raise EvidenceStoreError("iter_get 拼接内容与上传内容不一致")
        return {"uri": stored.uri, "chunks": chunks, "bytes": total, "match": True}

    def step_list_objects():
        found: dict[str, bool] = {}
        for stored in (ctx["small_stored"], ctx["stream_stored"]):
            relative_prefix = f"{stored.sha256[:2]}/{stored.sha256}"
            items = store.list_objects(prefix=relative_prefix)
            found[stored.uri] = stored.uri in {item.uri for item in items}
        if not all(found.values()):
            raise EvidenceStoreError("list_objects 未返回已上传对象 URI")
        return {"checked": len(found), "found": sum(1 for v in found.values() if v)}

    def step_presigned_url():
        stored = ctx["small_stored"]
        url = store.presigned_get_url(stored.uri)
        detail = _validate_presigned_url(url, store=store, uri=stored.uri)
        if getattr(args, "verify_presigned_fetch", False):
            detail.update(
                _fetch_presigned_url(
                    url,
                    expected=small_data,
                    timeout=float(getattr(store, "timeout", 5.0)),
                )
            )
        return detail

    def step_delete():
        count = 0
        for uri in list(ctx["pending_uris"]):
            store.delete(uri)
            ctx["removed_uris"].append(uri)
            ctx["pending_uris"].remove(uri)
            count += 1
        return {"deleted": count}

    def step_exists_after_delete():
        small_uri = ctx["small_stored"].uri
        stream_uri = ctx["stream_stored"].uri
        if store.exists(small_uri) is not False:
            raise EvidenceStoreError("删除后小对象仍存在")
        if store.exists(stream_uri) is not False:
            raise EvidenceStoreError("删除后流式对象仍存在")
        return {"absent": 2}

    steps_defs = [
        ("put", step_put),
        ("exists", step_exists),
        ("verify", step_verify),
        ("get", step_get),
        ("put_stream", step_put_stream),
        ("iter_get", step_iter_get),
        ("list_objects", step_list_objects),
        ("presigned_url", step_presigned_url),
        ("delete", step_delete),
        ("exists_after_delete", step_exists_after_delete),
    ]

    failed = False
    network_blocked = False
    for name, func in steps_defs:
        if failed:
            summary["steps"].append(
                {
                    "name": name,
                    "ok": None,
                    "status": "skipped",
                    "duration_ms": None,
                    "detail": "aborted after earlier failure",
                }
            )
            continue
        if args.keep and name in ("delete", "exists_after_delete"):
            summary["steps"].append(
                {
                    "name": name,
                    "ok": None,
                    "status": "skipped",
                    "duration_ms": None,
                    "detail": "keep=True",
                }
            )
            continue
        started = time.perf_counter()
        try:
            detail = func()
        except Exception as exc:
            duration = round((time.perf_counter() - started) * 1000, 3)
            message = _redact(f"{type(exc).__name__}: {exc}")
            summary["steps"].append(
                {
                    "name": name,
                    "ok": False,
                    "status": "fail",
                    "duration_ms": duration,
                    "error": message,
                }
            )
            summary["error"] = summary.get("error") or message
            failed = True
            if _is_network_error(exc):
                network_blocked = True
                summary["blocked_reason"] = message
        else:
            duration = round((time.perf_counter() - started) * 1000, 3)
            summary["steps"].append(
                {
                    "name": name,
                    "ok": True,
                    "status": "pass",
                    "duration_ms": duration,
                    "detail": detail,
                }
            )

    summary["cleanup"] = _cleanup(store, args, ctx)
    if failed:
        if network_blocked:
            summary["status"] = "blocked"
            summary["ok"] = False
            return 2, summary
        summary["status"] = "fail"
        summary["ok"] = False
        return 1, summary
    summary["status"] = "pass"
    summary["ok"] = True
    return 0, summary


def execute(args: argparse.Namespace) -> tuple[int, dict[str, Any], dict[str, Any]]:
    dry_run = not args.execute
    try:
        part_size = resolve_part_size(args.part_size)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    except ConfigurationError as exc:
        info = {
            "config_ready": False,
            "missing_config": [],
            "config_error": _redact(f"{type(exc).__name__}: {exc}"),
            "bucket": None,
            "prefix": _plan_prefix(),
            "region": None,
            "endpoint": _sanitized_endpoint(
                os.environ.get("IPPBX_EVIDENCE_S3_ENDPOINT", "")
            ),
            "part_size": None,
        }
        summary = _base_summary(args, dry_run=dry_run, part_size=0, info=info)
        summary["steps"] = _planned_steps(args)
        return (*_mark_blocked(summary, info["config_error"]), info)

    small_data = _small_payload()
    stream_data = _stream_payload(part_size)
    small_sha = hashlib.sha256(small_data).hexdigest()
    stream_sha = hashlib.sha256(stream_data).hexdigest()
    store, info = inspect_config(part_size)
    summary = _base_summary(args, dry_run=dry_run, part_size=part_size, info=info)
    summary["sha256"] = {"small": small_sha, "stream": stream_sha}

    if dry_run:
        summary["steps"] = _planned_steps(args)
        if store is None and not info.get("missing_config"):
            return (*_mark_blocked(
                summary, info.get("config_error") or "S3 配置无效"
            ), info)
        summary["ok"] = True
        summary["status"] = "dry_run"
        return 0, summary, info

    if store is None:
        missing = info.get("missing_config") or []
        error = (
            "S3 配置缺失: " + ", ".join(missing)
            if missing
            else str(info.get("config_error") or "S3 配置无效")
        )
        return (*_mark_blocked(summary, error), info)

    code, summary = execute_smoke(
        args,
        store=store,
        part_size=part_size,
        small_data=small_data,
        stream_data=stream_data,
        small_sha=small_sha,
        stream_sha=stream_sha,
        summary=summary,
    )
    return code, summary, info


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0

    if args.part_size is not None and args.part_size < 1:
        print("--part-size 必须为正整数（字节）", file=sys.stderr)
        return 3
    if args.chunk_size < 1:
        print("--chunk-size 必须为正整数（字节）", file=sys.stderr)
        return 3

    try:
        code, summary, _info = execute(args)
    except ValueError as exc:
        print(f"invalid: {_redact(str(exc))}", file=sys.stderr)
        return 3
    except Exception as exc:  # 兜底：未预期异常脱敏并 blocked
        print(f"error: {type(exc).__name__}: {_redact(str(exc))}", file=sys.stderr)
        return 2

    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    if not summary.get("ok"):
        print(
            f"error: {summary.get('error') or 'smoke failed'}",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
