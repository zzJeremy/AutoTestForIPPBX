"""统一证据资产 Repository（R-06 follow-up）。

架构约束：repositories 层不得依赖 services 层（见 tests/architecture/test_layering.py），
因此本模块不 import ``app.services.evidence_store``，仅以鸭子类型接收 store 对象
（``put`` / ``put_stream`` / ``storage_name``），异常与硬语义读取由 API/脚本层统一映射。

职责：
- ``record``：按原始字节写入 EvidenceStore 并登记元数据，或按已有 URI/sha256 显式登记；
- ``record_existing_file``：回填辅助，安全解析路径、分块读取/哈希/写入存储并登记；
- ``discover_local_files``：按白名单发现本地 PCAP/SIPp 日志（只读、确定性排序）；
- ``backfill_from_legacy``：扫描旧表引用路径（TestResult.screenshot_path /
  UgLogSession.archive_path 及调用方附加项），可选发现本地文件并按唯一执行时间窗
  关联，默认 dry-run、按 sha/kind/execution 幂等；
- 查询/计数/删除/重复检测方法供 API 与审计脚本使用。
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.evidence_asset import ASSET_KINDS, EvidenceAsset
from app.models.test_execution import TestExecution
from app.models.test_result import TestResult
from app.models.pbx_log import UgLogSession
from app.repositories.base import BaseRepository

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_STORAGE_VALUES = ("local", "s3")
_READ_CHUNK_SIZE = 1024 * 1024
_DEFAULT_MIME_BY_KIND = {
    "screenshot": "image/png",
    "pcap": "application/vnd.tcpdump.pcap",
    "pbx_log_archive": "application/gzip",
    "sipp_log": "text/plain",
    "other": "application/octet-stream",
}

# 本地自动发现允许的文件类型：只接受明确白名单，避免把任意文件当成证据资产。
_LOCAL_DISCOVER_KINDS = ("pcap", "sipp_log")
_PCAP_EXTENSIONS = (".pcap", ".pcapng")
_SIPP_LOG_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*_"
    r"(?:messages\.log|screen\.log|errors\.log|stats\.csv|injection\.csv)$"
)
_FILENAME_TS_RE = re.compile(r"(?<!\d)(\d{8})_(\d{6})(?:_(\d{1,6}))?(?!\d)")
_DISCOVERY_DETAIL_LIMIT = 20


def _field(asset: Any, name: str, default: Any = None) -> Any:
    if isinstance(asset, Mapping):
        return asset.get(name, default)
    return getattr(asset, name, default)


def _validate_execution_id(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("execution_id 必须为正整数")
    return value


def _validate_optional_id(value: Any, name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} 必须为正整数或 None")
    return value


def _normalize_kind(kind: Any) -> str:
    if not isinstance(kind, str):
        raise ValueError(f"不支持的证据资产类型: {kind!r}")
    normalized = kind.strip().lower()
    if normalized not in ASSET_KINDS:
        raise ValueError(f"不支持的证据资产类型: {kind!r}")
    return normalized


def _normalize_kind_filter(kind: Any) -> Optional[str]:
    if kind is None:
        return None
    return _normalize_kind(kind)


def _default_mime(kind: str) -> str:
    return _DEFAULT_MIME_BY_KIND.get(kind, "application/octet-stream")


def _resolve_mime(kind: str, mime_type: Any) -> str:
    if mime_type is None:
        return _default_mime(kind)
    if not isinstance(mime_type, str):
        raise ValueError("mime_type 必须为字符串")
    cleaned = mime_type.strip()
    if not cleaned:
        return _default_mime(kind)
    if len(cleaned) > 100 or "\x00" in cleaned:
        raise ValueError("mime_type 无效")
    return cleaned


def _validate_sha256(value: Any, *, required: bool = True) -> Optional[str]:
    if value is None:
        if required:
            raise ValueError("缺少 sha256")
        return None
    if not isinstance(value, str):
        raise ValueError("sha256 必须为字符串")
    normalized = value.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ValueError("sha256 必须为 64 位十六进制")
    return normalized


def _validate_storage(value: Any, store: Any | None, *, explicit: bool) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("db_inline", "inline"):
        raise ValueError(f"证据资产不支持内联存储: {value!r}")
    store_name = str(getattr(store, "storage_name", "") or "").strip().lower()
    if not raw:
        target = store_name if store_name in _STORAGE_VALUES else "local"
    else:
        if raw not in _STORAGE_VALUES:
            raise ValueError(f"不支持的证据资产存储方式: {value!r}")
        target = raw
        if explicit and store_name in _STORAGE_VALUES and store_name != target:
            raise ValueError(
                f"证据存储后端不匹配: 请求 {target}, 实际 {store_name}"
            )
    return target


def _validate_key(key: Any) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("证据 key 必须为非空字符串")
    if "\x00" in key or "\\" in key:
        raise ValueError("证据 key 含非法字符")
    if key.startswith("/") or any(
        part in ("", ".", "..") for part in key.split("/")
    ):
        raise ValueError(f"证据 key 存在路径逃逸风险: {key!r}")
    return key


def _validate_uri(uri: Any, sha256: Optional[str]) -> str:
    if not isinstance(uri, str) or not uri.strip():
        raise ValueError("证据资产缺少 uri")
    if len(uri) > 500:
        raise ValueError("证据资产 uri 过长")
    if "\x00" in uri or "\\" in uri:
        raise ValueError("证据资产 uri 含非法字符")
    if sha256 is not None:
        tail = uri.rstrip("/").rsplit("/", 1)[-1].lower()
        if tail != sha256:
            raise ValueError("证据资产 URI 与 sha256 不一致")
    return uri


def _validate_size(value: Any, *, required: bool = False) -> Optional[int]:
    if value is None:
        if required:
            raise ValueError("缺少 size_bytes")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("size_bytes 必须为非负整数")
    return value


def _validate_original_path(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("original_path 必须为非空字符串")
    if len(value) > 500 or "\x00" in value:
        raise ValueError("original_path 无效或超过 500 字符")
    return value


def _validate_limit(limit: Any, *, default: int) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit 必须为正整数")
    return limit


def _resolve_asset_path(path: Any, base_dir: Any) -> Path:
    """把旧证据路径解析到 ``base_dir`` 内，拒绝穿越/符号链接逃逸。"""
    if base_dir is None:
        raise ValueError("解析证据资产路径必须提供 base_dir")
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError("证据路径必须为非空字符串")
    raw = str(path)
    if "\x00" in raw:
        raise ValueError("证据路径含非法字符")
    root = Path(base_dir).expanduser().resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"证据路径越出允许目录: {raw!r}")
    if not resolved.is_file():
        raise FileNotFoundError(raw)
    return resolved


def _inspect_asset_file(path: Any, base_dir: Any) -> tuple[Path, str, int]:
    resolved = _resolve_asset_path(path, base_dir)
    digest = hashlib.sha256()
    size = 0
    with resolved.open("rb") as handle:
        while True:
            chunk = handle.read(_READ_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return resolved, digest.hexdigest(), size


def _file_chunks(resolved: Path):
    with resolved.open("rb") as handle:
        while True:
            chunk = handle.read(_READ_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk


def _default_asset_roots() -> dict[str, Path]:
    from app.config import get_settings

    settings = get_settings()
    data_dir = Path(settings.data_dir)
    return {
        "screenshot": Path(settings.screenshot_dir),
        "pcap": Path(settings.pcap_dir),
        "pbx_log_archive": Path(settings.pbx_log_dir or str(data_dir / "pbx_log")),
        "sipp_log": data_dir / "sipp_logs",
        "other": data_dir,
    }


def _is_supported_local_file(kind: str, filename: str) -> bool:
    """判断文件名是否属于本地自动发现的类型白名单。"""
    if not filename or filename.startswith(".") or "\x00" in filename:
        return False
    if kind == "pcap":
        return Path(filename).suffix.lower() in _PCAP_EXTENSIONS
    if kind == "sipp_log":
        return _SIPP_LOG_NAME_RE.fullmatch(filename) is not None
    return False


def _parse_filename_timestamp(filename: str) -> Optional[datetime]:
    """从文件名解析 ``YYYYMMDD_HHMMSS[_ffffff]``（UTC）；无/非法返回 None。"""
    for match in _FILENAME_TS_RE.finditer(filename):
        date_part, time_part, frac_part = match.groups()
        try:
            base = datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
        except ValueError:
            continue
        microsecond = 0
        if frac_part:
            microsecond = int(frac_part.ljust(6, "0")[:6])
        return base.replace(tzinfo=timezone.utc, microsecond=microsecond)
    return None


def _coerce_utc_datetime(value: Any, name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError(f"{name} 不能为空")
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"{name} 不是合法的 ISO 时间") from exc
    else:
        raise ValueError(f"{name} 必须为 datetime 或 ISO 字符串")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_execution_windows(windows: Any) -> list[dict[str, Any]]:
    """把执行时间窗口输入规整为 UTC 的 ``{execution_id,start_time,end_time}`` 列表。

    支持映射（``{"execution_id"|"id", "start_time"|"start", "end_time"|"end"}``）、
    ``{execution_id: (start, end)}`` 以及 ``(execution_id, start, end)`` 序列。
    缺少 start/end（未关闭执行）的窗口跳过；非法 id 或时间抛 ValueError。
    """
    if windows is None:
        return []

    entries: list[Any] = []
    if isinstance(windows, Mapping):
        if "execution_id" in windows or "id" in windows:
            entries.append(windows)
        else:
            for key, value in windows.items():
                if isinstance(value, Mapping):
                    entry = dict(value)
                    entry.setdefault("execution_id", key)
                    entries.append(entry)
                elif isinstance(value, (tuple, list)) and len(value) >= 2:
                    entries.append((key, value[0], value[1]))
                else:
                    raise ValueError("execution_windows 映射值格式无效")
    else:
        entries = list(windows)

    normalized: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, Mapping):
            raw_id = item.get("execution_id", item.get("id"))
            raw_start = item.get("start_time", item.get("start"))
            raw_end = item.get("end_time", item.get("end"))
        elif isinstance(item, (tuple, list)) and len(item) >= 3:
            raw_id, raw_start, raw_end = item[0], item[1], item[2]
        else:
            raise ValueError(
                "execution_windows 每项必须为映射或 (execution_id, start, end)"
            )
        if raw_start is None or raw_end is None:
            continue
        execution = _validate_execution_id(raw_id)
        start_time = _coerce_utc_datetime(raw_start, "start_time")
        end_time = _coerce_utc_datetime(raw_end, "end_time")
        if end_time < start_time:
            raise ValueError("执行窗口 end_time 早于 start_time")
        normalized.append(
            {
                "execution_id": execution,
                "start_time": start_time,
                "end_time": end_time,
            }
        )
    return normalized


def _discover_files_under_root(kind: str, root: Any) -> list[dict[str, Any]]:
    """扫描单个根目录下的白名单本地文件（不跟随符号链接，结果确定性排序）。"""
    if root is None:
        return []
    root_path = Path(root).expanduser()
    try:
        if not root_path.exists() or not root_path.is_dir():
            return []
        root_real = root_path.resolve()
    except OSError:
        return []

    discovered: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(
        root_real, topdown=True, followlinks=False
    ):
        current = Path(dirpath)
        # 不进入符号链接目录，避免环与越界；排序保证遍历顺序确定。
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            candidate_dir = current / dirname
            if candidate_dir.is_symlink():
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            if not _is_supported_local_file(kind, filename):
                continue
            candidate = current / filename
            try:
                if candidate.is_symlink():
                    continue
                stat_result = candidate.lstat()
                if not stat.S_ISREG(stat_result.st_mode):
                    continue
                resolved = candidate.resolve()
                if not resolved.is_relative_to(root_real) or not resolved.is_file():
                    continue
            except OSError:
                continue
            filename_ts = _parse_filename_timestamp(filename)
            if filename_ts is not None:
                timestamp = filename_ts
                source = "filename"
            else:
                timestamp = datetime.fromtimestamp(
                    stat_result.st_mtime, tz=timezone.utc
                )
                source = "mtime"
            discovered.append(
                {
                    "kind": kind,
                    "path": str(resolved),
                    "filename": filename,
                    "timestamp": timestamp,
                    "timestamp_source": source,
                }
            )
    discovered.sort(key=lambda item: item["path"])
    return discovered


class EvidenceAssetRepository(BaseRepository[EvidenceAsset]):
    """统一证据资产元数据仓库。"""

    def __init__(self, session: AsyncSession):
        super().__init__(EvidenceAsset, session)

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    async def record(
        self,
        *,
        execution_id: int,
        kind: str,
        data: bytes | bytearray | memoryview | None = None,
        store: Any | None = None,
        storage: str | None = None,
        uri: str | None = None,
        sha256: str | None = None,
        size_bytes: int | None = None,
        result_id: Optional[int] = None,
        test_case_id: Optional[int] = None,
        mime_type: Optional[str] = None,
        original_path: Optional[str] = None,
        key: Optional[str] = None,
    ) -> EvidenceAsset:
        """登记一条资产：有字节时写 EvidenceStore；否则按显式元数据登记。"""
        execution = _validate_execution_id(execution_id)
        asset_kind = _normalize_kind(kind)
        result = _validate_optional_id(result_id, "result_id")
        case_id = _validate_optional_id(test_case_id, "test_case_id")
        resolved_mime = _resolve_mime(asset_kind, mime_type)
        original = _validate_original_path(original_path)

        if data is not None:
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise ValueError("证据资产内容必须为 bytes")
            payload = bytes(data)
            computed_sha = hashlib.sha256(payload).hexdigest()
            computed_size = len(payload)
            if sha256 is not None:
                expected = _validate_sha256(sha256)
                if expected != computed_sha:
                    raise ValueError("提供的 sha256 与内容不一致")
            target = _validate_storage(storage, store, explicit=True)
            if store is None:
                raise ValueError(f"{target} 证据资产写入必须提供 EvidenceStore 实例")
            put = getattr(store, "put", None)
            if not callable(put):
                raise ValueError("EvidenceStore 缺少 put 方法")
            asset_key = _validate_key(
                key or f"executions/{execution}/assets/{asset_kind}/{computed_sha}"
            )
            stored = put(asset_key, payload, mime_type=resolved_mime)
            stored_uri = _field(stored, "uri")
            stored_sha = _validate_sha256(_field(stored, "sha256"))
            if stored_sha != computed_sha:
                raise ValueError("证据存储返回的 sha256 与内容不一致")
            stored_size = _field(stored, "size_bytes")
            if stored_size is None:
                stored_size = computed_size
            if (
                isinstance(stored_size, bool)
                or not isinstance(stored_size, int)
                or stored_size != computed_size
            ):
                raise ValueError("证据存储返回的 size_bytes 与内容不一致")
            final_uri = _validate_uri(stored_uri, computed_sha)
            final_sha = computed_sha
            final_size = computed_size
        else:
            target = _validate_storage(storage, store, explicit=storage is not None)
            if store is not None:
                actual = str(getattr(store, "storage_name", "") or "").strip().lower()
                if actual in _STORAGE_VALUES and actual != target:
                    raise ValueError(
                        f"证据存储后端不匹配: 请求 {target}, 实际 {actual}"
                    )
            final_sha = _validate_sha256(sha256)
            final_uri = _validate_uri(uri, final_sha)
            final_size = _validate_size(size_bytes, required=True)

        return await self.create(
            execution_id=execution,
            result_id=result,
            test_case_id=case_id,
            kind=asset_kind,
            storage=target,
            uri=final_uri,
            sha256=final_sha,
            size_bytes=final_size,
            mime_type=resolved_mime,
            original_path=original,
        )

    async def record_existing_file(
        self,
        path: str | Path,
        kind: str,
        *,
        execution_id: int,
        base_dir: str | Path,
        store: Any | None = None,
        dry_run: bool = False,
        storage: str | None = None,
        result_id: Optional[int] = None,
        test_case_id: Optional[int] = None,
        mime_type: Optional[str] = None,
        original_path: Optional[str] = None,
        key: Optional[str] = None,
    ) -> EvidenceAsset | dict[str, Any]:
        """回填辅助：安全读取旧文件、计算 sha256/size，写入存储并登记。

        ``dry_run=True`` 只校验路径并统计哈希/大小，不写对象存储也不入库，
        返回元数据摘要字典；否则返回新建的 ``EvidenceAsset`` 行。
        """
        execution = _validate_execution_id(execution_id)
        asset_kind = _normalize_kind(kind)
        result = _validate_optional_id(result_id, "result_id")
        case_id = _validate_optional_id(test_case_id, "test_case_id")
        resolved_mime = _resolve_mime(asset_kind, mime_type)
        original = _validate_original_path(
            original_path if original_path is not None else str(path)
        )
        if len(original) > 500:
            original = original[:500]

        resolved, computed_sha, computed_size = _inspect_asset_file(path, base_dir)
        if dry_run:
            return {
                "dry_run": True,
                "would_record": True,
                "kind": asset_kind,
                "execution_id": execution,
                "result_id": result,
                "test_case_id": case_id,
                "sha256": computed_sha,
                "size_bytes": computed_size,
                "mime_type": resolved_mime,
                "original_path": original,
            }

        target = _validate_storage(storage, store, explicit=storage is not None)
        if store is None:
            raise ValueError(f"{target} 证据资产写入必须提供 EvidenceStore 实例")
        if store is not None:
            actual = str(getattr(store, "storage_name", "") or "").strip().lower()
            if actual in _STORAGE_VALUES and actual != target:
                raise ValueError(
                    f"证据存储后端不匹配: 请求 {target}, 实际 {actual}"
                )
        asset_key = _validate_key(
            key or f"executions/{execution}/assets/{asset_kind}/{computed_sha}"
        )
        put_stream = getattr(store, "put_stream", None)
        if callable(put_stream):
            stored = put_stream(
                asset_key,
                _file_chunks(resolved),
                mime_type=resolved_mime,
            )
        else:
            put = getattr(store, "put", None)
            if not callable(put):
                raise ValueError("EvidenceStore 缺少 put/put_stream 方法")
            stored = put(asset_key, resolved.read_bytes(), mime_type=resolved_mime)
        stored_sha = _validate_sha256(_field(stored, "sha256"))
        if stored_sha != computed_sha:
            raise ValueError("证据存储返回的 sha256 与文件内容不一致")
        stored_size = _field(stored, "size_bytes")
        if stored_size is None:
            stored_size = computed_size
        if (
            isinstance(stored_size, bool)
            or not isinstance(stored_size, int)
            or stored_size != computed_size
        ):
            raise ValueError("证据存储返回的 size_bytes 与文件内容不一致")
        stored_uri = _validate_uri(_field(stored, "uri"), computed_sha)

        return await self.record(
            execution_id=execution,
            kind=asset_kind,
            store=store,
            storage=target,
            uri=stored_uri,
            sha256=computed_sha,
            size_bytes=computed_size,
            result_id=result,
            test_case_id=case_id,
            mime_type=resolved_mime,
            original_path=original,
        )

    # ------------------------------------------------------------------
    # 查询/计数/删除
    # ------------------------------------------------------------------
    async def list_by_execution(
        self,
        execution_id: int,
        *,
        kind: Optional[str] = None,
        limit: int | None = 500,
    ) -> List[EvidenceAsset]:
        execution = _validate_execution_id(execution_id)
        asset_kind = _normalize_kind_filter(kind)
        resolved_limit = _validate_limit(limit, default=500)
        query = select(EvidenceAsset).where(
            EvidenceAsset.execution_id == execution
        )
        if asset_kind is not None:
            query = query.where(EvidenceAsset.kind == asset_kind)
        query = query.order_by(EvidenceAsset.id.asc()).limit(resolved_limit)
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def list_by_kind(
        self,
        kind: str,
        *,
        limit: int | None = 500,
    ) -> List[EvidenceAsset]:
        asset_kind = _normalize_kind(kind)
        resolved_limit = _validate_limit(limit, default=500)
        result = await self.session.execute(
            select(EvidenceAsset)
            .where(EvidenceAsset.kind == asset_kind)
            .order_by(EvidenceAsset.id.asc())
            .limit(resolved_limit)
        )
        return list(result.scalars().all())

    async def get_by_sha256(
        self,
        sha256: str,
        *,
        kind: Optional[str] = None,
        limit: int | None = 100,
    ) -> List[EvidenceAsset]:
        digest = _validate_sha256(sha256)
        asset_kind = _normalize_kind_filter(kind)
        resolved_limit = _validate_limit(limit, default=100)
        query = select(EvidenceAsset).where(EvidenceAsset.sha256 == digest)
        if asset_kind is not None:
            query = query.where(EvidenceAsset.kind == asset_kind)
        query = query.order_by(EvidenceAsset.id.asc()).limit(resolved_limit)
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def find_duplicate_sha(
        self,
        sha256: str,
        *,
        kind: Optional[str] = None,
        execution_id: Optional[int] = None,
    ) -> Optional[EvidenceAsset]:
        """返回首个同 sha（可选 kind/execution 范围）的已登记资产，用于幂等回填。"""
        digest = _validate_sha256(sha256)
        asset_kind = _normalize_kind_filter(kind)
        query = select(EvidenceAsset).where(EvidenceAsset.sha256 == digest)
        if asset_kind is not None:
            query = query.where(EvidenceAsset.kind == asset_kind)
        if execution_id is not None:
            query = query.where(
                EvidenceAsset.execution_id
                == _validate_execution_id(execution_id)
            )
        query = query.order_by(EvidenceAsset.id.asc()).limit(1)
        result = await self.session.execute(query)
        return result.scalars().first()

    async def count_by_kind(
        self,
        kind: str,
        *,
        execution_id: Optional[int] = None,
    ) -> int:
        asset_kind = _normalize_kind(kind)
        query = select(func.count()).select_from(EvidenceAsset).where(
            EvidenceAsset.kind == asset_kind
        )
        if execution_id is not None:
            query = query.where(
                EvidenceAsset.execution_id
                == _validate_execution_id(execution_id)
            )
        result = await self.session.execute(query)
        return int(result.scalar() or 0)

    async def delete_asset(self, asset_id: int) -> bool:
        """删除资产元数据行（幂等：不存在返回 False；不删除对象存储内容）。"""
        if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id < 1:
            raise ValueError("asset_id 必须为正整数")
        return await self.delete(asset_id)

    async def list_storage_references(self) -> list[tuple[str, str]]:
        """返回所有带 uri 的资产引用 ``[(storage, uri)]``（供 GC/审计使用）。"""
        result = await self.session.execute(
            select(EvidenceAsset.storage, EvidenceAsset.uri)
            .where(EvidenceAsset.uri.is_not(None))
            .order_by(EvidenceAsset.id.asc())
        )
        references: list[tuple[str, str]] = []
        for storage, uri in result.all():
            if not uri:
                continue
            normalized = str(storage or "").strip().lower()
            if not normalized:
                normalized = "s3" if str(uri).startswith("s3://") else "local"
            references.append((normalized, str(uri)))
        return references

    # ------------------------------------------------------------------
    # 旧数据回填 / 本地自动发现
    # ------------------------------------------------------------------
    def discover_local_files(
        self,
        *,
        kinds: Iterable[str] | str | None = None,
        roots: Mapping[str, Any] | None = None,
        discover_since: Any = None,
    ) -> list[dict[str, Any]]:
        """发现本地 PCAP / SIPp 日志候选文件（只读、不查库、确定性排序）。

        - 仅扫描 ``pcap`` 与 ``sipp_log`` 两类白名单文件；
        - 仅普通文件：跳过目录、符号链接与根目录逃逸路径；
        - 每个候选附带有效时间戳：优先文件名中的 UTC 时间，否则文件 mtime（UTC）；
        - ``discover_since`` 可选的 UTC 时间下界（早于该时间的文件不返回）。
        """
        if kinds is None:
            selected = list(_LOCAL_DISCOVER_KINDS)
        else:
            raw_kinds = kinds.split(",") if isinstance(kinds, str) else list(kinds)
            selected = []
            for item in raw_kinds:
                normalized = _normalize_kind(item)
                if (
                    normalized in _LOCAL_DISCOVER_KINDS
                    and normalized not in selected
                ):
                    selected.append(normalized)
        if roots is None:
            resolved_roots = _default_asset_roots()
        else:
            resolved_roots = {str(k): v for k, v in roots.items()}
        since = (
            _coerce_utc_datetime(discover_since, "discover_since")
            if discover_since is not None
            else None
        )
        files: list[dict[str, Any]] = []
        for kind in selected:
            for item in _discover_files_under_root(kind, resolved_roots.get(kind)):
                if since is not None and item["timestamp"] < since:
                    continue
                files.append(item)
        files.sort(key=lambda item: (item["kind"], item["path"]))
        return files

    async def backfill_from_legacy(
        self,
        store: Any | None = None,
        *,
        dry_run: bool = True,
        limit: Optional[int] = None,
        kinds: Iterable[str] | str | None = None,
        roots: Mapping[str, Any] | None = None,
        extra_items: Iterable[Any] | None = None,
        discover_local: bool = False,
        execution_windows: Any | None = None,
        execution_id: Optional[int] = None,
        discover_since: Any = None,
    ) -> dict[str, Any]:
        """扫描旧表引用路径并登记为 evidence_assets（默认 dry-run）。

        - 来源：``test_results.screenshot_path``、``pbx_log_sessions.archive_path``，
          以及调用方传入的 ``extra_items``（映射或 5 元组：
          ``(kind, path, execution_id, result_id, test_case_id)``）；
        - ``discover_local=True`` 时额外扫描白名单本地 PCAP/SIPp 日志，按文件名
          时间戳（或 mtime，UTC）命中唯一执行窗口 ``start_time <= ts <= end_time``
          关联 execution_id；零命中/多命中（unmatched/ambiguous）一律跳过不猜测；
          ``extra_items`` 中显式给出的同一路径优先并排除自动发现重复处理；
          ``execution_id`` 显式覆盖所有发现文件的 execution_id（需与
          ``discover_local=True`` 同用，有误关联风险）；
        - 幂等：按 ``(kind, sha256, execution_id)`` 查重，已登记则跳过；
        - 不删除本地原件；dry-run 不写对象存储也不改数据库。
        """
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit 必须为正整数")
        if not dry_run and store is None:
            raise ValueError("apply 回填必须提供 EvidenceStore 实例")
        if execution_id is not None and not discover_local:
            raise ValueError("execution_id 仅可与 discover_local=True 同时使用")
        override_execution_id = (
            _validate_execution_id(execution_id)
            if execution_id is not None
            else None
        )

        if kinds is None:
            selected_kinds = list(ASSET_KINDS)
        else:
            raw_kinds = kinds.split(",") if isinstance(kinds, str) else list(kinds)
            selected_kinds = []
            for item in raw_kinds:
                normalized = _normalize_kind(item)
                if normalized not in selected_kinds:
                    selected_kinds.append(normalized)

        if roots is None:
            resolved_roots = _default_asset_roots()
        else:
            resolved_roots = {str(k): v for k, v in roots.items()}

        summary: dict[str, Any] = {
            "dry_run": bool(dry_run),
            "backend": (
                str(getattr(store, "storage_name", "") or "")
                if store is not None
                else None
            ),
            "kinds": selected_kinds,
            "scanned": 0,
            "recorded": 0,
            "would_record": 0,
            "skipped": 0,
            "missing": 0,
            "errors": 0,
            "bytes_scanned": 0,
            "error_details": [],
            "discover_local": bool(discover_local),
            "discovered": 0,
            "discovered_matched": 0,
            "discovered_by_kind": {},
            "ambiguous": 0,
            "unmatched": 0,
            "ambiguous_details": [],
            "unmatched_details": [],
        }

        candidates: list[dict[str, Any]] = []
        explicit_path_keys: set[tuple[str, str]] = set()
        if "screenshot" in selected_kinds:
            result = await self.session.execute(
                select(
                    TestResult.id,
                    TestResult.execution_id,
                    TestResult.test_case_id,
                    TestResult.screenshot_path,
                )
                .where(TestResult.screenshot_path.is_not(None))
                .order_by(TestResult.id.asc())
            )
            for row_id, execution_id, test_case_id, raw_path in result.all():
                if not raw_path or not str(raw_path).strip():
                    continue
                candidates.append(
                    {
                        "kind": "screenshot",
                        "path": str(raw_path),
                        "execution_id": execution_id,
                        "result_id": row_id,
                        "test_case_id": test_case_id,
                    }
                )
        if "pbx_log_archive" in selected_kinds:
            result = await self.session.execute(
                select(
                    UgLogSession.id,
                    UgLogSession.execution_id,
                    UgLogSession.test_case_id,
                    UgLogSession.result_id,
                    UgLogSession.archive_path,
                )
                .where(UgLogSession.archive_path.is_not(None))
                .order_by(UgLogSession.id.asc())
            )
            for row_id, execution_id, test_case_id, result_id, raw_path in result.all():
                if not raw_path or not str(raw_path).strip():
                    continue
                candidates.append(
                    {
                        "kind": "pbx_log_archive",
                        "path": str(raw_path),
                        "execution_id": execution_id,
                        "result_id": result_id,
                        "test_case_id": test_case_id,
                    }
                )
        for item in extra_items or ():
            if isinstance(item, Mapping):
                candidate = {
                    "kind": item.get("kind"),
                    "path": item.get("path"),
                    "execution_id": item.get("execution_id"),
                    "result_id": item.get("result_id"),
                    "test_case_id": item.get("test_case_id"),
                }
            else:
                values = list(item)
                if len(values) < 5:
                    raise ValueError(
                        "extra_items 每项必须为映射或 (kind, path, execution_id, "
                        "result_id, test_case_id) 元组"
                    )
                candidate = {
                    "kind": values[0],
                    "path": values[1],
                    "execution_id": values[2],
                    "result_id": values[3],
                    "test_case_id": values[4],
                }
            try:
                normalized = _normalize_kind(candidate["kind"])
            except ValueError:
                if kinds is None:
                    summary["errors"] += 1
                    summary["error_details"].append(
                        f"extra item kind invalid: {candidate['kind']!r}"[:300]
                    )
                    continue
                raise
            if normalized not in selected_kinds:
                continue
            candidate["kind"] = normalized
            candidates.append(candidate)
            try:
                resolved_explicit = _resolve_asset_path(
                    candidate["path"], resolved_roots.get(normalized)
                )
            except (FileNotFoundError, ValueError):
                resolved_explicit = None
            if resolved_explicit is not None:
                explicit_path_keys.add(
                    (normalized, str(resolved_explicit))
                )

        if discover_local:
            discover_kinds = [
                kind
                for kind in selected_kinds
                if kind in _LOCAL_DISCOVER_KINDS
            ]
            discovered_files = (
                self.discover_local_files(
                    kinds=discover_kinds,
                    roots=resolved_roots,
                    discover_since=discover_since,
                )
                if discover_kinds
                else []
            )
            windows: list[dict[str, Any]] = []
            if discovered_files and override_execution_id is None:
                if execution_windows is not None:
                    windows = _normalize_execution_windows(execution_windows)
                else:
                    result = await self.session.execute(
                        select(
                            TestExecution.id,
                            TestExecution.start_time,
                            TestExecution.end_time,
                        )
                        .where(
                            TestExecution.start_time.is_not(None),
                            TestExecution.end_time.is_not(None),
                        )
                        .order_by(TestExecution.id.asc())
                    )
                    windows = _normalize_execution_windows(
                        [
                            (row[0], row[1], row[2])
                            for row in result.all()
                        ]
                    )

            for item in discovered_files:
                asset_kind = item["kind"]
                raw_path = item["path"]
                if (asset_kind, raw_path) in explicit_path_keys:
                    continue
                summary["discovered"] += 1
                summary["discovered_by_kind"][asset_kind] = (
                    summary["discovered_by_kind"].get(asset_kind, 0) + 1
                )
                if override_execution_id is not None:
                    matched_execution: Optional[int] = override_execution_id
                else:
                    timestamp = item["timestamp"]
                    matched_ids = sorted(
                        {
                            window["execution_id"]
                            for window in windows
                            if window["start_time"] <= timestamp <= window["end_time"]
                        }
                    )
                    if not matched_ids:
                        summary["unmatched"] += 1
                        if len(summary["unmatched_details"]) < _DISCOVERY_DETAIL_LIMIT:
                            summary["unmatched_details"].append(
                                f"{asset_kind}:{raw_path}: ts={timestamp.isoformat()}"
                            )
                        continue
                    if len(matched_ids) > 1:
                        summary["ambiguous"] += 1
                        if len(summary["ambiguous_details"]) < _DISCOVERY_DETAIL_LIMIT:
                            summary["ambiguous_details"].append(
                                f"{asset_kind}:{raw_path}: ts={timestamp.isoformat()} "
                                f"executions={matched_ids}"
                            )
                        continue
                    matched_execution = matched_ids[0]
                summary["discovered_matched"] += 1
                candidates.append(
                    {
                        "kind": asset_kind,
                        "path": raw_path,
                        "execution_id": matched_execution,
                        "result_id": None,
                        "test_case_id": None,
                    }
                )

        processed = 0
        for candidate in candidates:
            if limit is not None and processed >= limit:
                break
            processed += 1
            summary["scanned"] += 1
            asset_kind = candidate["kind"]
            raw_path = candidate["path"]
            try:
                execution = _validate_execution_id(candidate["execution_id"])
                root = resolved_roots.get(asset_kind)
                _, sha, size = _inspect_asset_file(raw_path, root)
                summary["bytes_scanned"] += size
                existing = await self.find_duplicate_sha(
                    sha, kind=asset_kind, execution_id=execution
                )
                if existing is not None:
                    summary["skipped"] += 1
                    continue
                if dry_run:
                    summary["would_record"] += 1
                    continue
                row = await self.record_existing_file(
                    raw_path,
                    asset_kind,
                    execution_id=execution,
                    base_dir=root,
                    store=store,
                    dry_run=False,
                    result_id=candidate.get("result_id"),
                    test_case_id=candidate.get("test_case_id"),
                )
                assert isinstance(row, EvidenceAsset)
                summary["recorded"] += 1
            except FileNotFoundError:
                summary["missing"] += 1
            except Exception as exc:  # 单项失败不阻断其余候选
                summary["errors"] += 1
                summary["error_details"].append(
                    f"{asset_kind}:{raw_path}: {type(exc).__name__}: {exc}"[:300]
                )
        return summary

    async def count_by_execution(self, execution_id: int) -> int:
        execution = _validate_execution_id(execution_id)
        result = await self.session.execute(
            select(func.count())
            .select_from(EvidenceAsset)
            .where(EvidenceAsset.execution_id == execution)
        )
        return int(result.scalar() or 0)


__all__ = [
    "EvidenceAssetRepository",
    "ASSET_KINDS",
]
