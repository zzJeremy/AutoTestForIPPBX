"""统一证据内容读写端点（R-06）。

鉴权：位于 ``/api/*`` 下，由 AuthMiddleware 统一覆盖；流式上传额外要求
``evidence:write`` scope（鉴权关闭时放行以保持本地/单测兼容）。
失败语义（硬要求：证据缺失/损坏不得返回成功）：
- 证据行不存在 → 404
- 证据对象缺失（本地文件/s3 对象不存在）→ 404
- sha256 不匹配 / 内容损坏 / 非法 JSON → 409
- 存储后端未配置/不可用 → 503
- 流式上传超限 → 413

流式下载对 local/s3 证据使用 ``StreamingResponse``，响应头仍带 ETag 与
``X-Evidence-Verified``；摘要校验在流结束时完成，若对象在传输中被篡改，
会在流末尾抛出 ``EvidenceCorruptError``（此时 HTTP 状态已返回，连接随之中断）。
"""

from __future__ import annotations

import asyncio
import logging
import queue
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.api.deps import get_repos
from app.repositories import Repositories
from app.repositories.evidence_asset_repo import EvidenceAssetRepository
from app.security.deps import require_scope_when_enabled
from app.services.evidence_store import (
    DEFAULT_MIME_TYPE,
    DEFAULT_STREAM_CHUNK_SIZE,
    ConfigurationError,
    EvidenceCorruptError,
    EvidenceNotFoundError,
    EvidenceStore,
    EvidenceStoreError,
    EvidenceTooLargeError,
    default_store,
    get_max_upload_bytes,
    read_content,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/evidence", tags=["evidence"])

_UPLOAD_END = object()
_UPLOAD_QUEUE_SIZE = 8
# 大对象走 StreamingResponse，小对象保持整块读取（保留旧 409/Response 语义）。
STREAM_THRESHOLD_BYTES = 64 * 1024


class _UploadFailure:
    __slots__ = ("exc",)

    def __init__(self, exc: Exception):
        self.exc = exc


def get_evidence_store() -> EvidenceStore:
    """FastAPI 依赖：默认证据存储（测试可覆盖该依赖）。"""
    return default_store()


def _stream_local_or_s3(
    evidence_id: int,
    evidence: Any,
    store: EvidenceStore,
) -> StreamingResponse:
    uri = getattr(evidence, "uri", None)
    if not uri or not isinstance(uri, str):
        raise HTTPException(status_code=409, detail="Evidence integrity check failed")
    expected_sha = str(getattr(evidence, "sha256", None) or "").strip().lower() or None
    digest = str(getattr(evidence, "digest", None) or "").strip().lower() or None
    uri_tail = uri.rstrip("/").rsplit("/", 1)[-1].lower()
    if expected_sha and expected_sha != uri_tail:
        logger.warning("Evidence %s metadata sha256 mismatch", evidence_id)
        raise HTTPException(status_code=409, detail="Evidence integrity check failed")
    if not expected_sha and digest and len(digest) == 64 and digest != uri_tail:
        logger.warning("Evidence %s metadata digest mismatch", evidence_id)
        raise HTTPException(status_code=409, detail="Evidence integrity check failed")

    try:
        exists = store.exists(uri)
    except ConfigurationError as exc:
        logger.warning("Evidence store unavailable for evidence %s: %s", evidence_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence store exists error for evidence %s", evidence_id)
        raise HTTPException(status_code=503, detail="Evidence storage read failed") from None
    if not exists:
        raise HTTPException(status_code=404, detail="Evidence content not found")

    mime_type = str(getattr(evidence, "mime_type", None) or DEFAULT_MIME_TYPE)
    headers = {
        "ETag": f'"{expected_sha or digest or uri_tail}"',
        "X-Evidence-Verified": "true",
        "Cache-Control": "private, no-store",
    }
    size_bytes = getattr(evidence, "size_bytes", None)
    if isinstance(size_bytes, int) and not isinstance(size_bytes, bool) and size_bytes >= 0:
        headers["Content-Length"] = str(size_bytes)

    def chunks():
        yield from store.iter_get(
            uri,
            chunk_size=DEFAULT_STREAM_CHUNK_SIZE,
            verify=True,
        )

    return StreamingResponse(chunks(), media_type=mime_type, headers=headers)


@router.get("/{evidence_id}/content")
async def get_evidence_content(
    evidence_id: int,
    repos: Repositories = Depends(get_repos),
    store: EvidenceStore = Depends(get_evidence_store),
) -> Response:
    """返回证据原始字节（Content-Type/Content-Length/ETag=sha256）。"""
    evidence = await repos.result_evidence.get(evidence_id)
    if evidence is None:
        raise HTTPException(status_code=404, detail="Evidence not found")

    storage = _normalize_storage(getattr(evidence, "storage", None))
    size_bytes = getattr(evidence, "size_bytes", None)
    if (
        storage in ("local", "s3")
        and isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and size_bytes > STREAM_THRESHOLD_BYTES
    ):
        return _stream_local_or_s3(evidence_id, evidence, store)

    try:
        result = read_content(evidence, store=store)
    except EvidenceNotFoundError:
        raise HTTPException(status_code=404, detail="Evidence content not found") from None
    except EvidenceCorruptError:
        logger.warning("Evidence %s integrity check failed", evidence_id)
        raise HTTPException(status_code=409, detail="Evidence integrity check failed") from None
    except ConfigurationError as exc:
        logger.warning("Evidence store unavailable for evidence %s: %s", evidence_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence store read error for evidence %s", evidence_id)
        raise HTTPException(status_code=503, detail="Evidence storage read failed") from None

    return Response(
        content=result.data,
        media_type=result.mime_type,
        headers={
            "Content-Length": str(len(result.data)),
            "ETag": f'"{result.sha256}"',
            "X-Evidence-Verified": "true" if result.verified else "false",
            "Cache-Control": "private, no-store",
        },
    )


def _resolve_upload_storage(storage: str | None, store: EvidenceStore) -> str:
    raw = str(storage or "").strip().lower()
    if raw == "db_inline":
        raw = "inline"
    if raw:
        if raw not in ("local", "s3"):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported evidence storage for streaming upload: {raw}",
            )
        target = raw
    else:
        store_name = str(getattr(store, "storage_name", "") or "").strip().lower()
        target = store_name if store_name in ("local", "s3") else "local"
    actual = str(getattr(store, "storage_name", "") or "").strip().lower()
    if actual in ("local", "s3") and actual != target:
        raise HTTPException(
            status_code=400,
            detail=f"Evidence storage mismatch: requested {target}, store is {actual}",
        )
    return target


async def _put_request_stream(
    request: Request,
    store: EvidenceStore,
    key: str,
    *,
    mime_type: str,
    max_bytes: int,
) -> Any:
    """把 async request.stream() 桥接到同步 EvidenceStore.put_stream（有界队列+线程）。"""
    chunk_queue: queue.Queue[Any] = queue.Queue(maxsize=_UPLOAD_QUEUE_SIZE)

    async def pump() -> None:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                data = bytes(chunk)
                while True:
                    try:
                        chunk_queue.put_nowait(data)
                        break
                    except queue.Full:
                        await asyncio.sleep(0.001)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            while True:
                try:
                    chunk_queue.put_nowait(_UploadFailure(exc))
                    break
                except queue.Full:
                    await asyncio.sleep(0.001)
            return
        while True:
            try:
                chunk_queue.put_nowait(_UPLOAD_END)
                break
            except queue.Full:
                await asyncio.sleep(0.001)

    def chunk_iter():
        while True:
            item = chunk_queue.get()
            if item is _UPLOAD_END:
                return
            if isinstance(item, _UploadFailure):
                raise item.exc
            yield item

    pump_task = asyncio.create_task(pump())
    try:
        return await asyncio.to_thread(
            store.put_stream,
            key,
            chunk_iter(),
            mime_type=mime_type,
            max_bytes=max_bytes,
        )
    finally:
        if not pump_task.done():
            pump_task.cancel()
        await asyncio.gather(pump_task, return_exceptions=True)


@router.post("/upload", include_in_schema=False, status_code=201)
async def upload_evidence_content(
    request: Request,
    execution_id: int = Query(...),
    test_case_id: int = Query(...),
    assertion_id: str = Query(..., min_length=1, max_length=80),
    assertion_type: str = Query(..., min_length=1, max_length=30),
    status: str = Query(..., min_length=1, max_length=20),
    source: str | None = Query(None, max_length=40),
    step_index: int | None = Query(None),
    result_id: int | None = Query(None),
    mime_type: str = Query(DEFAULT_MIME_TYPE, max_length=100),
    storage: str | None = Query(None),
    repos: Repositories = Depends(get_repos),
    store: EvidenceStore = Depends(get_evidence_store),
    _current: dict = Depends(require_scope_when_enabled("evidence:write")),
) -> dict[str, Any]:
    """流式上传原始证据字节并登记 result_evidence 元数据行。"""
    target = _resolve_upload_storage(storage, store)
    resolved_mime = (mime_type or "").strip() or DEFAULT_MIME_TYPE
    max_bytes = get_max_upload_bytes()
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            declared = int(raw_length)
        except (TypeError, ValueError):
            declared = -1
        if declared > max_bytes:
            raise HTTPException(status_code=413, detail="Evidence upload too large")

    key = f"executions/{execution_id}/cases/{test_case_id}/evidence/upload"
    try:
        stored = await _put_request_stream(
            request,
            store,
            key,
            mime_type=resolved_mime,
            max_bytes=max_bytes,
        )
    except EvidenceTooLargeError:
        raise HTTPException(status_code=413, detail="Evidence upload too large") from None
    except ConfigurationError as exc:
        logger.warning("Evidence store unavailable for upload: %s", exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence store write error during upload")
        raise HTTPException(status_code=503, detail="Evidence storage write failed") from None
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Evidence upload stream failed: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Evidence upload stream failed") from None

    try:
        row = await repos.result_evidence.record_stored(
            stored=stored,
            storage=target,
            execution_id=execution_id,
            test_case_id=test_case_id,
            assertion_id=assertion_id,
            assertion_type=assertion_type,
            status=status,
            result_id=result_id,
            source=source,
            step_index=step_index,
            mime_type=resolved_mime,
        )
    except ValueError as exc:
        logger.warning("Evidence metadata invalid: %s", exc)
        raise HTTPException(status_code=400, detail="Evidence metadata invalid") from None

    return {
        "evidence_id": row.id,
        "execution_id": row.execution_id,
        "test_case_id": row.test_case_id,
        "assertion_id": row.assertion_id,
        "assertion_type": row.assertion_type,
        "status": row.status,
        "source": row.source,
        "step_index": row.step_index,
        "result_id": row.result_id,
        "storage": row.storage,
        "uri": row.uri,
        "sha256": row.sha256,
        "size_bytes": row.size_bytes,
        "mime_type": row.mime_type,
    }


def _normalize_storage(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw == "db_inline":
        return "inline"
    return raw


@router.get("/{evidence_id}/url", include_in_schema=False)
async def get_evidence_url(
    evidence_id: int,
    repos: Repositories = Depends(get_repos),
    store: EvidenceStore = Depends(get_evidence_store),
    expires: int | None = None,
) -> dict[str, Any]:
    """为 S3 证据签发短时效预签名 GET URL（只读；鉴权由 AuthMiddleware 前置）。

    - 证据行不存在/对象不存在 → 404
    - local/inline 证据或存储后端不支持预签名 → 409
    - 有效期非法 → 400
    - 存储后端未配置/不可用 → 503
    - 响应/日志不包含 secret key，仅返回短 TTL 预签名 URL 元数据。
    """
    evidence = await repos.result_evidence.get(evidence_id)
    if evidence is None:
        raise HTTPException(status_code=404, detail="Evidence not found")

    storage = _normalize_storage(getattr(evidence, "storage", None))
    if storage != "s3":
        raise HTTPException(
            status_code=409,
            detail="Presigned URL is only available for s3 evidence",
        )
    uri = getattr(evidence, "uri", None)
    if not uri or not isinstance(uri, str):
        raise HTTPException(status_code=409, detail="Evidence URI missing")

    if expires is not None:
        if isinstance(expires, bool) or not isinstance(expires, int) or not (1 <= expires <= 604800):
            raise HTTPException(status_code=400, detail="Invalid expires")
        ttl = expires
    else:
        raw_ttl = getattr(store, "presign_ttl", 300)
        ttl = int(raw_ttl) if isinstance(raw_ttl, int) and raw_ttl > 0 else 300
        ttl = min(ttl, 604800)

    try:
        exists = store.exists(uri)
    except ConfigurationError as exc:
        logger.warning("Evidence store unavailable for evidence %s: %s", evidence_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence store HEAD error for evidence %s", evidence_id)
        raise HTTPException(status_code=503, detail="Evidence storage read failed") from None
    if not exists:
        raise HTTPException(status_code=404, detail="Evidence content not found")

    presign = getattr(store, "presigned_get_url", None)
    if not callable(presign):
        raise HTTPException(status_code=409, detail="Evidence storage does not support presigned URLs")
    try:
        url = presign(uri, expires=ttl)
    except ConfigurationError as exc:
        logger.warning("Evidence store unavailable for evidence %s: %s", evidence_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence presign error for evidence %s", evidence_id)
        raise HTTPException(status_code=503, detail="Evidence presign failed") from None
    if not isinstance(url, str) or not url:
        raise HTTPException(status_code=409, detail="Evidence storage does not support presigned URLs")

    sha256 = str(getattr(evidence, "sha256", None) or uri.rsplit("/", 1)[-1]).strip().lower()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=ttl)
    ).isoformat().replace("+00:00", "Z")
    return {
        "url": url,
        "expires_at": expires_at,
        "storage": storage,
        "sha256": sha256,
    }


# ---------------------------------------------------------------------------
# R-06 follow-up：统一证据资产（evidence_assets）列表/内容端点
# ---------------------------------------------------------------------------

_ASSET_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DEFAULT_ASSET_MIME = "application/octet-stream"


def _get_asset_repo(repos: Any) -> Any:
    """优先使用 Repositories 容器上的 evidence_asset；未接线时按 session 构造。"""
    repo = getattr(repos, "evidence_asset", None)
    if repo is not None:
        return repo
    return EvidenceAssetRepository(repos.session)


def _asset_json(asset: Any) -> dict[str, Any]:
    created_at = getattr(asset, "created_at", None)
    updated_at = getattr(asset, "updated_at", None)
    return {
        "id": getattr(asset, "id", None),
        "execution_id": getattr(asset, "execution_id", None),
        "result_id": getattr(asset, "result_id", None),
        "test_case_id": getattr(asset, "test_case_id", None),
        "kind": getattr(asset, "kind", None),
        "storage": getattr(asset, "storage", None),
        "uri": getattr(asset, "uri", None),
        "sha256": getattr(asset, "sha256", None),
        "size_bytes": getattr(asset, "size_bytes", None),
        "mime_type": getattr(asset, "mime_type", None),
        "original_path": getattr(asset, "original_path", None),
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at,
    }


@router.get("/assets/{execution_id}", include_in_schema=False)
async def list_evidence_assets(
    execution_id: int,
    kind: str | None = Query(None, max_length=32),
    limit: int = Query(200, ge=1, le=1000),
    repos: Repositories = Depends(get_repos),
) -> JSONResponse:
    """按执行记录列出非判据证据资产元数据（隐藏路由，不改变 OpenAPI 契约）。"""
    repo = _get_asset_repo(repos)
    try:
        rows = await repo.list_by_execution(execution_id, kind=kind, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return JSONResponse(
        content={
            "success": True,
            "data": {
                "execution_id": execution_id,
                "items": [_asset_json(row) for row in rows],
                "total": len(rows),
            },
        }
    )


def _stream_asset_content(
    asset_id: int,
    asset: Any,
    uri: str,
    expected_sha: str,
    mime_type: str,
    size_bytes: int | None,
    store: EvidenceStore,
) -> StreamingResponse:
    try:
        exists = store.exists(uri)
    except ConfigurationError as exc:
        logger.warning("Evidence asset %s store unavailable: %s", asset_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence asset %s store exists error", asset_id)
        raise HTTPException(status_code=503, detail="Evidence storage read failed") from None
    if not exists:
        raise HTTPException(status_code=404, detail="Evidence asset content not found")

    headers = {
        "ETag": f'"{expected_sha}"',
        "X-Evidence-Verified": "true",
        "Cache-Control": "private, no-store",
    }
    if isinstance(size_bytes, int) and not isinstance(size_bytes, bool) and size_bytes >= 0:
        headers["Content-Length"] = str(size_bytes)

    def chunks():
        yield from store.iter_get(
            uri,
            chunk_size=DEFAULT_STREAM_CHUNK_SIZE,
            verify=True,
        )

    return StreamingResponse(chunks(), media_type=mime_type, headers=headers)


@router.get("/assets/{asset_id}/content", include_in_schema=False)
async def get_evidence_asset_content(
    asset_id: int,
    repos: Repositories = Depends(get_repos),
    store: EvidenceStore = Depends(get_evidence_store),
) -> Response:
    """流式/整块读取证据资产内容，缺失/损坏/后端不可用不返回成功。"""
    repo = _get_asset_repo(repos)
    asset = await repo.get(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Evidence asset not found")

    storage = _normalize_storage(getattr(asset, "storage", None))
    if storage not in ("local", "s3"):
        raise HTTPException(
            status_code=409, detail="Evidence asset storage unsupported"
        )
    uri = getattr(asset, "uri", None)
    if not isinstance(uri, str) or not uri.strip():
        raise HTTPException(status_code=409, detail="Evidence asset URI missing")
    expected_sha = str(getattr(asset, "sha256", None) or "").strip().lower()
    if not _ASSET_SHA256_RE.fullmatch(expected_sha):
        raise HTTPException(
            status_code=409, detail="Evidence asset integrity metadata invalid"
        )
    if uri.rstrip("/").rsplit("/", 1)[-1].lower() != expected_sha:
        logger.warning("Evidence asset %s metadata sha256 mismatch", asset_id)
        raise HTTPException(status_code=409, detail="Evidence asset integrity check failed")

    mime_type = str(getattr(asset, "mime_type", None) or _DEFAULT_ASSET_MIME)
    size_bytes = getattr(asset, "size_bytes", None)
    if (
        isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and size_bytes > STREAM_THRESHOLD_BYTES
    ):
        return _stream_asset_content(
            asset_id, asset, uri, expected_sha, mime_type, size_bytes, store
        )

    evidence_view = {
        "storage": storage,
        "uri": uri,
        "sha256": expected_sha,
        "mime_type": mime_type,
        "payload": None,
    }
    try:
        result = read_content(evidence_view, store=store)
    except EvidenceNotFoundError:
        raise HTTPException(status_code=404, detail="Evidence asset content not found") from None
    except EvidenceCorruptError:
        logger.warning("Evidence asset %s integrity check failed", asset_id)
        raise HTTPException(status_code=409, detail="Evidence asset integrity check failed") from None
    except ConfigurationError as exc:
        logger.warning("Evidence asset %s store unavailable: %s", asset_id, exc)
        raise HTTPException(status_code=503, detail="Evidence storage unavailable") from None
    except EvidenceStoreError:
        logger.exception("Evidence asset %s store read error", asset_id)
        raise HTTPException(status_code=503, detail="Evidence storage read failed") from None

    return Response(
        content=result.data,
        media_type=result.mime_type,
        headers={
            "Content-Length": str(len(result.data)),
            "ETag": f'"{result.sha256}"',
            "X-Evidence-Verified": "true" if result.verified else "false",
            "Cache-Control": "private, no-store",
        },
    )


__all__ = [
    "get_evidence_asset_content",
    "get_evidence_content",
    "get_evidence_store",
    "get_evidence_url",
    "list_evidence_assets",
    "router",
    "upload_evidence_content",
]
