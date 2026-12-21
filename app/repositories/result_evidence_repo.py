"""判据证据 Repository（含 R-06 EvidenceStore 写入/读取/回填编排）。

架构约束：repositories 层不得依赖 services 层（见 tests/architecture/test_layering.py），
因此本模块不 import app.services.evidence_store，仅以鸭子类型接收 store 对象并复用
stdlib JSON/SHA-256 做最小元数据计算；类型化异常与硬语义读取由
app.services.evidence_store / API 层统一暴露。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.result_evidence import ResultEvidence
from app.repositories.base import BaseRepository

DEFAULT_INLINE_MAX_BYTES = 8 * 1024
DEFAULT_MIME_TYPE = "application/json"
_SHA256_LEN = 64


def _canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _resolve_inline_max_bytes(explicit: int | None = None) -> int:
    if explicit is not None:
        if explicit < 0:
            raise ValueError("inline_max_bytes 不能为负数")
        return int(explicit)
    raw = os.environ.get("IPPBX_EVIDENCE_INLINE_MAX_BYTES", "").strip()
    if raw:
        try:
            value = int(raw)
            if value >= 0:
                return value
        except ValueError:
            pass
    return DEFAULT_INLINE_MAX_BYTES


def _field(evidence: Any, name: str, default: Any = None) -> Any:
    if isinstance(evidence, Mapping):
        return evidence.get(name, default)
    return getattr(evidence, name, default)


def _to_utc_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


class ResultEvidenceRepository(BaseRepository[ResultEvidence]):
    def __init__(self, session: AsyncSession):
        super().__init__(ResultEvidence, session)

    async def list_by_execution(
        self,
        execution_id: int,
        *,
        result_id: Optional[int] = None,
        test_case_id: Optional[int] = None,
        limit: int = 5000,
    ) -> List[ResultEvidence]:
        """按执行批次读取判据证据，可选收敛到单条结果/单个用例。"""
        query = select(ResultEvidence).where(ResultEvidence.execution_id == execution_id)
        if result_id is not None:
            query = query.where(ResultEvidence.result_id == result_id)
        if test_case_id is not None:
            query = query.where(ResultEvidence.test_case_id == test_case_id)
        query = query.order_by(ResultEvidence.id.asc()).limit(limit)
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def record(
        self,
        *,
        payload: Any,
        execution_id: int,
        test_case_id: int,
        assertion_id: str,
        assertion_type: str,
        status: str,
        result_id: Optional[int] = None,
        source: Optional[str] = None,
        step_index: Optional[int] = None,
        mime_type: str = DEFAULT_MIME_TYPE,
        store: Any | None = None,
        storage: Optional[str] = None,
        key: Optional[str] = None,
        inline_max_bytes: Optional[int] = None,
    ) -> ResultEvidence:
        """写入一条证据：小 payload 内联，大 payload 或显式指定时写入对象存储。"""
        data = _canonical_json_bytes(payload)
        digest = hashlib.sha256(data).hexdigest()
        size = len(data)
        target = (storage or "").strip().lower() or None
        if target is None:
            target = "inline" if size <= _resolve_inline_max_bytes(inline_max_bytes) else "local"
        if target not in ("inline", "local", "s3"):
            raise ValueError(f"不支持的证据存储方式: {target!r}")

        fields: dict[str, Any] = {
            "result_id": result_id,
            "execution_id": execution_id,
            "test_case_id": test_case_id,
            "assertion_id": assertion_id,
            "assertion_type": assertion_type,
            "status": status,
            "source": source,
            "step_index": step_index,
            "digest": digest,
            "sha256": digest,
            "size_bytes": size,
            "mime_type": mime_type,
        }
        if target == "inline":
            fields.update(payload=payload, storage="inline", uri=None)
        else:
            if store is None:
                raise ValueError(f"{target} 证据写入必须提供 EvidenceStore 实例")
            stored = store.put(key or digest, data, mime_type=mime_type)
            if stored.sha256 != digest:
                raise ValueError("证据存储返回的 sha256 与内容不一致")
            fields.update(
                payload=None,
                storage=target,
                uri=stored.uri,
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
            )
        return await self.create(**fields)

    async def store_payload(self, **kwargs: Any) -> ResultEvidence:
        """``record`` 的别名，语义一致。"""
        return await self.record(**kwargs)

    async def record_stored(
        self,
        *,
        stored: Any,
        storage: str,
        execution_id: int,
        test_case_id: int,
        assertion_id: str,
        assertion_type: str,
        status: str,
        result_id: Optional[int] = None,
        source: Optional[str] = None,
        step_index: Optional[int] = None,
        mime_type: str = DEFAULT_MIME_TYPE,
    ) -> ResultEvidence:
        """按已写入对象存储的结果（uri/sha256/size_bytes）登记证据元数据行。"""
        target = str(storage or "").strip().lower()
        if target == "db_inline":
            target = "inline"
        if target not in ("local", "s3"):
            raise ValueError(f"不支持的外置证据存储方式: {storage!r}")
        uri = _field(stored, "uri")
        if not isinstance(uri, str) or not uri:
            raise ValueError("证据存储结果缺少 uri")
        sha_text = str(_field(stored, "sha256") or "").strip().lower()
        if len(sha_text) != _SHA256_LEN or any(
            ch not in "0123456789abcdef" for ch in sha_text
        ):
            raise ValueError("证据存储返回的 sha256 无效")
        size_value = _field(stored, "size_bytes")
        if isinstance(size_value, bool) or not isinstance(size_value, int) or size_value < 0:
            raise ValueError("证据存储返回的 size_bytes 无效")
        if uri.rstrip("/").rsplit("/", 1)[-1].lower() != sha_text:
            raise ValueError("证据 URI 与 sha256 不一致")
        return await self.create(
            result_id=result_id,
            execution_id=execution_id,
            test_case_id=test_case_id,
            assertion_id=assertion_id,
            assertion_type=assertion_type,
            status=status,
            source=source,
            step_index=step_index,
            payload=None,
            storage=target,
            uri=uri,
            digest=sha_text,
            sha256=sha_text,
            size_bytes=size_value,
            mime_type=mime_type or DEFAULT_MIME_TYPE,
        )

    async def record_stream(
        self,
        *,
        chunks: Any,
        store: Any,
        execution_id: int,
        test_case_id: int,
        assertion_id: str,
        assertion_type: str,
        status: str,
        storage: Optional[str] = None,
        key: Optional[str] = None,
        result_id: Optional[int] = None,
        source: Optional[str] = None,
        step_index: Optional[int] = None,
        mime_type: str = DEFAULT_MIME_TYPE,
        max_bytes: Optional[int] = None,
    ) -> ResultEvidence:
        """流式写入对象存储并登记元数据行（不把整包读入内存）。"""
        target = str(storage or "").strip().lower()
        if target == "db_inline":
            target = "inline"
        if not target:
            store_name = str(getattr(store, "storage_name", "") or "").strip().lower()
            target = store_name if store_name in ("local", "s3") else "local"
        if target not in ("local", "s3"):
            raise ValueError(f"不支持的外置证据存储方式: {storage!r}")
        put_stream = getattr(store, "put_stream", None)
        if not callable(put_stream):
            raise ValueError("EvidenceStore 不支持流式写入")
        stream_key = key or f"executions/{execution_id}/cases/{test_case_id}/evidence/stream"
        resolved_mime = mime_type or DEFAULT_MIME_TYPE
        stored = put_stream(
            stream_key,
            chunks,
            mime_type=resolved_mime,
            max_bytes=max_bytes,
        )
        return await self.record_stored(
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

    def read_bytes(self, evidence: Any, store: Any | None = None) -> bytes:
        """读取证据原始字节并校验摘要；缺失/损坏/不匹配抛异常（不返回空成功）。"""
        storage = str(_field(evidence, "storage") or "").strip().lower()
        if storage == "db_inline":
            storage = "inline"
        payload = _field(evidence, "payload")
        uri = _field(evidence, "uri")
        expected_sha = str(_field(evidence, "sha256") or "").strip().lower() or None
        digest = str(_field(evidence, "digest") or "").strip().lower() or None

        if storage in ("local", "s3"):
            if not uri or not isinstance(uri, str):
                raise ValueError(f"{storage} 证据缺少 uri 元数据")
            if store is None:
                raise ValueError(f"读取 {storage} 证据必须提供 EvidenceStore 实例")
            data = store.get(uri)
            actual = hashlib.sha256(data).hexdigest()
            if expected_sha and actual != expected_sha:
                raise ValueError("证据内容与记录 sha256 不匹配")
            if not expected_sha and digest and len(digest) == _SHA256_LEN and actual != digest:
                raise ValueError("证据内容与记录 digest 不匹配")
            return data

        if storage not in ("", "inline"):
            raise ValueError(f"不支持的证据存储方式: {storage!r}")
        if payload is None:
            raise ValueError("内联证据缺少 payload")
        data = _canonical_json_bytes(payload)
        actual = hashlib.sha256(data).hexdigest()
        if expected_sha and actual != expected_sha:
            raise ValueError("证据内容与记录 sha256 不匹配")
        if not expected_sha and digest and len(digest) == _SHA256_LEN and actual != digest:
            raise ValueError("证据内容与记录 digest 不匹配")
        return data

    async def get_content(self, evidence_id: int, store: Any | None = None) -> bytes | None:
        """按证据 ID 读取并校验内容字节；行不存在返回 None。"""
        row = await self.get(evidence_id)
        if row is None:
            return None
        return self.read_bytes(row, store)

    async def list_storage_references(self) -> list[tuple[str, str]]:
        """返回所有带 URI 的证据引用 ``[(storage, uri)]``（GC mark 阶段，保守包含全部）。"""
        result = await self.session.execute(
            select(ResultEvidence.storage, ResultEvidence.uri)
            .where(ResultEvidence.uri.is_not(None))
            .order_by(ResultEvidence.id.asc())
        )
        references: list[tuple[str, str]] = []
        for storage, uri in result.all():
            if not uri:
                continue
            uri_text = str(uri)
            normalized = str(storage or "").strip().lower()
            if normalized == "db_inline":
                normalized = "inline"
            if not normalized:
                normalized = "s3" if uri_text.startswith("s3://") else "local"
            references.append((normalized, uri_text))
        return references

    async def gc_orphan_objects(
        self,
        store: Any,
        *,
        apply: bool = False,
        older_than_days: float = 30,
        batch_size: int = 500,
        limit: Optional[int] = None,
        now: Any = None,
    ) -> dict[str, Any]:
        """对对象存储执行 mark-and-sweep：只删除 DB 未引用且超过保留期的对象。

        - 引用保护：``result_evidence`` 中任意 URI 与对象 URI 相同即受保护；
        - 对象时间来自 ``store.list_objects()`` 返回的 ``last_modified``，缺失时保守跳过；
        - ``apply=False``（默认 dry-run）只统计不调用 ``store.delete``；
        - ``limit`` 限制本轮最多删除（dry-run 为最多报告）的对象数；``batch_size`` 控制
          删除分块；单对象删除失败计入 ``failed`` 不中断其余对象。
        """
        if older_than_days < 0:
            raise ValueError("older_than_days 不能为负数")
        if batch_size < 1:
            raise ValueError("batch_size 必须为正整数")
        if limit is not None and limit < 1:
            raise ValueError("limit 必须为正整数")
        if now is None:
            now_dt = datetime.now(timezone.utc)
        elif isinstance(now, datetime):
            now_dt = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
        else:
            now_dt = datetime.fromtimestamp(float(now), tz=timezone.utc)
        cutoff_ts = now_dt.timestamp() - float(older_than_days) * 86400.0
        cutoff_iso = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")

        references = await self.list_storage_references()
        # R-06：evidence_assets 登记的对象同样受引用保护（旧库/单表测试无此表时降级）。
        try:
            from app.repositories.evidence_asset_repo import EvidenceAssetRepository

            references = list(references) + list(
                await EvidenceAssetRepository(self.session).list_storage_references()
            )
        except Exception:  # noqa: BLE001 - 资产表未迁移或测试单表场景不改引用保护主流程
            pass
        referenced_uris = {uri for _storage, uri in references}
        objects = list(store.list_objects())
        storage_name = str(getattr(store, "storage_name", "unknown"))

        scanned = len(objects)
        referenced_objects = 0
        orphans = 0
        recent = 0
        unknown_age = 0
        eligible: list[tuple[float, str]] = []
        for obj in objects:
            uri_value = _field(obj, "uri") or _field(obj, "key")
            if not uri_value:
                unknown_age += 1
                continue
            uri_text = str(uri_value)
            if uri_text in referenced_uris:
                referenced_objects += 1
                continue
            orphans += 1
            last_modified = _to_utc_timestamp(_field(obj, "last_modified"))
            if last_modified is None:
                unknown_age += 1
                continue
            if last_modified > cutoff_ts:
                recent += 1
                continue
            eligible.append((last_modified, uri_text))

        eligible.sort(key=lambda item: (item[0], item[1]))
        limit_skipped = max(0, len(eligible) - limit) if limit is not None else 0
        selected = eligible[:limit] if limit is not None else eligible

        deleted = 0
        failed = 0
        errors: list[str] = []
        deleted_uris: list[str] = []
        would_delete_uris = [uri for _ts, uri in selected]
        if apply:
            for start in range(0, len(selected), batch_size):
                for _ts, uri_text in selected[start:start + batch_size]:
                    try:
                        store.delete(uri_text)
                    except Exception as exc:  # 单对象失败不阻断其余对象
                        failed += 1
                        errors.append(f"{uri_text}: {type(exc).__name__}: {str(exc)[:160]}")
                        continue
                    deleted += 1
                    deleted_uris.append(uri_text)
            would_delete_uris = []

        return {
            "dry_run": not apply,
            "backend": storage_name,
            "older_than_days": older_than_days,
            "cutoff": cutoff_iso,
            "generated_at": now_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "references": len(references),
            "scanned": scanned,
            "referenced_objects": referenced_objects,
            "orphans": orphans,
            "recent": recent,
            "unknown_age": unknown_age,
            "eligible": len(eligible),
            "limit_skipped": limit_skipped,
            "selected": len(selected),
            "deleted": deleted,
            "would_delete": len(selected) if not apply else 0,
            "deleted_uris": deleted_uris,
            "would_delete_uris": would_delete_uris,
            "failed": failed,
            "errors": errors,
        }

    async def backfill_metadata(
        self,
        store: Any | None = None,
        *,
        dry_run: bool = True,
        batch_size: int = 200,
        offload: bool = False,
        inline_max_bytes: Optional[int] = None,
        limit: Optional[int] = None,
        after_id: int = 0,
    ) -> dict[str, Any]:
        """为既有 result_evidence 行补齐 sha256/size/mime/digest，可选把大 payload 迁到本地存储。

        - ``dry_run=True``（默认）只统计不写对象也不改行；
        - ``offload=False`` 保留内联 payload（向后兼容），仅补元数据；
        - ``offload=True`` 时超过阈值的 payload 写入 store 并清空内联 payload 存 URI/元数据；
        - 按 id 游标分批（可断点续跑，``after_id``），重复执行幂等。
        """
        if batch_size < 1:
            raise ValueError("batch_size 必须为正整数")
        if limit is not None and limit < 1:
            raise ValueError("limit 必须为正整数")
        threshold = _resolve_inline_max_bytes(inline_max_bytes)
        summary: dict[str, Any] = {
            "dry_run": bool(dry_run),
            "scanned": 0,
            "updated": 0,
            "skipped": 0,
            "missing_payload": 0,
            "errors": 0,
            "would_update": 0,
            "would_offload": 0,
            "offloaded": 0,
            "bytes_scanned": 0,
            "offload_bytes": 0,
            "error_details": [],
        }
        cursor = after_id or 0
        remaining: Optional[int] = limit

        while remaining is None or remaining > 0:
            fetch = batch_size if remaining is None else min(batch_size, remaining)
            result = await self.session.execute(
                select(ResultEvidence)
                .where(ResultEvidence.id > cursor)
                .order_by(ResultEvidence.id.asc())
                .limit(fetch)
            )
            rows = list(result.scalars().all())
            if not rows:
                break
            for row in rows:
                cursor = row.id
                summary["scanned"] += 1
                try:
                    self._backfill_row(
                        row,
                        store=store,
                        dry_run=dry_run,
                        offload=offload,
                        threshold=threshold,
                        summary=summary,
                    )
                except Exception as exc:  # 单行失败不阻断批次
                    summary["errors"] += 1
                    summary["error_details"].append(
                        f"id={row.id}: {type(exc).__name__}: {exc}"[:300]
                    )
            if not dry_run:
                await self.session.flush()
            if remaining is not None:
                remaining -= len(rows)
            if len(rows) < fetch:
                break
        return summary

    def _backfill_row(
        self,
        row: ResultEvidence,
        *,
        store: Any | None,
        dry_run: bool,
        offload: bool,
        threshold: int,
        summary: dict[str, Any],
    ) -> None:
        payload = row.payload
        storage = str(row.storage or "").strip().lower()
        if storage == "db_inline":
            storage = "inline"
        if payload is None:
            if storage in ("local", "s3") and row.uri:
                summary["skipped"] += 1
            else:
                summary["missing_payload"] += 1
            return

        data = _canonical_json_bytes(payload)
        digest = hashlib.sha256(data).hexdigest()
        size = len(data)
        mime = row.mime_type or DEFAULT_MIME_TYPE
        summary["bytes_scanned"] += size
        should_offload = bool(offload and size > threshold)

        if should_offload:
            already_done = (
                storage == "local"
                and bool(row.uri)
                and row.sha256 == digest
                and row.size_bytes == size
                and row.mime_type == mime
                and row.digest == digest
            )
            if already_done:
                summary["skipped"] += 1
                return
            if dry_run:
                summary["would_update"] += 1
                summary["would_offload"] += 1
                summary["offload_bytes"] += size
                return
            if store is None:
                raise ValueError("offload 回填必须提供 EvidenceStore 实例")
            key = f"executions/{row.execution_id}/cases/{row.test_case_id}/evidence/{digest}.json"
            stored = store.put(key, data, mime_type=mime)
            if stored.sha256 != digest:
                raise ValueError("证据存储返回的 sha256 与内容不一致")
            row.storage = "local"
            row.uri = stored.uri
            row.sha256 = stored.sha256
            row.size_bytes = stored.size_bytes
            row.mime_type = mime
            row.digest = stored.sha256
            row.payload = None
            summary["updated"] += 1
            summary["offloaded"] += 1
            summary["offload_bytes"] += size
            return

        target_storage = storage or "inline"
        if target_storage not in ("inline", "local", "s3"):
            target_storage = "inline"
        changed = (
            row.sha256 != digest
            or row.size_bytes != size
            or row.mime_type != mime
            or row.digest != digest
            or (row.storage or "") != target_storage
        )
        if not changed:
            summary["skipped"] += 1
            return
        if dry_run:
            summary["would_update"] += 1
            return
        row.storage = target_storage
        row.sha256 = digest
        row.size_bytes = size
        row.mime_type = mime
        row.digest = digest
        # 保留 payload 以兼容旧读取路径（offload=False）。
        summary["updated"] += 1
