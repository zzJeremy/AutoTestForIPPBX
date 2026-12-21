"""R-06 证据存储抽象与本地实现（stdlib-only，不引入外部依赖）。

设计要点：
- ``EvidenceStore`` 统一 put/get/exists/delete/verify 语义，URI 为存储无关标识；
- ``LocalEvidenceStore`` 内容寻址 ``<base>/<sha[:2]>/<sha256>``，tmp+os.replace 原子写，
  严格拒绝绝对路径/``..``/反斜杠/NUL 与非法 shape，读取时强制校验内容 SHA-256；
- 小 payload 内联 DB（默认阈值 8 KiB，可通过 ``IPPBX_EVIDENCE_INLINE_MAX_BYTES`` 覆盖），
  大于阈值或显式指定时写入对象存储并只在 DB 存元数据；
- 读路径硬语义：对象缺失/损坏/sha 不匹配一律抛类型化异常，不返回空成功；
  ``EvidenceRead.verified`` 显式标记内容是否已通过摘要校验。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

DEFAULT_INLINE_MAX_BYTES = 8 * 1024
DEFAULT_MIME_TYPE = "application/json"
DEFAULT_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
DEFAULT_S3_PART_SIZE = 5 * 1024 * 1024
DEFAULT_STREAM_CHUNK_SIZE = 64 * 1024
_LOCAL_URI_RE = re.compile(r"^[0-9a-f]{2}/[0-9a-f]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BUCKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_S3_DEFAULT_REGION = "us-east-1"
_S3_DEFAULT_PREFIX = "evidence"
_S3_DEFAULT_TIMEOUT = 5.0
_S3_DEFAULT_PRESIGN_TTL = 300
_S3_MAX_PRESIGN_TTL = 7 * 24 * 3600
_S3_XML_NS = "http://s3.amazonaws.com/doc/2006-03-01/"
_LIFECYCLE_RULE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
DEFAULT_S3_LIFECYCLE_DAYS = 90
DEFAULT_S3_LIFECYCLE_NONCURRENT_DAYS = 0
DEFAULT_S3_LIFECYCLE_ABORT_DAYS = 7
DEFAULT_S3_LIFECYCLE_RULE_ID = "ippbx-evidence-expire"

# 可注入的 HTTP 传输适配器（测试/自定义客户端）：
# (method, url, headers, body, timeout) -> (status, headers, body)
S3Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, dict[str, str], bytes]]


class EvidenceStoreError(RuntimeError):
    """证据存储通用错误。"""


class EvidenceStoreConfigurationError(EvidenceStoreError):
    """证据存储配置/后端不可用。"""


class ConfigurationError(EvidenceStoreConfigurationError):
    """后端配置缺失或不可用（S3 占位实现抛此错误）。"""


class EvidenceNotFoundError(EvidenceStoreError):
    """证据对象不存在。"""


class EvidenceCorruptError(EvidenceStoreError):
    """证据内容损坏或与摘要不匹配。"""


class EvidenceTooLargeError(EvidenceStoreError):
    """流式证据超过允许的最大字节数。"""

    def __init__(self, message: str, *, limit: int | None = None):
        super().__init__(message)
        self.limit = limit


@dataclass(frozen=True)
class StoredEvidence:
    """写入对象存储后的结果元数据。"""

    uri: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class StoredObjectInfo:
    """对象存储中已有对象的元数据（GC/列举用）。"""

    uri: str
    key: str
    size_bytes: int
    last_modified: datetime | None


@dataclass(frozen=True)
class PreparedEvidence:
    """待落库的证据元数据与（可选）内联 payload。"""

    payload: Any | None
    storage: str
    uri: str | None
    sha256: str
    size_bytes: int
    mime_type: str
    digest: str


@dataclass(frozen=True)
class EvidenceRead:
    """读取证据的结果对象；verified 表示内容摘要校验通过。"""

    data: bytes
    sha256: str
    verified: bool
    storage: str
    mime_type: str
    payload: Any | None = None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def serialize_payload(payload: Any) -> bytes:
    """稳定 JSON 序列化：UTF-8、保留非 ASCII、键排序、无多余空白。"""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def payload_digest(data: bytes | str) -> str:
    """计算载荷字节的 SHA-256 十六进制摘要。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return sha256_hex(bytes(data))


def get_inline_max_bytes(explicit: int | None = None) -> int:
    """解析内联阈值：显式参数 > IPPBX_EVIDENCE_INLINE_MAX_BYTES > 默认 8 KiB。"""
    if explicit is not None:
        if explicit < 0:
            raise EvidenceStoreError("inline_max_bytes 不能为负数")
        return int(explicit)
    raw = os.environ.get("IPPBX_EVIDENCE_INLINE_MAX_BYTES", "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return DEFAULT_INLINE_MAX_BYTES
        if value >= 0:
            return value
    return DEFAULT_INLINE_MAX_BYTES


def get_max_upload_bytes(explicit: int | None = None) -> int:
    """解析流式上传上限：显式参数 > IPPBX_EVIDENCE_MAX_UPLOAD_BYTES > 默认 100 MiB。"""
    if explicit is not None:
        if isinstance(explicit, bool) or not isinstance(explicit, int) or explicit < 0:
            raise EvidenceStoreError("max_upload_bytes 不能为负数")
        return int(explicit)
    raw = os.environ.get("IPPBX_EVIDENCE_MAX_UPLOAD_BYTES", "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return DEFAULT_MAX_UPLOAD_BYTES
        if value >= 0:
            return value
    return DEFAULT_MAX_UPLOAD_BYTES


def default_evidence_dir() -> Path:
    """本地证据目录：IPPBX_EVIDENCE_DIR > IPPBX_EVIDENCE_LOCAL_DIR > data_dir/evidence。"""
    for env_name in ("IPPBX_EVIDENCE_DIR", "IPPBX_EVIDENCE_LOCAL_DIR"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            return Path(raw)
    try:
        from app.config import get_settings

        data_dir = Path(get_settings().data_dir)
    except Exception:
        data_dir = Path(__file__).resolve().parents[2] / "data"
    return data_dir / "evidence"


# ---------------------------------------------------------------------------
# URI / key 校验（防路径逃逸）
# ---------------------------------------------------------------------------

def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise EvidenceStoreError("证据 key 必须为非空字符串")
    if "\x00" in key or "\\" in key:
        raise EvidenceStoreError("证据 key 含非法字符")
    path = PurePosixPath(key)
    if path.is_absolute() or any(part in ("", ".", "..") for part in key.split("/")):
        raise EvidenceStoreError(f"证据 key 存在路径逃逸风险: {key!r}")
    return key


def _validate_max_bytes(max_bytes: int | None) -> int | None:
    if max_bytes is None:
        return None
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
        raise EvidenceStoreError("max_bytes 必须为非负整数")
    return max_bytes


def _validate_chunk_size(chunk_size: int) -> int:
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise EvidenceStoreError("chunk_size 必须为正整数")
    return chunk_size


def _iter_checked_chunks(chunks: Any, max_bytes: int | None) -> Iterator[bytes]:
    total = 0
    for chunk in chunks:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise EvidenceStoreError("证据分块必须为 bytes")
        data = bytes(chunk)
        total += len(data)
        if max_bytes is not None and total > max_bytes:
            raise EvidenceTooLargeError(
                f"证据内容超过上限 {max_bytes} 字节", limit=max_bytes
            )
        if data:
            yield data


def _validate_local_uri(uri: str) -> str:
    if not isinstance(uri, str) or not uri:
        raise EvidenceStoreError("证据 URI 必须为非空字符串")
    if "\x00" in uri or "\\" in uri:
        raise EvidenceStoreError("证据 URI 含非法字符")
    if uri.startswith("/") or PurePosixPath(uri).is_absolute():
        raise EvidenceStoreError("证据 URI 不允许绝对路径")
    parts = uri.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise EvidenceStoreError("证据 URI 存在路径逃逸风险")
    if not _LOCAL_URI_RE.fullmatch(uri):
        raise EvidenceStoreError(f"证据 URI 非内容寻址格式: {uri!r}")
    if parts[0] != parts[1][:2]:
        raise EvidenceStoreError(f"证据 URI 分片与摘要不一致: {uri!r}")
    return uri


class EvidenceStore(ABC):
    """证据对象存储抽象。"""

    storage_name = "unknown"

    @abstractmethod
    def put(self, key: str, data: bytes, *, mime_type: str = DEFAULT_MIME_TYPE) -> StoredEvidence:
        raise NotImplementedError

    @abstractmethod
    def put_stream(
        self,
        key: str,
        chunks: Any,
        *,
        mime_type: str = DEFAULT_MIME_TYPE,
        max_bytes: int | None = None,
    ) -> StoredEvidence:
        raise NotImplementedError

    @abstractmethod
    def get(self, uri: str) -> bytes:
        raise NotImplementedError

    def iter_get(
        self,
        uri: str,
        chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE,
        *,
        verify: bool = True,
    ) -> Iterator[bytes]:
        """流式读取对象分块；默认实现回退到已校验的 get()。"""
        size = _validate_chunk_size(chunk_size)
        data = self.get(uri)
        for offset in range(0, len(data), size):
            yield data[offset:offset + size]

    def get_stream(
        self, uri: str, chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE
    ) -> Iterator[bytes]:
        """流式读取并校验摘要（兼容入口，等价于 iter_get(verify=True)）。"""
        yield from self.iter_get(uri, chunk_size=chunk_size, verify=True)

    @abstractmethod
    def exists(self, uri: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def delete(self, uri: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def verify(self, uri: str, sha256: str) -> bool:
        raise NotImplementedError

    def list_objects(self, prefix: str = "") -> list[StoredObjectInfo]:
        """列举存储中的对象（GC/审计用）；不支持的后端抛 EvidenceStoreError。"""
        raise EvidenceStoreError(f"{type(self).__name__} 不支持列举对象")

    def presigned_get_url(self, uri: str, expires: int | None = None) -> str | None:
        """返回预签名 GET URL；本地/内存等后端不支持预签名时返回 None。"""
        return None


class LocalEvidenceStore(EvidenceStore):
    """本地内容寻址证据存储：``<base_dir>/<sha[:2]>/<sha256>``。"""

    storage_name = "local"

    def __init__(self, base_dir: str | Path | None = None):
        self.base_dir = Path(base_dir).expanduser() if base_dir is not None else default_evidence_dir()
        self._root = self.base_dir.resolve()

    def _path_for(self, uri: str) -> Path:
        safe_uri = _validate_local_uri(uri)
        candidate = (self._root / safe_uri).resolve()
        if not candidate.is_relative_to(self._root):
            raise EvidenceStoreError(f"证据路径越界: {uri!r}")
        return candidate

    def put(self, key: str, data: bytes, *, mime_type: str = DEFAULT_MIME_TYPE) -> StoredEvidence:
        _validate_key(key)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise EvidenceStoreError("证据内容必须为 bytes")
        payload = bytes(data)
        digest = sha256_hex(payload)
        uri = f"{digest[:2]}/{digest}"
        target = self._path_for(uri)
        tmp_name: str | None = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target.parent,
                prefix=f".{digest}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_name = tmp.name
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_name, target)
            tmp_name = None
        except OSError as exc:
            raise EvidenceStoreError(f"写入本地证据失败: {exc}") from exc
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        return StoredEvidence(uri=uri, sha256=digest, size_bytes=len(payload))

    def put_stream(
        self,
        key: str,
        chunks: Any,
        *,
        mime_type: str = DEFAULT_MIME_TYPE,
        max_bytes: int | None = None,
    ) -> StoredEvidence:
        _validate_key(key)
        limit = _validate_max_bytes(max_bytes)
        digest = hashlib.sha256()
        total = 0
        tmp_name: str | None = None
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self._root,
                prefix=".upload-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_name = tmp.name
                for part in _iter_checked_chunks(chunks, limit):
                    tmp.write(part)
                    digest.update(part)
                    total += len(part)
                tmp.flush()
                os.fsync(tmp.fileno())
            sha = digest.hexdigest()
            uri = f"{sha[:2]}/{sha}"
            target = self._path_for(uri)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp_name, target)
            tmp_name = None
        except EvidenceStoreError:
            raise
        except OSError as exc:
            raise EvidenceStoreError(f"流式写入本地证据失败: {exc}") from exc
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        return StoredEvidence(uri=uri, sha256=sha, size_bytes=total)

    def get(self, uri: str) -> bytes:
        path = self._path_for(uri)
        if not path.is_file():
            raise EvidenceNotFoundError(f"证据不存在: {uri}")
        try:
            data = path.read_bytes()
        except FileNotFoundError as exc:
            raise EvidenceNotFoundError(f"证据不存在: {uri}") from exc
        except OSError as exc:
            raise EvidenceStoreError(f"读取本地证据失败: {exc}") from exc
        actual = sha256_hex(data)
        expected = uri.split("/", 1)[1]
        if actual != expected:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")
        return data

    def iter_get(
        self,
        uri: str,
        chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE,
        *,
        verify: bool = True,
    ) -> Iterator[bytes]:
        size = _validate_chunk_size(chunk_size)
        path = self._path_for(uri)
        expected = uri.split("/", 1)[1]
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                while True:
                    chunk = handle.read(size)
                    if not chunk:
                        break
                    digest.update(chunk)
                    yield chunk
        except FileNotFoundError as exc:
            raise EvidenceNotFoundError(f"证据不存在: {uri}") from exc
        except OSError as exc:
            raise EvidenceStoreError(f"读取本地证据失败: {exc}") from exc
        if verify and digest.hexdigest() != expected:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")

    def exists(self, uri: str) -> bool:
        try:
            return self._path_for(uri).is_file()
        except EvidenceStoreError:
            raise

    def delete(self, uri: str) -> None:
        path = self._path_for(uri)
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise EvidenceStoreError(f"删除本地证据失败: {exc}") from exc

    def verify(self, uri: str, sha256: str) -> bool:
        _validate_local_uri(uri)
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256.lower()):
            return False
        if not self.exists(uri):
            return False
        try:
            data = self.get(uri)
        except (EvidenceNotFoundError, EvidenceCorruptError):
            return False
        return sha256_hex(data) == sha256.lower()

    def list_objects(self, prefix: str = "") -> list[StoredObjectInfo]:
        if not isinstance(prefix, str):
            raise EvidenceStoreError("prefix 必须为字符串")
        rel = prefix.strip("/")
        if rel:
            _validate_key(rel)
        root = self._root
        if not root.is_dir():
            return []
        objects: list[StoredObjectInfo] = []
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                relpath = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if not _LOCAL_URI_RE.fullmatch(relpath):
                continue
            parts = relpath.split("/")
            if parts[0] != parts[1][:2]:
                continue
            if rel and not relpath.startswith(rel):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            objects.append(
                StoredObjectInfo(
                    uri=relpath,
                    key=relpath,
                    size_bytes=stat.st_size,
                    last_modified=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                )
            )
        objects.sort(key=lambda item: item.uri)
        return objects


class InMemoryEvidenceStore(EvidenceStore):
    """内存实现（仅测试/临时场景），语义与本地存储一致（内容寻址+校验）。"""

    storage_name = "memory"

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self._mtimes: dict[str, float] = {}

    def put(self, key: str, data: bytes, *, mime_type: str = DEFAULT_MIME_TYPE) -> StoredEvidence:
        _validate_key(key)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise EvidenceStoreError("证据内容必须为 bytes")
        payload = bytes(data)
        digest = sha256_hex(payload)
        uri = f"{digest[:2]}/{digest}"
        self._objects[uri] = payload
        self._mtimes[uri] = time.time()
        return StoredEvidence(uri=uri, sha256=digest, size_bytes=len(payload))

    def put_stream(
        self,
        key: str,
        chunks: Any,
        *,
        mime_type: str = DEFAULT_MIME_TYPE,
        max_bytes: int | None = None,
    ) -> StoredEvidence:
        _validate_key(key)
        limit = _validate_max_bytes(max_bytes)
        digest = hashlib.sha256()
        buffer = bytearray()
        total = 0
        for part in _iter_checked_chunks(chunks, limit):
            digest.update(part)
            buffer.extend(part)
            total += len(part)
        sha = digest.hexdigest()
        uri = f"{sha[:2]}/{sha}"
        self._objects[uri] = bytes(buffer)
        self._mtimes[uri] = time.time()
        return StoredEvidence(uri=uri, sha256=sha, size_bytes=total)

    def get(self, uri: str) -> bytes:
        _validate_local_uri(uri)
        if uri not in self._objects:
            raise EvidenceNotFoundError(f"证据不存在: {uri}")
        data = self._objects[uri]
        if sha256_hex(data) != uri.split("/", 1)[1]:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")
        return data

    def iter_get(
        self,
        uri: str,
        chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE,
        *,
        verify: bool = True,
    ) -> Iterator[bytes]:
        size = _validate_chunk_size(chunk_size)
        _validate_local_uri(uri)
        if uri not in self._objects:
            raise EvidenceNotFoundError(f"证据不存在: {uri}")
        data = self._objects[uri]
        expected = uri.split("/", 1)[1]
        digest = hashlib.sha256()
        for offset in range(0, len(data), size):
            chunk = data[offset:offset + size]
            digest.update(chunk)
            yield chunk
        if verify and digest.hexdigest() != expected:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")

    def exists(self, uri: str) -> bool:
        _validate_local_uri(uri)
        return uri in self._objects

    def delete(self, uri: str) -> None:
        _validate_local_uri(uri)
        self._objects.pop(uri, None)
        self._mtimes.pop(uri, None)

    def verify(self, uri: str, sha256: str) -> bool:
        _validate_local_uri(uri)
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256.lower()):
            return False
        if uri not in self._objects:
            return False
        try:
            data = self.get(uri)
        except (EvidenceNotFoundError, EvidenceCorruptError):
            return False
        return sha256_hex(data) == sha256.lower()

    def list_objects(self, prefix: str = "") -> list[StoredObjectInfo]:
        if not isinstance(prefix, str):
            raise EvidenceStoreError("prefix 必须为字符串")
        rel = prefix.strip("/")
        if rel:
            _validate_key(rel)
        objects: list[StoredObjectInfo] = []
        for uri in sorted(self._objects):
            if rel and not uri.startswith(rel):
                continue
            ts = self._mtimes.get(uri)
            objects.append(
                StoredObjectInfo(
                    uri=uri,
                    key=uri,
                    size_bytes=len(self._objects[uri]),
                    last_modified=(
                        datetime.fromtimestamp(ts, tz=timezone.utc) if ts is not None else None
                    ),
                )
            )
        return objects


# ---------------------------------------------------------------------------
# AWS SigV4 纯函数（stdlib hmac/hashlib，可独立单测）
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _uri_encode(value: str, *, encode_slash: bool = True) -> str:
    safe = "-_.~" if encode_slash else "-_.~/"
    return quote(str(value), safe=safe)


def _canonical_uri(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return "/".join(_uri_encode(segment) for segment in path.split("/"))


def _canonical_query_string(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    items = sorted((str(k), "" if v is None else str(v)) for k, v in params.items())
    return "&".join(f"{_uri_encode(k)}={_uri_encode(v)}" for k, v in items)


def _build_authorization(
    *,
    method: str,
    canonical_uri: str,
    canonical_query: str,
    headers: Mapping[str, str],
    payload_hash: str,
    access_key: str,
    secret_key: str,
    region: str,
    amz_date: str,
) -> str:
    lower_headers = {
        name.lower(): " ".join(str(value).strip().split()) for name, value in headers.items()
    }
    sorted_names = sorted(lower_headers)
    canonical_headers = "".join(f"{name}:{lower_headers[name]}\n" for name in sorted_names)
    signed_headers = ";".join(sorted_names)
    canonical_request = "\n".join(
        [method.upper(), canonical_uri, canonical_query, canonical_headers, signed_headers, payload_hash]
    )
    date_stamp = amz_date[:8]
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            sha256_hex(canonical_request.encode("utf-8")),
        ]
    )
    signing_key = _signing_key(secret_key, date_stamp, region)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


def _parse_s3_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _xml_child_text(node: ET.Element, name: str) -> str | None:
    for child in node:
        if child.tag.rsplit("}", 1)[-1] == name:
            return child.text
    return None


def _xml_child_element(node: ET.Element, name: str) -> ET.Element | None:
    for child in node:
        if child.tag.rsplit("}", 1)[-1] == name:
            return child
    return None


def _lifecycle_int(value: Any, name: str, *, allow_negative: bool = False) -> int:
    if isinstance(value, bool):
        raise EvidenceStoreError(f"{name} 必须为整数")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise EvidenceStoreError(f"{name} 必须为整数")
        try:
            result = int(text)
        except ValueError as exc:
            raise EvidenceStoreError(f"{name} 必须为整数") from exc
    else:
        raise EvidenceStoreError(f"{name} 必须为整数")
    if not allow_negative and result < 0:
        raise EvidenceStoreError(f"{name} 不能为负数")
    return result


def _lifecycle_env_int(env_name: str, default: int) -> int:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{env_name} 必须为整数") from exc
    if value < 0:
        raise ConfigurationError(f"{env_name} 不能为负数")
    return value


def get_bucket_lifecycle_days(explicit: int | None = None) -> int:
    """解析生命周期过期天数：显式参数 > IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS > 90。"""
    if explicit is None:
        return _lifecycle_env_int(
            "IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS", DEFAULT_S3_LIFECYCLE_DAYS
        )
    return _lifecycle_int(explicit, "days", allow_negative=True)


def get_bucket_lifecycle_noncurrent_days(explicit: int | None = None) -> int:
    """解析非当前版本过期天数（0 表示不配置该规则项）。"""
    if explicit is None:
        return _lifecycle_env_int(
            "IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS",
            DEFAULT_S3_LIFECYCLE_NONCURRENT_DAYS,
        )
    return _lifecycle_int(explicit, "noncurrent_days")


def get_bucket_lifecycle_abort_days(explicit: int | None = None) -> int:
    """解析未完成分片上传清理天数（0 表示不配置该规则项）。"""
    if explicit is None:
        return _lifecycle_env_int(
            "IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS",
            DEFAULT_S3_LIFECYCLE_ABORT_DAYS,
        )
    return _lifecycle_int(explicit, "abort_incomplete_days")


def normalize_lifecycle_prefix(prefix: str) -> str:
    """规范化生命周期前缀：去首尾斜杠并补尾斜杠（空前缀表示整个 bucket）。"""
    if not isinstance(prefix, str):
        raise EvidenceStoreError("lifecycle prefix 必须为字符串")
    raw = prefix.strip().strip("/")
    if raw:
        _validate_key(raw)
    return f"{raw}/" if raw else ""


def build_bucket_lifecycle_xml(
    *,
    rule_id: str = DEFAULT_S3_LIFECYCLE_RULE_ID,
    prefix: str = "",
    days: int = DEFAULT_S3_LIFECYCLE_DAYS,
    noncurrent_days: int = 0,
    abort_incomplete_days: int = DEFAULT_S3_LIFECYCLE_ABORT_DAYS,
) -> bytes:
    """构造 S3 PutBucketLifecycleConfiguration 的 XML（ElementTree）。"""
    if not isinstance(rule_id, str) or not _LIFECYCLE_RULE_ID_RE.fullmatch(rule_id):
        raise EvidenceStoreError("生命周期 rule_id 只能包含字母/数字/._- 且长度 1..255")
    expiration_days = _lifecycle_int(days, "days")
    if expiration_days <= 0:
        raise EvidenceStoreError("生命周期 days 必须为正整数")
    noncurrent_value = _lifecycle_int(noncurrent_days, "noncurrent_days")
    abort_value = _lifecycle_int(abort_incomplete_days, "abort_incomplete_days")
    lifecycle_prefix = normalize_lifecycle_prefix(prefix)

    root = ET.Element("LifecycleConfiguration", {"xmlns": _S3_XML_NS})
    rule = ET.SubElement(root, "Rule")
    ET.SubElement(rule, "ID").text = rule_id
    filter_el = ET.SubElement(rule, "Filter")
    ET.SubElement(filter_el, "Prefix").text = lifecycle_prefix
    ET.SubElement(rule, "Status").text = "Enabled"
    expiration_el = ET.SubElement(rule, "Expiration")
    ET.SubElement(expiration_el, "Days").text = str(expiration_days)
    if noncurrent_value > 0:
        noncurrent_el = ET.SubElement(rule, "NoncurrentVersionExpiration")
        ET.SubElement(noncurrent_el, "NoncurrentDays").text = str(noncurrent_value)
    if abort_value > 0:
        abort_el = ET.SubElement(rule, "AbortIncompleteMultipartUpload")
        ET.SubElement(abort_el, "DaysAfterInitiation").text = str(abort_value)
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _lifecycle_child_int(
    parent: ET.Element | None, child_name: str, field_name: str
) -> int | None:
    if parent is None:
        return None
    raw = (_xml_child_text(parent, child_name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise EvidenceStoreError(f"S3 生命周期配置 {field_name} 非法: {raw!r}") from exc
    if value < 0:
        raise EvidenceStoreError(f"S3 生命周期配置 {field_name} 不能为负数")
    return value


def parse_bucket_lifecycle_xml(body: bytes) -> list[dict[str, Any]]:
    """解析 GetBucketLifecycleConfiguration 响应 XML 为规则摘要列表。"""
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, TypeError) as exc:
        raise EvidenceStoreError("S3 生命周期配置 XML 无法解析") from exc
    if root.tag.rsplit("}", 1)[-1] != "LifecycleConfiguration":
        raise EvidenceStoreError("S3 生命周期配置根节点非 LifecycleConfiguration")
    rules: list[dict[str, Any]] = []
    for rule_el in root:
        if rule_el.tag.rsplit("}", 1)[-1] != "Rule":
            continue
        rule_id = (_xml_child_text(rule_el, "ID") or "").strip()
        status = (_xml_child_text(rule_el, "Status") or "Enabled").strip() or "Enabled"
        filter_el = _xml_child_element(rule_el, "Filter")
        prefix_text = _xml_child_text(filter_el, "Prefix") if filter_el is not None else None
        if prefix_text is None and filter_el is not None:
            and_el = _xml_child_element(filter_el, "And")
            if and_el is not None:
                prefix_text = _xml_child_text(and_el, "Prefix")
        if prefix_text is None:
            prefix_text = _xml_child_text(rule_el, "Prefix")
        expiration_el = _xml_child_element(rule_el, "Expiration")
        noncurrent_el = _xml_child_element(rule_el, "NoncurrentVersionExpiration")
        abort_el = _xml_child_element(rule_el, "AbortIncompleteMultipartUpload")
        rules.append(
            {
                "id": rule_id,
                "prefix": (prefix_text or "").strip(),
                "status": status,
                "expiration_days": _lifecycle_child_int(
                    expiration_el, "Days", "Expiration.Days"
                ),
                "noncurrent_version_expiration_days": _lifecycle_child_int(
                    noncurrent_el, "NoncurrentDays", "NoncurrentDays"
                ),
                "abort_incomplete_multipart_upload_days": _lifecycle_child_int(
                    abort_el, "DaysAfterInitiation", "DaysAfterInitiation"
                ),
            }
        )
    return rules


class S3EvidenceStore(EvidenceStore):
    """S3/MinIO 兼容实现：stdlib-only AWS SigV4 + path-style 请求。

    URI 格式：``s3://<bucket>/<prefix>/<sha[:2]>/<sha256>``（prefix 为空时为
    ``s3://<bucket>/<sha[:2]>/<sha256>``）。密钥仅从环境变量或显式参数读取，
    不写入异常消息/日志/repr。
    """

    storage_name = "s3"

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        bucket: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        region: str | None = None,
        prefix: str | None = None,
        timeout: float | None = None,
        presign_ttl: int | None = None,
        part_size: int | None = None,
        transport: S3Transport | None = None,
    ):
        raw_endpoint = endpoint if endpoint is not None else os.environ.get("IPPBX_EVIDENCE_S3_ENDPOINT", "")
        raw_bucket = bucket if bucket is not None else os.environ.get("IPPBX_EVIDENCE_S3_BUCKET", "")
        raw_access = (
            access_key if access_key is not None else os.environ.get("IPPBX_EVIDENCE_S3_ACCESS_KEY", "")
        )
        raw_secret = (
            secret_key if secret_key is not None else os.environ.get("IPPBX_EVIDENCE_S3_SECRET_KEY", "")
        )
        missing = [
            name
            for name, value in (
                ("IPPBX_EVIDENCE_S3_ENDPOINT", raw_endpoint),
                ("IPPBX_EVIDENCE_S3_BUCKET", raw_bucket),
                ("IPPBX_EVIDENCE_S3_ACCESS_KEY", raw_access),
                ("IPPBX_EVIDENCE_S3_SECRET_KEY", raw_secret),
            )
            if not str(value or "").strip()
        ]
        if missing:
            raise ConfigurationError(
                "S3EvidenceStore 未配置，缺少环境变量: " + ", ".join(missing)
            )

        endpoint_text = str(raw_endpoint).strip().rstrip("/")
        parsed = urlparse(endpoint_text)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ConfigurationError(
                "IPPBX_EVIDENCE_S3_ENDPOINT 必须为 http(s)://host:port 形式"
            )
        if parsed.username is not None or parsed.password is not None:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_ENDPOINT 不允许包含凭据")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_ENDPOINT 不允许包含路径/查询参数")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_ENDPOINT 端口无效") from exc
        if port is not None and not (1 <= port <= 65535):
            raise ConfigurationError("IPPBX_EVIDENCE_S3_ENDPOINT 端口无效")

        bucket_text = str(raw_bucket).strip()
        if not _BUCKET_RE.fullmatch(bucket_text):
            raise ConfigurationError("IPPBX_EVIDENCE_S3_BUCKET 格式无效")

        if prefix is None:
            raw_prefix = os.environ.get("IPPBX_EVIDENCE_S3_PREFIX", _S3_DEFAULT_PREFIX)
            if not raw_prefix.strip():
                raw_prefix = _S3_DEFAULT_PREFIX
        else:
            raw_prefix = prefix
        prefix_text = str(raw_prefix).strip().strip("/")
        if prefix_text:
            try:
                _validate_key(prefix_text)
            except EvidenceStoreError as exc:
                raise ConfigurationError(f"IPPBX_EVIDENCE_S3_PREFIX 非法: {exc}") from exc

        region_raw = region if region is not None else os.environ.get(
            "IPPBX_EVIDENCE_S3_REGION", _S3_DEFAULT_REGION
        )
        region_text = str(region_raw or "").strip()
        if not region_text:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_REGION 不能为空")

        timeout_raw = timeout if timeout is not None else os.environ.get(
            "IPPBX_EVIDENCE_S3_TIMEOUT", str(_S3_DEFAULT_TIMEOUT)
        )
        try:
            timeout_value = float(timeout_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_TIMEOUT 必须为正数（秒）") from exc
        if not (timeout_value > 0):
            raise ConfigurationError("IPPBX_EVIDENCE_S3_TIMEOUT 必须为正数（秒）")

        ttl_raw = presign_ttl if presign_ttl is not None else os.environ.get(
            "IPPBX_EVIDENCE_S3_PRESIGN_TTL", str(_S3_DEFAULT_PRESIGN_TTL)
        )
        try:
            if isinstance(ttl_raw, bool):
                raise ValueError("bool")
            ttl_value = int(str(ttl_raw).strip())
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_PRESIGN_TTL 必须为整数（秒）") from exc
        if not (1 <= ttl_value <= _S3_MAX_PRESIGN_TTL):
            raise ConfigurationError(
                f"IPPBX_EVIDENCE_S3_PRESIGN_TTL 必须在 1..{_S3_MAX_PRESIGN_TTL} 秒之间"
            )

        part_raw = part_size if part_size is not None else os.environ.get(
            "IPPBX_EVIDENCE_S3_PART_SIZE", str(DEFAULT_S3_PART_SIZE)
        )
        try:
            if isinstance(part_raw, bool):
                raise ValueError("bool")
            part_value = int(str(part_raw).strip())
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_PART_SIZE 必须为正整数（字节）") from exc
        if part_value < 1:
            raise ConfigurationError("IPPBX_EVIDENCE_S3_PART_SIZE 必须为正整数（字节）")

        self.endpoint = endpoint_text
        self.scheme = parsed.scheme
        self.host = parsed.hostname or ""
        self.port = port
        self.netloc = parsed.netloc
        self.bucket = bucket_text
        self.prefix = prefix_text
        self.region = region_text
        self.access_key = str(raw_access).strip()
        self._secret_key = str(raw_secret).strip()
        self.timeout = timeout_value
        self.presign_ttl = ttl_value
        self.part_size = part_value
        self._transport = transport

    def __repr__(self) -> str:
        return (
            f"S3EvidenceStore(endpoint={self.endpoint!r}, bucket={self.bucket!r}, "
            f"prefix={self.prefix!r}, region={self.region!r})"
        )

    # -- URI/key ---------------------------------------------------------

    def _object_key(self, digest: str) -> str:
        base = f"{self.prefix}/" if self.prefix else ""
        return f"{base}{digest[:2]}/{digest}"

    def _uri_for_key(self, key: str) -> str:
        return f"s3://{self.bucket}/{key}"

    def _key_for_uri(self, uri: str) -> str:
        if not isinstance(uri, str) or not uri:
            raise EvidenceStoreError("证据 URI 必须为非空字符串")
        if "\x00" in uri or "\\" in uri:
            raise EvidenceStoreError("证据 URI 含非法字符")
        if not uri.startswith("s3://"):
            raise EvidenceStoreError(f"非 S3 证据 URI: {uri!r}")
        rest = uri[len("s3://"):]
        if "?" in rest or "#" in rest:
            raise EvidenceStoreError("证据 URI 不允许包含查询/片段")
        if "/" not in rest:
            raise EvidenceStoreError(f"证据 URI 格式无效: {uri!r}")
        bucket, key = rest.split("/", 1)
        if bucket != self.bucket:
            raise EvidenceStoreError(f"证据 URI bucket 不匹配: {uri!r}")
        try:
            _validate_key(key)
        except EvidenceStoreError as exc:
            raise EvidenceStoreError(f"证据 URI 非法: {uri!r}") from exc
        local_part = key
        if self.prefix:
            prefix_slash = f"{self.prefix}/"
            if not key.startswith(prefix_slash):
                raise EvidenceStoreError(f"证据 URI 前缀不匹配: {uri!r}")
            local_part = key[len(prefix_slash):]
        _validate_local_uri(local_part)
        return key

    # -- HTTP / SigV4 ----------------------------------------------------

    def _build_signed_request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
        content_md5: bool = False,
    ) -> tuple[str, str, dict[str, str]]:
        canonical_uri = _canonical_uri(path)
        canonical_query = _canonical_query_string(query)
        payload_hash = sha256_hex(body or b"")
        amz_date = _utcnow().strftime("%Y%m%dT%H%M%SZ")
        headers_to_sign: dict[str, str] = {
            "host": self.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        content_md5_value: str | None = None
        if content_md5:
            digest = hashlib.md5(body or b"").digest()
            content_md5_value = base64.b64encode(digest).decode("ascii")
            headers_to_sign["content-md5"] = content_md5_value
        if content_type:
            headers_to_sign["content-type"] = content_type
        authorization = _build_authorization(
            method=method,
            canonical_uri=canonical_uri,
            canonical_query=canonical_query,
            headers=headers_to_sign,
            payload_hash=payload_hash,
            access_key=self.access_key,
            secret_key=self._secret_key,
            region=self.region,
            amz_date=amz_date,
        )
        headers = {
            "Host": self.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": authorization,
        }
        if content_md5_value is not None:
            headers["Content-MD5"] = content_md5_value
        if content_type:
            headers["Content-Type"] = content_type
        if body is not None:
            headers["Content-Length"] = str(len(body))
        target = canonical_uri + (f"?{canonical_query}" if canonical_query else "")
        url = f"{self.scheme}://{self.netloc}{target}"
        return target, url, headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
        content_md5: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        target, url, headers = self._build_signed_request(
            method,
            path,
            query=query,
            body=body,
            content_type=content_type,
            content_md5=content_md5,
        )

        if self._transport is not None:
            try:
                status, resp_headers, resp_body = self._transport(
                    method, url, headers, body, self.timeout
                )
            except EvidenceStoreError:
                raise
            except Exception as exc:
                raise EvidenceStoreError(
                    f"S3 请求失败（{method}）: {type(exc).__name__}: {exc}"
                ) from exc
            return int(status), dict(resp_headers or {}), bytes(resp_body or b"")

        conn_cls = (
            http.client.HTTPSConnection
            if self.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, target, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read()
            resp_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, resp_headers, data
        except (OSError, http.client.HTTPException) as exc:
            raise EvidenceStoreError(
                f"S3 请求失败（{method}）: {type(exc).__name__}"
            ) from exc
        finally:
            conn.close()

    # -- EvidenceStore 接口 ---------------------------------------------

    def put(self, key: str, data: bytes, *, mime_type: str = DEFAULT_MIME_TYPE) -> StoredEvidence:
        _validate_key(key)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise EvidenceStoreError("证据内容必须为 bytes")
        payload = bytes(data)
        digest = sha256_hex(payload)
        object_key = self._object_key(digest)
        uri = self._uri_for_key(object_key)
        status, _headers, _body = self._request(
            "PUT",
            f"/{self.bucket}/{object_key}",
            body=payload,
            content_type=mime_type or DEFAULT_MIME_TYPE,
        )
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 PUT 失败（HTTP {status}）")
        return StoredEvidence(uri=uri, sha256=digest, size_bytes=len(payload))

    @staticmethod
    def _header_value(headers: Mapping[str, Any], name: str) -> str:
        target = name.lower()
        for key, value in headers.items():
            if str(key).lower() == target:
                return str(value)
        return ""

    def _initiate_multipart_upload(self, object_key: str, mime_type: str) -> str:
        status, _headers, body = self._request(
            "POST",
            f"/{self.bucket}/{object_key}",
            query={"uploads": ""},
            content_type=mime_type or DEFAULT_MIME_TYPE,
        )
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 CreateMultipartUpload 失败（HTTP {status}）")
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise EvidenceStoreError("S3 CreateMultipartUpload 响应 XML 无法解析") from exc
        upload_id = (_xml_child_text(root, "UploadId") or "").strip()
        if not upload_id:
            raise EvidenceStoreError("S3 CreateMultipartUpload 响应缺少 UploadId")
        return upload_id

    def _upload_part(
        self, object_key: str, upload_id: str, part_number: int, data: bytes
    ) -> str:
        status, headers, _body = self._request(
            "PUT",
            f"/{self.bucket}/{object_key}",
            query={"partNumber": str(part_number), "uploadId": upload_id},
            body=data,
        )
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 UploadPart 失败（HTTP {status}）")
        etag = self._header_value(headers, "etag").strip()
        if not etag:
            raise EvidenceStoreError("S3 UploadPart 响应缺少 ETag")
        return etag

    def _complete_multipart_upload(
        self, object_key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        root = ET.Element("CompleteMultipartUpload")
        for number, etag in parts:
            part_el = ET.SubElement(root, "Part")
            ET.SubElement(part_el, "PartNumber").text = str(number)
            ET.SubElement(part_el, "ETag").text = etag
        body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        status, _headers, _body = self._request(
            "POST",
            f"/{self.bucket}/{object_key}",
            query={"uploadId": upload_id},
            body=body,
            content_type="application/xml",
        )
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 CompleteMultipartUpload 失败（HTTP {status}）")

    def _abort_multipart_upload(self, object_key: str, upload_id: str) -> None:
        try:
            self._request(
                "DELETE",
                f"/{self.bucket}/{object_key}",
                query={"uploadId": upload_id},
            )
        except Exception:
            # abort 是 best-effort 清理；不得掩盖原始失败原因
            return

    def put_stream(
        self,
        key: str,
        chunks: Any,
        *,
        mime_type: str = DEFAULT_MIME_TYPE,
        max_bytes: int | None = None,
    ) -> StoredEvidence:
        _validate_key(key)
        limit = _validate_max_bytes(max_bytes)
        digest = hashlib.sha256()
        total = 0
        with tempfile.TemporaryFile(mode="w+b") as spool:
            for part in _iter_checked_chunks(chunks, limit):
                spool.write(part)
                digest.update(part)
                total += len(part)
            spool.flush()
            spool.seek(0)
            sha = digest.hexdigest()
            object_key = self._object_key(sha)
            uri = self._uri_for_key(object_key)
            if total == 0:
                return self.put(key, b"", mime_type=mime_type)
            upload_id: str | None = None
            parts: list[tuple[int, str]] = []
            try:
                upload_id = self._initiate_multipart_upload(object_key, mime_type)
                part_number = 1
                while True:
                    data = spool.read(self.part_size)
                    if not data:
                        break
                    etag = self._upload_part(object_key, upload_id, part_number, data)
                    parts.append((part_number, etag))
                    part_number += 1
                self._complete_multipart_upload(object_key, upload_id, parts)
            except Exception:
                if upload_id:
                    self._abort_multipart_upload(object_key, upload_id)
                raise
        return StoredEvidence(uri=uri, sha256=sha, size_bytes=total)

    def get(self, uri: str) -> bytes:
        key = self._key_for_uri(uri)
        status, _headers, body = self._request("GET", f"/{self.bucket}/{key}")
        if status == 404:
            raise EvidenceNotFoundError(f"证据不存在: {uri}")
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 GET 失败（HTTP {status}）")
        expected = key.rsplit("/", 1)[-1]
        actual = sha256_hex(body)
        if actual != expected:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")
        return body

    def iter_get(
        self,
        uri: str,
        chunk_size: int = DEFAULT_STREAM_CHUNK_SIZE,
        *,
        verify: bool = True,
    ) -> Iterator[bytes]:
        size = _validate_chunk_size(chunk_size)
        key = self._key_for_uri(uri)
        expected = key.rsplit("/", 1)[-1]
        digest = hashlib.sha256()
        target, url, headers = self._build_signed_request(
            "GET", f"/{self.bucket}/{key}"
        )

        if self._transport is not None:
            try:
                status, _resp_headers, body = self._transport(
                    "GET", url, headers, None, self.timeout
                )
            except EvidenceStoreError:
                raise
            except Exception as exc:
                raise EvidenceStoreError(
                    f"S3 请求失败（GET）: {type(exc).__name__}: {exc}"
                ) from exc
            status = int(status)
            if status == 404:
                raise EvidenceNotFoundError(f"证据不存在: {uri}")
            if not (200 <= status < 300):
                raise EvidenceStoreError(f"S3 GET 失败（HTTP {status}）")
            data = bytes(body or b"")
            for offset in range(0, len(data), size):
                chunk = data[offset:offset + size]
                digest.update(chunk)
                yield chunk
        else:
            conn_cls = (
                http.client.HTTPSConnection
                if self.scheme == "https"
                else http.client.HTTPConnection
            )
            conn = conn_cls(self.host, self.port, timeout=self.timeout)
            try:
                conn.request("GET", target, headers=headers)
                response = conn.getresponse()
                if response.status == 404:
                    raise EvidenceNotFoundError(f"证据不存在: {uri}")
                if not (200 <= response.status < 300):
                    raise EvidenceStoreError(f"S3 GET 失败（HTTP {response.status}）")
                while True:
                    chunk = response.read(size)
                    if not chunk:
                        break
                    digest.update(chunk)
                    yield chunk
            except EvidenceStoreError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                raise EvidenceStoreError(
                    f"S3 流式读取失败: {type(exc).__name__}"
                ) from exc
            finally:
                conn.close()

        if verify and digest.hexdigest() != expected:
            raise EvidenceCorruptError(f"证据内容 SHA-256 不匹配: {uri}")

    def exists(self, uri: str) -> bool:
        key = self._key_for_uri(uri)
        status, _headers, _body = self._request("HEAD", f"/{self.bucket}/{key}")
        if status == 404:
            return False
        if 200 <= status < 300:
            return True
        raise EvidenceStoreError(f"S3 HEAD 失败（HTTP {status}）")

    def delete(self, uri: str) -> None:
        key = self._key_for_uri(uri)
        status, _headers, _body = self._request("DELETE", f"/{self.bucket}/{key}")
        if status == 404 or 200 <= status < 300:
            return
        raise EvidenceStoreError(f"S3 DELETE 失败（HTTP {status}）")

    def verify(self, uri: str, sha256: str) -> bool:
        self._key_for_uri(uri)
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256.lower()):
            return False
        try:
            data = self.get(uri)
        except (EvidenceNotFoundError, EvidenceCorruptError):
            return False
        return sha256_hex(data) == sha256.lower()

    def list_objects(self, prefix: str = "") -> list[StoredObjectInfo]:
        if not isinstance(prefix, str):
            raise EvidenceStoreError("prefix 必须为字符串")
        rel = prefix.strip("/")
        if rel:
            _validate_key(rel)
        base = f"{self.prefix}/" if self.prefix else ""
        full_prefix = base + rel if rel else base
        objects: list[StoredObjectInfo] = []
        continuation: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(10000):
            params: dict[str, Any] = {"list-type": "2", "max-keys": "1000"}
            if full_prefix:
                params["prefix"] = full_prefix
            if continuation:
                params["continuation-token"] = continuation
            status, _headers, body = self._request("GET", f"/{self.bucket}", query=params)
            if status == 404:
                raise EvidenceStoreError("S3 ListObjectsV2 失败（HTTP 404，bucket 不存在）")
            if not (200 <= status < 300):
                raise EvidenceStoreError(f"S3 ListObjectsV2 失败（HTTP {status}）")
            try:
                root = ET.fromstring(body)
            except ET.ParseError as exc:
                raise EvidenceStoreError("S3 ListObjectsV2 响应 XML 无法解析") from exc
            for node in root:
                if node.tag.rsplit("}", 1)[-1] != "Contents":
                    continue
                key = (_xml_child_text(node, "Key") or "").strip()
                if not key:
                    continue
                size_text = (_xml_child_text(node, "Size") or "0").strip()
                try:
                    size_value = int(size_text or 0)
                except ValueError:
                    size_value = 0
                objects.append(
                    StoredObjectInfo(
                        uri=self._uri_for_key(key),
                        key=key,
                        size_bytes=size_value,
                        last_modified=_parse_s3_timestamp(_xml_child_text(node, "LastModified")),
                    )
                )
            truncated = (_xml_child_text(root, "IsTruncated") or "").strip().lower() == "true"
            next_token = (_xml_child_text(root, "NextContinuationToken") or "").strip()
            if not truncated or not next_token:
                break
            if next_token in seen_tokens:
                raise EvidenceStoreError("S3 ListObjectsV2 分页 token 重复")
            seen_tokens.add(next_token)
            continuation = next_token
        else:
            raise EvidenceStoreError("S3 ListObjectsV2 分页超出上限")
        objects.sort(key=lambda item: item.uri)
        return objects

    def presigned_get_url(self, uri: str, expires: int | None = None) -> str:
        key = self._key_for_uri(uri)
        ttl = self.presign_ttl if expires is None else expires
        if isinstance(ttl, bool) or not isinstance(ttl, int):
            raise EvidenceStoreError("预签名有效期必须为整数秒")
        if not (1 <= ttl <= _S3_MAX_PRESIGN_TTL):
            raise EvidenceStoreError(
                f"预签名有效期必须在 1..{_S3_MAX_PRESIGN_TTL} 秒之间"
            )
        amz_date = _utcnow().strftime("%Y%m%dT%H%M%SZ")
        date_stamp = amz_date[:8]
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        canonical_uri = _canonical_uri(f"/{self.bucket}/{key}")
        params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(ttl),
            "X-Amz-SignedHeaders": "host",
        }
        canonical_query = _canonical_query_string(params)
        canonical_headers = f"host:{self.netloc}\n"
        canonical_request = "\n".join(
            ["GET", canonical_uri, canonical_query, canonical_headers, "host", "UNSIGNED-PAYLOAD"]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                sha256_hex(canonical_request.encode("utf-8")),
            ]
        )
        signing_key = _signing_key(self._secret_key, date_stamp, self.region)
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return (
            f"{self.scheme}://{self.netloc}{canonical_uri}?"
            f"{canonical_query}&X-Amz-Signature={signature}"
        )

    # -- 桶存在性/创建（运维初始化与真实 S3 联调） ---------------------

    def bucket_exists(self) -> bool:
        """HEAD /<bucket> 检查桶是否存在，不泄露凭据。"""
        status, _headers, _body = self._request("HEAD", f"/{self.bucket}")
        if status in (200, 204):
            return True
        if status == 404:
            return False
        raise EvidenceStoreError(f"S3 HEAD bucket 失败（HTTP {status}）")

    def create_bucket(self) -> bool:
        """创建桶；返回 True 表示本次创建成功，已存在返回 False。

        非 us-east-1 区域会附带 CreateBucketConfiguration/LocationConstraint。
        """
        if self.bucket_exists():
            return False
        body: bytes | None = None
        content_type: str | None = None
        if self.region != "us-east-1":
            root = ET.Element("CreateBucketConfiguration", {"xmlns": _S3_XML_NS})
            ET.SubElement(root, "LocationConstraint").text = self.region
            body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            content_type = "application/xml"
        status, _headers, _body = self._request(
            "PUT",
            f"/{self.bucket}",
            body=body,
            content_type=content_type,
        )
        if 200 <= status < 300:
            return True
        # 并发创建竞态：另一个进程先创建了同名桶
        if status == 409 and self.bucket_exists():
            return False
        raise EvidenceStoreError(f"S3 CreateBucket 失败（HTTP {status}）")

    def ensure_bucket(self) -> bool:
        """幂等确保桶存在：返回 True 表示本次创建，False 表示原本已存在。"""
        return self.create_bucket()

    # -- 桶生命周期规则（GC 第二道防线） --------------------------------

    def put_bucket_lifecycle(
        self,
        *,
        days: int | None = None,
        prefix: str | None = None,
        noncurrent_days: int | None = None,
        abort_incomplete_days: int | None = None,
        rule_id: str | None = None,
    ) -> dict[str, Any]:
        """配置桶生命周期规则；``days <= 0`` 时跳过且不发任何请求。"""
        expiration_days = get_bucket_lifecycle_days(days)
        noncurrent_value = get_bucket_lifecycle_noncurrent_days(noncurrent_days)
        abort_value = get_bucket_lifecycle_abort_days(abort_incomplete_days)
        resolved_rule_id = (
            rule_id
            if rule_id is not None
            else os.environ.get("IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID", "").strip()
            or DEFAULT_S3_LIFECYCLE_RULE_ID
        )
        if not isinstance(resolved_rule_id, str) or not _LIFECYCLE_RULE_ID_RE.fullmatch(
            resolved_rule_id
        ):
            raise EvidenceStoreError(
                "IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID 只能包含字母/数字/._- 且长度 1..255"
            )
        source_prefix = self.prefix if prefix is None else prefix
        lifecycle_prefix = normalize_lifecycle_prefix(source_prefix)
        rule: dict[str, Any] = {
            "id": resolved_rule_id,
            "prefix": lifecycle_prefix,
            "status": "Enabled",
            "expiration_days": expiration_days,
            "noncurrent_version_expiration_days": (
                noncurrent_value if noncurrent_value > 0 else None
            ),
            "abort_incomplete_multipart_upload_days": (
                abort_value if abort_value > 0 else None
            ),
        }
        if expiration_days <= 0:
            return {
                "skipped": True,
                "reason": "lifecycle days <= 0",
                "rule": {**rule, "status": "Disabled"},
                "request_sent": False,
            }
        body = build_bucket_lifecycle_xml(
            rule_id=resolved_rule_id,
            prefix=lifecycle_prefix,
            days=expiration_days,
            noncurrent_days=noncurrent_value,
            abort_incomplete_days=abort_value,
        )
        # MinIO/S3 对 PutBucketLifecycleConfiguration 强制要求 Content-MD5 或
        # checksum 头；缺失时 MinIO 返回 400 MissingContentMD5。
        status, _headers, _body = self._request(
            "PUT",
            f"/{self.bucket}",
            query={"lifecycle": ""},
            body=body,
            content_type="application/xml",
            content_md5=True,
        )
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 PutBucketLifecycle 失败（HTTP {status}）")
        return {
            "skipped": False,
            "rule": rule,
            "status_code": status,
            "request_sent": True,
        }

    def get_bucket_lifecycle(self) -> list[dict[str, Any]] | None:
        """读取桶生命周期规则；桶未配置生命周期时返回 None。"""
        status, _headers, body = self._request(
            "GET", f"/{self.bucket}", query={"lifecycle": ""}
        )
        if status == 404:
            return None
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 GetBucketLifecycle 失败（HTTP {status}）")
        return parse_bucket_lifecycle_xml(body)

    def delete_bucket_lifecycle(self) -> bool:
        """删除桶生命周期规则；返回远端规则是否存在（404 视为幂等成功）。

        先 GET 判断规则是否实际存在：MinIO 对无规则的 DELETE 也返回 204，
        仅靠 DELETE 状态码会把幂等删除误报为 deleted=true。
        """
        existed = self.get_bucket_lifecycle() is not None
        status, _headers, _body = self._request(
            "DELETE", f"/{self.bucket}", query={"lifecycle": ""}
        )
        if status == 404:
            return False
        if not (200 <= status < 300):
            raise EvidenceStoreError(f"S3 DeleteBucketLifecycle 失败（HTTP {status}）")
        return existed


def default_store(backend: str | None = None) -> EvidenceStore:
    """按配置构造默认后端：IPPBX_EVIDENCE_BACKEND=local|s3（默认 local）。"""
    selected = (backend or os.environ.get("IPPBX_EVIDENCE_BACKEND") or "local").strip().lower()
    if selected in ("", "local"):
        return LocalEvidenceStore()
    if selected == "s3":
        return S3EvidenceStore()
    raise ConfigurationError(f"未知证据存储后端: {selected!r}（支持 local/s3）")


def prepare_payload(
    payload: Any,
    *,
    store: EvidenceStore | None = None,
    storage: str | None = None,
    mime_type: str = DEFAULT_MIME_TYPE,
    key: str | None = None,
    inline_max_bytes: int | None = None,
) -> PreparedEvidence:
    """序列化并决定内联/出库，必要时写入 EvidenceStore。"""
    data = serialize_payload(payload)
    digest = payload_digest(data)
    size = len(data)
    target = (storage or "").strip().lower() or None
    if target is None:
        target = "inline" if size <= get_inline_max_bytes(inline_max_bytes) else "local"
    if target not in ("inline", "local", "s3"):
        raise EvidenceStoreError(f"不支持的证据存储方式: {target!r}")
    if target == "inline":
        return PreparedEvidence(
            payload=payload,
            storage="inline",
            uri=None,
            sha256=digest,
            size_bytes=size,
            mime_type=mime_type,
            digest=digest,
        )
    active_store = store if store is not None else default_store(target)
    stored = active_store.put(key or digest, data, mime_type=mime_type)
    if stored.sha256 != digest:
        raise EvidenceCorruptError("证据存储返回的 sha256 与内容不一致")
    return PreparedEvidence(
        payload=None,
        storage=target,
        uri=stored.uri,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        mime_type=mime_type,
        digest=stored.sha256,
    )


# 别名：与设计文档命名保持一致，便于调用方按场景选用。
prepare_evidence = prepare_payload
stored_from_payload = prepare_payload


def _field(evidence: Any, name: str, default: Any = None) -> Any:
    if isinstance(evidence, Mapping):
        return evidence.get(name, default)
    return getattr(evidence, name, default)


def _normalize_storage(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("db_inline", "inline"):
        return "inline"
    return raw


def read_content(
    evidence: Any,
    *,
    store: EvidenceStore | None = None,
    mime_type: str | None = None,
) -> EvidenceRead:
    """读取证据原始字节并强制校验摘要；缺失/损坏/sha 不匹配抛类型化异常。"""
    storage = _normalize_storage(_field(evidence, "storage"))
    stored_payload = _field(evidence, "payload")
    uri = _field(evidence, "uri")
    expected_sha = str(_field(evidence, "sha256") or "").strip().lower() or None
    digest = str(_field(evidence, "digest") or "").strip().lower() or None
    resolved_mime = str(mime_type or _field(evidence, "mime_type") or DEFAULT_MIME_TYPE)

    if storage in ("local", "s3"):
        if not uri or not isinstance(uri, str):
            raise EvidenceCorruptError(f"{storage} 证据缺少 uri 元数据")
        active_store = store if store is not None else default_store(storage)
        data = active_store.get(uri)
        actual = payload_digest(data)
        if expected_sha and actual != expected_sha:
            raise EvidenceCorruptError("证据内容与记录 sha256 不匹配")
        if not expected_sha and digest and _SHA256_RE.fullmatch(digest) and actual != digest:
            raise EvidenceCorruptError("证据内容与记录 digest 不匹配")
        if expected_sha:
            verified = True
        else:
            uri_tail = uri.rsplit("/", 1)[-1].lower()
            verified = storage in ("local", "s3") and uri_tail == actual
        return EvidenceRead(
            data=data,
            sha256=actual,
            verified=verified,
            storage=storage,
            mime_type=resolved_mime,
            payload=stored_payload if isinstance(stored_payload, (dict, list)) else None,
        )

    if storage not in ("", "inline"):
        raise EvidenceStoreError(f"不支持的证据存储方式: {storage!r}")
    if stored_payload is None:
        raise EvidenceCorruptError("内联证据缺少 payload")
    data = serialize_payload(stored_payload)
    actual = payload_digest(data)
    if expected_sha and actual != expected_sha:
        raise EvidenceCorruptError("证据内容与记录 sha256 不匹配")
    if not expected_sha and digest and _SHA256_RE.fullmatch(digest) and actual != digest:
        raise EvidenceCorruptError("证据内容与记录 digest 不匹配")
    verified = bool(expected_sha and actual == expected_sha)
    return EvidenceRead(
        data=data,
        sha256=actual,
        verified=verified,
        storage="inline",
        mime_type=resolved_mime,
        payload=stored_payload,
    )


def read_bytes(evidence: Any, *, store: EvidenceStore | None = None) -> bytes:
    """读取证据字节（强制校验），失败抛类型化异常。"""
    return read_content(evidence, store=store).data


def read_payload(
    evidence: Any,
    *,
    store: EvidenceStore | None = None,
    mime_type: str | None = None,
) -> EvidenceRead:
    """读取并解析 JSON 证据载荷，返回带 verified 标记的结果对象。"""
    result = read_content(evidence, store=store, mime_type=mime_type)
    try:
        parsed = json.loads(result.data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EvidenceCorruptError("证据内容不是有效 JSON") from exc
    return replace(result, payload=parsed)


__all__ = [
    "ConfigurationError",
    "DEFAULT_INLINE_MAX_BYTES",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "DEFAULT_MIME_TYPE",
    "DEFAULT_S3_LIFECYCLE_ABORT_DAYS",
    "DEFAULT_S3_LIFECYCLE_DAYS",
    "DEFAULT_S3_LIFECYCLE_NONCURRENT_DAYS",
    "DEFAULT_S3_LIFECYCLE_RULE_ID",
    "DEFAULT_S3_PART_SIZE",
    "DEFAULT_STREAM_CHUNK_SIZE",
    "EvidenceCorruptError",
    "EvidenceNotFoundError",
    "EvidenceRead",
    "EvidenceStore",
    "EvidenceStoreConfigurationError",
    "EvidenceStoreError",
    "EvidenceTooLargeError",
    "InMemoryEvidenceStore",
    "LocalEvidenceStore",
    "PreparedEvidence",
    "S3EvidenceStore",
    "S3Transport",
    "StoredEvidence",
    "StoredObjectInfo",
    "build_bucket_lifecycle_xml",
    "default_evidence_dir",
    "default_store",
    "get_bucket_lifecycle_abort_days",
    "get_bucket_lifecycle_days",
    "get_bucket_lifecycle_noncurrent_days",
    "get_inline_max_bytes",
    "get_max_upload_bytes",
    "normalize_lifecycle_prefix",
    "parse_bucket_lifecycle_xml",
    "payload_digest",
    "prepare_evidence",
    "prepare_payload",
    "read_bytes",
    "read_content",
    "read_payload",
    "serialize_payload",
    "sha256_hex",
    "stored_from_payload",
]
