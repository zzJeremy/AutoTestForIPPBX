"""R-06 EvidenceStore 单元测试（stdlib-only，无数据库/网络）。"""

from __future__ import annotations

import hashlib
import importlib.util
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import pytest

from app.services import evidence_store as es
from app.services.evidence_store import (
    ConfigurationError,
    EvidenceCorruptError,
    EvidenceNotFoundError,
    EvidenceStoreError,
    EvidenceTooLargeError,
    InMemoryEvidenceStore,
    LocalEvidenceStore,
    S3EvidenceStore,
    default_store,
    get_inline_max_bytes,
    get_max_upload_bytes,
    payload_digest,
    prepare_payload,
    read_content,
    read_payload,
    serialize_payload,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 序列化 / 摘要
# ---------------------------------------------------------------------------

def test_serialize_payload_is_stable_sorted_compact_and_utf8():
    a = serialize_payload({"b": 1, "a": "中文", "c": [3, 2]})
    b = serialize_payload({"c": [3, 2], "a": "中文", "b": 1})
    assert a == b
    assert a.decode("utf-8") == '{"a":"中文","b":1,"c":[3,2]}'
    assert payload_digest(a) == payload_digest(b)
    assert len(payload_digest(a)) == 64


def test_payload_digest_accepts_str_and_bytes_equally():
    assert payload_digest("abc") == payload_digest(b"abc")


def test_inline_threshold_env_override(monkeypatch):
    monkeypatch.setenv("IPPBX_EVIDENCE_INLINE_MAX_BYTES", "123")
    assert get_inline_max_bytes() == 123
    assert get_inline_max_bytes(456) == 456
    monkeypatch.setenv("IPPBX_EVIDENCE_INLINE_MAX_BYTES", "bad")
    assert get_inline_max_bytes() == es.DEFAULT_INLINE_MAX_BYTES


# ---------------------------------------------------------------------------
# LocalEvidenceStore：内容寻址、原子写、校验、路径逃逸
# ---------------------------------------------------------------------------

def test_local_store_content_addressed_put_get_exists_verify_delete(tmp_path):
    store = LocalEvidenceStore(tmp_path / "evidence")
    data = b'{"ok":true}'
    stored = store.put("executions/1/cases/2/evidence/a.json", data, mime_type="application/json")

    assert stored.uri == f"{stored.sha256[:2]}/{stored.sha256}"
    assert stored.sha256 == payload_digest(data)
    assert stored.size_bytes == len(data)
    assert store.exists(stored.uri) is True
    assert store.verify(stored.uri, stored.sha256) is True
    assert store.verify(stored.uri, "0" * 64) is False
    assert store.get(stored.uri) == data

    target = tmp_path / "evidence" / stored.uri
    assert target.is_file()
    # 无残留临时文件
    assert [p.name for p in target.parent.iterdir()] == [stored.sha256]

    # 内容寻址去重：同内容不同 key 得到同一 URI
    again = store.put("another/key", data)
    assert again.uri == stored.uri

    store.delete(stored.uri)
    assert store.exists(stored.uri) is False
    with pytest.raises(EvidenceNotFoundError):
        store.get(stored.uri)
    # 重复删除幂等
    store.delete(stored.uri)


def test_local_store_atomic_write_replaces_and_cleans_tmp_on_failure(tmp_path, monkeypatch):
    store = LocalEvidenceStore(tmp_path)
    stored = store.put("k", b"first")
    # 同内容重写幂等
    assert store.put("k2", b"first").uri == stored.uri

    # 模拟 os.replace 失败：临时文件必须清理，原对象保持可读
    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(es.os, "replace", boom)
    with pytest.raises(EvidenceStoreError):
        store.put("k3", b"second")
    monkeypatch.undo()
    assert store.get(stored.uri) == b"first"
    directory = tmp_path / stored.uri.split("/")[0]
    assert not any(p.name.endswith(".tmp") for p in directory.iterdir())


def test_local_store_detects_corruption_on_read(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    stored = store.put("k", b"original")
    target = tmp_path / stored.uri
    target.write_bytes(b"tampered")

    with pytest.raises(EvidenceCorruptError):
        store.get(stored.uri)
    assert store.verify(stored.uri, stored.sha256) is False


def test_local_store_missing_object_raises_not_found(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    missing_uri = "ab/" + "ab" + "0" * 62
    assert store.exists(missing_uri) is False
    with pytest.raises(EvidenceNotFoundError):
        store.get(missing_uri)
    assert store.verify(missing_uri, "ab" + "0" * 62) is False


@pytest.mark.parametrize(
    "bad_uri",
    [
        "../secret",
        "/etc/passwd",
        "aa/../../outside",
        "aa\\bb",
        "aa/\x00bb",
        "",
        "aa/not-hex",
        "zz/" + "ab" + "0" * 62,
        "ab/" + "cd" + "0" * 62,  # 分片与摘要不一致
        "executions/1/evidence.json",
    ],
)
def test_local_store_rejects_traversal_and_invalid_uri(tmp_path, bad_uri):
    store = LocalEvidenceStore(tmp_path)
    for action in (store.get, store.exists, store.delete):
        with pytest.raises(EvidenceStoreError):
            action(bad_uri)


@pytest.mark.parametrize("bad_key", ["", "  ", "/abs", "../escape", "a/../b", "a\\b", "a\x00b"])
def test_store_rejects_traversal_key_on_put(tmp_path, bad_key):
    store = LocalEvidenceStore(tmp_path)
    with pytest.raises(EvidenceStoreError):
        store.put(bad_key, b"data")


def test_local_store_rejects_non_bytes(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    with pytest.raises(EvidenceStoreError):
        store.put("k", "not-bytes")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# InMemoryEvidenceStore
# ---------------------------------------------------------------------------

def test_in_memory_store_same_semantics():
    store = InMemoryEvidenceStore()
    stored = store.put("k", b"hello")
    assert stored.uri == f"{stored.sha256[:2]}/{stored.sha256}"
    assert store.exists(stored.uri)
    assert store.get(stored.uri) == b"hello"
    assert store.verify(stored.uri, stored.sha256) is True
    assert store.verify(stored.uri, "0" * 64) is False
    store.delete(stored.uri)
    assert store.exists(stored.uri) is False
    with pytest.raises(EvidenceNotFoundError):
        store.get(stored.uri)


def test_in_memory_store_detects_corruption():
    store = InMemoryEvidenceStore()
    stored = store.put("k", b"hello")
    store._objects[stored.uri] = b"tampered"
    with pytest.raises(EvidenceCorruptError):
        store.get(stored.uri)
    assert store.verify(stored.uri, stored.sha256) is False


# ---------------------------------------------------------------------------
# 内联阈值 / 准备写入
# ---------------------------------------------------------------------------

def test_prepare_payload_inline_boundary(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    # 恰好等于阈值 → inline
    payload = {"k": "x" * 100}
    size = len(serialize_payload(payload))
    prepared = prepare_payload(payload, store=store, inline_max_bytes=size)
    assert prepared.storage == "inline"
    assert prepared.payload == payload
    assert prepared.uri is None
    assert prepared.sha256 == payload_digest(serialize_payload(payload))
    assert prepared.size_bytes == size
    assert prepared.digest == prepared.sha256

    # 阈值少 1 字节 → local
    prepared_local = prepare_payload(payload, store=store, inline_max_bytes=size - 1)
    assert prepared_local.storage == "local"
    assert prepared_local.payload is None
    assert prepared_local.uri is not None
    assert prepared_local.sha256 == payload_digest(serialize_payload(payload))
    assert prepared_local.size_bytes == size
    assert store.get(prepared_local.uri) == serialize_payload(payload)


def test_prepare_payload_default_threshold_uses_8k(monkeypatch):
    monkeypatch.delenv("IPPBX_EVIDENCE_INLINE_MAX_BYTES", raising=False)
    store = InMemoryEvidenceStore()
    small = prepare_payload({"k": "x"}, store=store)
    assert small.storage == "inline"
    large = prepare_payload({"k": "x" * 9000}, store=store)
    assert large.storage == "local"
    assert large.uri in store._objects


def test_prepare_payload_explicit_local_for_small_payload():
    store = InMemoryEvidenceStore()
    prepared = prepare_payload({"a": 1}, store=store, storage="local", mime_type="application/json")
    assert prepared.storage == "local"
    assert prepared.payload is None
    assert prepared.uri is not None
    assert store.get(prepared.uri) == b'{"a":1}'


def test_prepare_payload_unknown_storage_rejected():
    with pytest.raises(EvidenceStoreError):
        prepare_payload({"a": 1}, storage="ftp")


# ---------------------------------------------------------------------------
# 读取硬语义
# ---------------------------------------------------------------------------

def _evidence(**kwargs):
    base = dict(storage="inline", uri=None, sha256=None, digest=None, payload=None, mime_type=None)
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_read_payload_inline_verified_when_sha_matches():
    payload = {"a": 1, "b": "中文"}
    sha = payload_digest(serialize_payload(payload))
    read = read_payload(_evidence(payload=payload, sha256=sha))
    assert read.verified is True
    assert read.payload == payload
    assert read.storage == "inline"
    assert read.sha256 == sha


def test_read_payload_legacy_inline_without_metadata_succeeds_unverified():
    read = read_payload({"payload": {"legacy": True}, "storage": None})
    assert read.payload == {"legacy": True}
    assert read.verified is False


def test_read_payload_inline_missing_payload_raises_corrupt():
    with pytest.raises(EvidenceCorruptError):
        read_payload(_evidence(payload=None, storage="inline"))


def test_read_payload_inline_sha_mismatch_raises_corrupt():
    with pytest.raises(EvidenceCorruptError):
        read_payload(_evidence(payload={"a": 1}, sha256="0" * 64))


def test_read_payload_inline_digest_mismatch_raises_corrupt():
    with pytest.raises(EvidenceCorruptError):
        read_payload(_evidence(payload={"a": 1}, digest="f" * 64))


def test_read_payload_local_roundtrip_verified():
    store = InMemoryEvidenceStore()
    payload = {"steps": ["a", "b"]}
    prepared = prepare_payload(payload, store=store, storage="local")
    ev = _evidence(
        storage="local",
        uri=prepared.uri,
        sha256=prepared.sha256,
        payload=None,
        mime_type="application/json",
    )
    read = read_payload(ev, store=store)
    assert read.verified is True
    assert read.payload == payload
    assert read.mime_type == "application/json"


def test_read_payload_local_missing_object_raises():
    store = InMemoryEvidenceStore()
    ev = _evidence(storage="local", uri="ab/" + "ab" + "0" * 62, sha256="ab" + "0" * 62)
    with pytest.raises(EvidenceNotFoundError):
        read_payload(ev, store=store)


def test_read_payload_local_corrupt_object_raises():
    store = InMemoryEvidenceStore()
    prepared = prepare_payload({"a": 1}, store=store, storage="local")
    store._objects[prepared.uri] = b"corrupt"
    ev = _evidence(storage="local", uri=prepared.uri, sha256=prepared.sha256)
    with pytest.raises(EvidenceCorruptError):
        read_payload(ev, store=store)


def test_read_payload_local_record_sha_mismatch_raises():
    store = InMemoryEvidenceStore()
    prepared = prepare_payload({"a": 1}, store=store, storage="local")
    ev = _evidence(storage="local", uri=prepared.uri, sha256="0" * 64)
    with pytest.raises(EvidenceCorruptError):
        read_payload(ev, store=store)


def test_read_content_mapping_and_local_missing_uri_raises():
    with pytest.raises(EvidenceCorruptError):
        read_content({"storage": "local", "uri": None, "sha256": None})
    with pytest.raises(EvidenceStoreError):
        read_content({"storage": "unknown", "payload": {}})


def test_read_payload_non_json_content_raises_corrupt():
    store = InMemoryEvidenceStore()
    stored = store.put("k", b"not json", mime_type="text/plain")
    ev = _evidence(storage="local", uri=stored.uri, sha256=stored.sha256)
    with pytest.raises(EvidenceCorruptError):
        read_payload(ev, store=store)


def test_read_content_explicit_mime_override():
    store = InMemoryEvidenceStore()
    stored = store.put("k", b"raw-bytes", mime_type="application/octet-stream")
    ev = _evidence(storage="local", uri=stored.uri, sha256=stored.sha256, mime_type=None)
    result = read_content(ev, store=store, mime_type="application/octet-stream")
    assert result.data == b"raw-bytes"
    assert result.mime_type == "application/octet-stream"
    assert result.verified is True


# ---------------------------------------------------------------------------
# S3 实现 / 配置 / SigV4 / loopback 仿真
# ---------------------------------------------------------------------------

_S3_ENV_NAMES = (
    "IPPBX_EVIDENCE_S3_ENDPOINT",
    "IPPBX_EVIDENCE_S3_BUCKET",
    "IPPBX_EVIDENCE_S3_ACCESS_KEY",
    "IPPBX_EVIDENCE_S3_SECRET_KEY",
    "IPPBX_EVIDENCE_S3_REGION",
    "IPPBX_EVIDENCE_S3_PREFIX",
    "IPPBX_EVIDENCE_S3_TIMEOUT",
    "IPPBX_EVIDENCE_S3_PRESIGN_TTL",
    "IPPBX_EVIDENCE_S3_PART_SIZE",
)


def _clear_s3_env(monkeypatch):
    for name in _S3_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _s3_store(endpoint: str, **overrides):
    kwargs = dict(
        endpoint=endpoint,
        bucket="evidence-bucket",
        access_key="ACCESS_KEY_ID",
        secret_key="SUPER_SECRET_KEY_VALUE",
        prefix="evidence",
        region="us-east-1",
        timeout=2.0,
        presign_ttl=120,
    )
    kwargs.update(overrides)
    return S3EvidenceStore(**kwargs)


def _valid_s3_uri(data: bytes = b"hello") -> str:
    digest = hashlib.sha256(data).hexdigest()
    return f"s3://evidence-bucket/evidence/{digest[:2]}/{digest}"


def test_s3_store_missing_config_raises_configuration_error(monkeypatch):
    _clear_s3_env(monkeypatch)
    with pytest.raises(ConfigurationError) as exc:
        S3EvidenceStore()
    message = str(exc.value)
    for name in (
        "IPPBX_EVIDENCE_S3_ENDPOINT",
        "IPPBX_EVIDENCE_S3_BUCKET",
        "IPPBX_EVIDENCE_S3_ACCESS_KEY",
        "IPPBX_EVIDENCE_S3_SECRET_KEY",
    ):
        assert name in message

    with pytest.raises(ConfigurationError) as exc2:
        S3EvidenceStore(endpoint="http://minio:9000", bucket="evidence")
    assert "IPPBX_EVIDENCE_S3_ACCESS_KEY" in str(exc2.value)
    assert "IPPBX_EVIDENCE_S3_SECRET_KEY" in str(exc2.value)
    assert issubclass(ConfigurationError, EvidenceStoreError)


def test_s3_store_explicit_kwargs_and_defaults(monkeypatch):
    _clear_s3_env(monkeypatch)
    store = S3EvidenceStore(
        endpoint="https://minio.local:9443/",
        bucket="evidence",
        access_key="AK",
        secret_key="SK",
    )
    assert store.endpoint == "https://minio.local:9443"
    assert store.bucket == "evidence"
    assert store.region == "us-east-1"
    assert store.prefix == "evidence"
    assert store.timeout == 5.0
    assert store.presign_ttl == 300
    assert store.storage_name == "s3"
    assert "SK" not in repr(store)
    assert "SK" not in str(store)

    custom = S3EvidenceStore(
        endpoint="http://127.0.0.1:9000",
        bucket="bucket1",
        access_key="AK",
        secret_key="SK",
        region="cn-north-1",
        prefix="",
        timeout=1.5,
        presign_ttl=60,
    )
    assert custom.region == "cn-north-1"
    assert custom.prefix == ""
    assert custom.timeout == 1.5
    assert custom.presign_ttl == 60


def test_s3_store_env_config_and_validation(monkeypatch):
    _clear_s3_env(monkeypatch)
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_BUCKET", "evidence")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_ACCESS_KEY", "AK")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_SECRET_KEY", "SK")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_REGION", "us-west-2")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_PREFIX", "ev/")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_TIMEOUT", "2.5")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_PRESIGN_TTL", "90")
    store = S3EvidenceStore()
    assert store.scheme == "http"
    assert store.netloc == "minio:9000"
    assert store.region == "us-west-2"
    assert store.prefix == "ev"
    assert store.timeout == 2.5
    assert store.presign_ttl == 90

    base = dict(endpoint="http://minio:9000", bucket="evidence", access_key="AK", secret_key="SK")
    for bad in (
        {"endpoint": "ftp://minio:9000"},
        {"endpoint": "http://user:ExampleUrlsecret007@minio:9000"},
        {"endpoint": "http://minio:9000/path"},
        {"bucket": "../evil"},
        {"prefix": "../evil"},
        {"timeout": 0},
        {"timeout": "abc"},
        {"presign_ttl": 0},
        {"presign_ttl": 604801},
    ):
        payload = dict(base)
        payload.update(bad)
        with pytest.raises(ConfigurationError):
            S3EvidenceStore(**payload)


def test_sigv4_signing_key_known_aws_test_vector():
    # AWS Signature Version 4 文档示例（2012-02-15 / us-east-1 / iam）
    key = es._signing_key(
        "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20120215", "us-east-1", "iam"
    )
    assert key.hex() == "f4780e2d9f65fa895f9c67b32ce1baf0b0d8a43505a000a1a9e090d414db404d"


def test_sigv4_canonical_encoding_and_authorization_components(monkeypatch):
    assert es._canonical_query_string({"b": "2 3", "a": "x/y+z~"}) == "a=x%2Fy%2Bz~&b=2%203"
    utf8_sha = "a" * 64
    assert (
        es._canonical_uri(f"/evidence-bucket/evidence/aa/{utf8_sha}")
        == f"/evidence-bucket/evidence/aa/{utf8_sha}"
    )

    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(es, "_utcnow", lambda: fixed)
    captured = []

    def transport(method, url, headers, body, timeout):
        captured.append((method, url, dict(headers), body))
        return 200, {}, b""

    store = _s3_store(
        "http://minio.local:9000",
        transport=transport,
        prefix="evidence",
    )
    headers = store._request("PUT", "/evidence-bucket/evidence/aa/" + "a" * 64, body=b"abc", content_type="application/json")
    assert headers[0] == 200
    method, url, sent_headers, body = captured[0]
    assert method == "PUT"
    assert body == b"abc"
    assert url == "http://minio.local:9000/evidence-bucket/evidence/aa/" + "a" * 64
    auth = sent_headers["Authorization"]
    assert auth.startswith(
        "AWS4-HMAC-SHA256 Credential=ACCESS_KEY_ID/20260102/us-east-1/s3/aws4_request, "
    )
    assert "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date" in auth
    signature = auth.rsplit("Signature=", 1)[1]
    assert len(signature) == 64 and all(ch in "0123456789abcdef" for ch in signature)
    assert sent_headers["x-amz-date"] == "20260102T030405Z"
    assert sent_headers["x-amz-content-sha256"] == hashlib.sha256(b"abc").hexdigest()
    assert sent_headers["Host"] == "minio.local:9000"
    assert "SUPER_SECRET_KEY_VALUE" not in " ".join(
        f"{k}:{v}" for k, v in sent_headers.items()
    )

    # 相同输入/时间签名确定性
    store._request("PUT", "/evidence-bucket/evidence/aa/" + "a" * 64, body=b"abc", content_type="application/json")
    assert captured[1][2]["Authorization"] == auth

    # GET 空载荷摘要
    store._request("GET", "/evidence-bucket/evidence/aa/" + "a" * 64)
    assert captured[2][2]["x-amz-content-sha256"] == hashlib.sha256(b"").hexdigest()


def test_s3_presigned_url_components_no_network(monkeypatch):
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(es, "_utcnow", lambda: fixed)
    called = []

    def transport(*args, **kwargs):
        called.append(args)
        raise AssertionError("presign must not make network requests")

    store = _s3_store("http://minio.local:9000", transport=transport)
    uri = _valid_s3_uri(b"payload")
    url = store.presigned_get_url(uri)
    assert called == []
    parsed = urlsplit(url)
    assert parsed.scheme == "http"
    assert parsed.netloc == "minio.local:9000"
    assert parsed.path == "/evidence-bucket/evidence/" + uri.split("/evidence/", 1)[1]
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    assert query["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert query["X-Amz-Credential"] == "ACCESS_KEY_ID/20260102/us-east-1/s3/aws4_request"
    assert query["X-Amz-Date"] == "20260102T030405Z"
    assert query["X-Amz-Expires"] == "120"
    assert query["X-Amz-SignedHeaders"] == "host"
    assert len(query["X-Amz-Signature"]) == 64
    assert "SUPER_SECRET_KEY_VALUE" not in url

    custom = store.presigned_get_url(uri, expires=60)
    assert parse_qs(urlsplit(custom).query)["X-Amz-Expires"] == ["60"]
    for bad_ttl in (0, -1, 604801, True, "60"):
        with pytest.raises(EvidenceStoreError):
            store.presigned_get_url(uri, expires=bad_ttl)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_uri",
    [
        "",
        "../secret",
        "/etc/passwd",
        "aa/" + "ab" + "0" * 62,
        "s3://other-bucket/evidence/ab/" + "ab" + "0" * 62,
        "s3://evidence-bucket/other/ab/" + "ab" + "0" * 62,
        "s3://evidence-bucket/evidence/../ab/" + "ab" + "0" * 62,
        "s3://evidence-bucket/evidence/aa/../../x",
        "s3://evidence-bucket/evidence/ab\\cd",
        "s3://evidence-bucket/evidence/ab/\x00",
        "s3://evidence-bucket/evidence/zz/" + "ab" + "0" * 62,
        "s3://evidence-bucket/evidence/ab/" + "cd" + "0" * 62,
        "s3://evidence-bucket/evidence/ab/not-hex",
        "s3://evidence-bucket/evidence/ab/" + "ab" + "0" * 62 + "?x=1",
    ],
)
def test_s3_store_rejects_traversal_and_invalid_uri_without_network(bad_uri):
    def transport(*args, **kwargs):
        raise AssertionError("invalid URI must be rejected before any request")

    store = _s3_store("http://minio.local:9000", transport=transport)
    for action in (store.get, store.exists, store.delete):
        with pytest.raises(EvidenceStoreError):
            action(bad_uri)
    with pytest.raises(EvidenceStoreError):
        store.verify(bad_uri, "0" * 64)
    with pytest.raises(EvidenceStoreError):
        store.presigned_get_url(bad_uri)


def test_s3_store_rejects_bad_key_and_non_bytes_before_network():
    def transport(*args, **kwargs):
        raise AssertionError("invalid input must be rejected before any request")

    store = _s3_store("http://minio.local:9000", transport=transport)
    for bad_key in ("", "  ", "/abs", "../escape", "a/../b", "a\\b", "a\x00b"):
        with pytest.raises(EvidenceStoreError):
            store.put(bad_key, b"data")
    with pytest.raises(EvidenceStoreError):
        store.put("k", "not-bytes")  # type: ignore[arg-type]


def test_s3_store_wraps_network_errors_and_http_failures():
    uri = _valid_s3_uri()

    for exc in (ConnectionRefusedError("refused"), TimeoutError("timed out")):
        def boom(*args, _exc=exc, **kwargs):
            raise _exc

        store = _s3_store("http://minio.local:9000", transport=boom)
        with pytest.raises(EvidenceStoreError) as excinfo:
            store.get(uri)
        assert not isinstance(excinfo.value, ConfigurationError)
        assert "SUPER_SECRET_KEY_VALUE" not in str(excinfo.value)

    def status(code, body=b""):
        return lambda *args, **kwargs: (code, {}, body)

    store_403 = _s3_store("http://minio.local:9000", transport=status(403, b"<Error/>"))
    with pytest.raises(EvidenceStoreError) as excinfo403:
        store_403.get(uri)
    assert "403" in str(excinfo403.value)
    with pytest.raises(EvidenceStoreError):
        store_403.put("k", b"data")
    with pytest.raises(EvidenceStoreError):
        store_403.exists(uri)
    with pytest.raises(EvidenceStoreError):
        store_403.delete(uri)

    store_bad_xml = _s3_store(
        "http://minio.local:9000", transport=lambda *a, **k: (200, {}, b"not-xml")
    )
    with pytest.raises(EvidenceStoreError):
        store_bad_xml.list_objects()

    store_404_put = _s3_store("http://minio.local:9000", transport=status(404))
    with pytest.raises(EvidenceStoreError):
        store_404_put.put("k", b"data")


class _S3RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _state(self):
        return self.server.state

    def _authorized(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("AWS4-HMAC-SHA256 "):
            self._send(403)
            return False
        if "Credential=ACCESS_KEY_ID/" not in auth:
            self._send(403)
            return False
        if "SignedHeaders=" not in auth or "Signature=" not in auth:
            self._send(403)
            return False
        return True

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/xml"):
        self.send_response(status)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _target(self):
        parsed = urlsplit(self.path)
        raw_path = unquote(parsed.path).lstrip("/")
        if "/" in raw_path:
            bucket, key = raw_path.split("/", 1)
        else:
            bucket, key = raw_path, ""
        query = parse_qs(parsed.query, keep_blank_values=True)
        return bucket, key, query

    def _record(self, method: str):
        state = self._state()
        state.requests.append(
            {
                "method": method,
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )

    def do_PUT(self):  # noqa: N802
        self._record("PUT")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket or not key:
            self._send(404)
            return
        upload_id = (query.get("uploadId") or [""])[0]
        if upload_id:
            if getattr(state, "fail_upload_part", False):
                self._send(500, b"<Error><Code>InternalError</Code></Error>")
                return
            upload = state.uploads.get(upload_id)
            if not upload or upload["key"] != key:
                self._send(404)
                return
            part_number = int((query.get("partNumber") or ["0"])[0])
            etag = f'"etag-{part_number}-{len(body)}"'
            upload["parts"][part_number] = {"body": body, "etag": etag}
            self.send_response(200)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        state.objects[key] = (body, state.fixed_time)
        self._send(200)

    def do_POST(self):  # noqa: N802
        self._record("POST")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket or not key:
            self._send(404)
            return
        if "uploads" in query:
            state.upload_seq += 1
            upload_id = f"upload-{state.upload_seq}"
            state.uploads[upload_id] = {"key": key, "parts": {}}
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<InitiateMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<Bucket>{escape(bucket)}</Bucket>"
                f"<Key>{escape(key)}</Key>"
                f"<UploadId>{escape(upload_id)}</UploadId>"
                "</InitiateMultipartUploadResult>"
            ).encode("utf-8")
            self._send(200, xml)
            return
        upload_id = (query.get("uploadId") or [""])[0]
        if upload_id:
            upload = state.uploads.get(upload_id)
            if not upload or upload["key"] != key:
                self._send(404)
                return
            try:
                root = ET.fromstring(body)
            except ET.ParseError:
                self._send(400)
                return
            requested = []
            for node in root:
                if node.tag.rsplit("}", 1)[-1] != "Part":
                    continue
                number = None
                etag = None
                for child in node:
                    tag = child.tag.rsplit("}", 1)[-1]
                    if tag == "PartNumber":
                        number = int(child.text or "0")
                    elif tag == "ETag":
                        etag = child.text
                requested.append((number, etag))
            expected = sorted(upload["parts"])
            if [number for number, _etag in requested] != expected:
                self._send(400, b"<Error><Code>InvalidPart</Code></Error>")
                return
            for number, etag in requested:
                if upload["parts"][number]["etag"] != etag:
                    self._send(400, b"<Error><Code>InvalidPart</Code></Error>")
                    return
            data = b"".join(upload["parts"][number]["body"] for number in expected)
            state.objects[key] = (data, state.fixed_time)
            del state.uploads[upload_id]
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<CompleteMultipartUploadResult>"
                f"<Key>{escape(key)}</Key>"
                "</CompleteMultipartUploadResult>"
            ).encode("utf-8")
            self._send(200, xml)
            return
        self._send(400, b"<Error><Code>InvalidRequest</Code></Error>")

    def do_HEAD(self):  # noqa: N802
        self._record("HEAD")
        if not self._authorized():
            return
        bucket, key, _query = self._target()
        state = self._state()
        if bucket != state.bucket or key not in state.objects:
            self._send(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(state.objects[key][0])))
        self.end_headers()

    def do_DELETE(self):  # noqa: N802
        self._record("DELETE")
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket:
            self._send(404)
            return
        upload_id = (query.get("uploadId") or [""])[0]
        if upload_id:
            state.uploads.pop(upload_id, None)
            self._send(204)
            return
        if key in state.objects:
            del state.objects[key]
            self._send(204)
        else:
            self._send(404)

    def do_GET(self):  # noqa: N802
        self._record("GET")
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket:
            self._send(404)
            return
        if key == "" and query.get("list-type") == ["2"]:
            self._list_objects(bucket, query)
            return
        if key not in state.objects:
            self._send(404, b"<Error><Code>NoSuchKey</Code></Error>")
            return
        body = state.objects[key][0]
        self._send(200, body, content_type="application/octet-stream")

    def _list_objects(self, bucket: str, query):
        state = self._state()
        prefix = (query.get("prefix") or [""])[0]
        token = (query.get("continuation-token") or ["0"])[0]
        try:
            start = int(token)
        except ValueError:
            start = 0
        keys = [key for key in sorted(state.objects) if key.startswith(prefix)]
        page = keys[start:start + state.page_size]
        next_index = start + state.page_size
        truncated = next_index < len(keys)
        items = []
        for key in page:
            body, ts = state.objects[key]
            stamp = ts.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            items.append(
                "<Contents>"
                f"<Key>{escape(key)}</Key>"
                f"<LastModified>{stamp}</LastModified>"
                f"<ETag>\"etag\"</ETag>"
                f"<Size>{len(body)}</Size>"
                "<StorageClass>STANDARD</StorageClass>"
                "</Contents>"
            )
        token_xml = (
            f"<NextContinuationToken>{next_index}</NextContinuationToken>"
            if truncated
            else ""
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<Name>{escape(bucket)}</Name>"
            f"<Prefix>{escape(prefix)}</Prefix>"
            f"<KeyCount>{len(page)}</KeyCount>"
            "<MaxKeys>1000</MaxKeys>"
            f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>"
            + "".join(items)
            + token_xml
            + "</ListBucketResult>"
        ).encode("utf-8")
        self._send(200, xml)


@pytest.fixture
def s3_loopback():
    state = SimpleNamespace(
        bucket="evidence-bucket",
        objects={},
        uploads={},
        upload_seq=0,
        fail_upload_part=False,
        requests=[],
        page_size=2,
        fixed_time=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _S3RequestHandler)
    server.state = state
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield endpoint, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_s3_loopback_put_get_exists_verify_delete_and_corruption(s3_loopback):
    endpoint, state = s3_loopback
    store = _s3_store(endpoint)
    data = b'{"signal":"200","msg":"\xe4\xb8\xad\xe6\x96\x87"}'
    digest = hashlib.sha256(data).hexdigest()

    stored = store.put("executions/1/cases/2/evidence/a.json", data, mime_type="application/json")
    key = f"evidence/{digest[:2]}/{digest}"
    assert stored.uri == f"s3://evidence-bucket/{key}"
    assert stored.sha256 == digest
    assert stored.size_bytes == len(data)
    assert state.objects[key][0] == data
    assert store.exists(stored.uri) is True
    assert store.verify(stored.uri, digest) is True
    assert store.verify(stored.uri, "0" * 64) is False
    assert store.get(stored.uri) == data
    # 内容寻址幂等
    again = store.put("another/key", data)
    assert again.uri == stored.uri

    put_req = next(req for req in state.requests if req["method"] == "PUT")
    assert put_req["headers"]["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=ACCESS_KEY_ID/"
    )
    assert put_req["headers"]["x-amz-content-sha256"] == digest
    assert put_req["headers"]["content-type"] == "application/json"
    assert put_req["path"] == f"/evidence-bucket/{key}"
    assert "SUPER_SECRET_KEY_VALUE" not in str(put_req["headers"])
    assert all(
        req["headers"].get("authorization", "").startswith("AWS4-HMAC-SHA256 ")
        for req in state.requests
    )

    # 损坏：服务端内容被篡改 -> get 报 EvidenceCorruptError，verify 为 False
    state.objects[key] = (b"tampered", state.fixed_time)
    with pytest.raises(EvidenceCorruptError):
        store.get(stored.uri)
    assert store.verify(stored.uri, digest) is False
    state.objects[key] = (data, state.fixed_time)

    store.delete(stored.uri)
    assert store.exists(stored.uri) is False
    with pytest.raises(EvidenceNotFoundError):
        store.get(stored.uri)
    # 重复删除幂等
    store.delete(stored.uri)
    assert store.verify(stored.uri, digest) is False


def test_s3_loopback_list_objects_paginates_and_parses_xml(s3_loopback):
    endpoint, state = s3_loopback
    store = _s3_store(endpoint)
    stored_objects = [
        store.put(f"k{index}", f'{{"n":{index}}}'.encode("utf-8")) for index in range(3)
    ]
    assert len({item.uri for item in stored_objects}) == 3

    objects = store.list_objects()
    assert len(objects) == 3
    assert {item.uri for item in objects} == {item.uri for item in stored_objects}
    for item in objects:
        assert item.key.startswith("evidence/")
        assert item.size_bytes > 0
        assert item.last_modified == state.fixed_time
    list_requests = [
        req for req in state.requests if req["method"] == "GET" and "list-type=2" in req["path"]
    ]
    # page_size=2，3 个对象需要 2 页（含 continuation-token）
    assert len(list_requests) == 2
    assert "continuation-token=" in list_requests[1]["path"]

    empty = store.list_objects(prefix="no-such-prefix")
    assert empty == []
    assert "prefix=evidence%2Fno-such-prefix" in state.requests[-1]["path"]


def test_s3_loopback_prepare_and_read_content_roundtrip(s3_loopback):
    endpoint, _state = s3_loopback
    store = _s3_store(endpoint)
    payload = {"blob": "x" * 9000, "nested": {"ok": True}}
    prepared = prepare_payload(payload, store=store, storage="s3")
    assert prepared.storage == "s3"
    assert prepared.uri and prepared.uri.startswith("s3://evidence-bucket/evidence/")
    assert prepared.payload is None
    assert store.get(prepared.uri) == serialize_payload(payload)

    evidence = _evidence(
        storage="s3",
        uri=prepared.uri,
        sha256=prepared.sha256,
        payload=None,
        mime_type="application/json",
    )
    read = read_payload(evidence, store=store)
    assert read.payload == payload
    assert read.verified is True
    assert read.storage == "s3"

    # 记录 sha 不匹配保留硬语义
    bad = _evidence(storage="s3", uri=prepared.uri, sha256="0" * 64)
    with pytest.raises(EvidenceCorruptError):
        read_payload(bad, store=store)

    # s3 对象缺失映射为 EvidenceNotFoundError
    missing = _evidence(storage="s3", uri=_valid_s3_uri(b"missing"), sha256="0" * 64)
    with pytest.raises(EvidenceNotFoundError):
        read_content(missing, store=store)


def test_default_store_local_and_unknown_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("IPPBX_EVIDENCE_DIR", str(tmp_path / "ev"))
    monkeypatch.setenv("IPPBX_EVIDENCE_BACKEND", "local")
    store = default_store()
    assert isinstance(store, LocalEvidenceStore)
    assert store.base_dir == tmp_path / "ev"
    with pytest.raises(ConfigurationError):
        default_store("unknown")


# ---------------------------------------------------------------------------
# 回填脚本纯函数（import 不连接数据库/网络）
# ---------------------------------------------------------------------------

def _load_backfill_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "evidence_backfill.py"
    spec = importlib.util.spec_from_file_location("evidence_backfill_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_script_imports_without_db_and_defaults_to_dry_run():
    mod = _load_backfill_script()
    parser = mod.build_parser()
    args = parser.parse_args([])
    assert args.apply is False
    assert args.offload is False
    assert args.limit is None
    assert args.batch_size == 200

    summary = {
        "dry_run": True,
        "scanned": 3,
        "updated": 0,
        "skipped": 1,
        "missing_payload": 0,
        "errors": 0,
        "would_update": 2,
        "would_offload": 1,
        "offloaded": 0,
        "bytes_scanned": 1024,
        "offload_bytes": 900,
        "error_details": [],
    }
    text = mod.format_summary(summary)
    assert "[DRY-RUN]" in text
    assert "scanned=3" in text
    assert "would_offload=1" in text
    assert mod._to_async_url("postgresql://u:ExampleUrlsecret012@h/db").startswith("postgresql+asyncpg://")


def test_backfill_script_rejects_invalid_limits_without_connecting(monkeypatch):
    mod = _load_backfill_script()
    called = {"run": False}

    def fake_run(coro):
        called["run"] = True
        coro.close()
        return None

    monkeypatch.setattr(mod.asyncio, "run", fake_run)
    assert mod.main(["--limit", "0"]) == 3
    assert mod.main(["--batch-size", "0"]) == 3
    assert mod.main(["--after-id", "-1"]) == 3
    assert called["run"] is False


# ---------------------------------------------------------------------------
# 流式上传 / 流式下载（R-06 follow-up）
# ---------------------------------------------------------------------------

def test_get_max_upload_bytes_env_and_validation(monkeypatch):
    monkeypatch.delenv("IPPBX_EVIDENCE_MAX_UPLOAD_BYTES", raising=False)
    assert get_max_upload_bytes() == es.DEFAULT_MAX_UPLOAD_BYTES
    monkeypatch.setenv("IPPBX_EVIDENCE_MAX_UPLOAD_BYTES", "1234")
    assert get_max_upload_bytes() == 1234
    assert get_max_upload_bytes(10) == 10
    monkeypatch.setenv("IPPBX_EVIDENCE_MAX_UPLOAD_BYTES", "bad")
    assert get_max_upload_bytes() == es.DEFAULT_MAX_UPLOAD_BYTES
    with pytest.raises(EvidenceStoreError):
        get_max_upload_bytes(-1)


def test_local_store_put_stream_chunks_digest_and_no_tmp_left(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    data = b'{"stream":"yes"}'
    stored = store.put_stream(
        "executions/1/cases/2/evidence/stream",
        iter([b'{"str', bytearray(b"eam"), memoryview(b'":"yes"}')]),
        mime_type="application/json",
    )
    digest = hashlib.sha256(data).hexdigest()
    assert stored.sha256 == digest
    assert stored.uri == f"{digest[:2]}/{digest}"
    assert stored.size_bytes == len(data)
    assert store.get(stored.uri) == data
    assert not any(p.name.endswith(".tmp") for p in tmp_path.rglob("*") if p.is_file())
    # 内容寻址去重：相同字节同一 URI
    again = store.put_stream("other", [data])
    assert again.uri == stored.uri


def test_local_store_put_stream_enforces_max_bytes_and_cleans_tmp(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    with pytest.raises(EvidenceTooLargeError) as exc:
        store.put_stream("k", [b"abc", b"def"], max_bytes=5)
    assert exc.value.limit == 5
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    with pytest.raises(EvidenceStoreError):
        store.put_stream("k", [b"a"], max_bytes=-1)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_local_store_put_stream_cleans_tmp_on_source_and_replace_error(tmp_path, monkeypatch):
    store = LocalEvidenceStore(tmp_path)

    def bad_source():
        yield b"partial"
        raise RuntimeError("source broke")

    with pytest.raises(RuntimeError):
        store.put_stream("k", bad_source())
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(es.os, "replace", boom)
    with pytest.raises(EvidenceStoreError):
        store.put_stream("k", [b"payload"])
    monkeypatch.undo()
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    # 非 bytes 分块拒绝并清理
    with pytest.raises(EvidenceStoreError):
        store.put_stream("k", ["not-bytes"])
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_local_store_stream_empty_payload(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    stored = store.put_stream("k", [])
    assert stored.sha256 == hashlib.sha256(b"").hexdigest()
    assert stored.size_bytes == 0
    assert store.get(stored.uri) == b""


def test_local_store_iter_get_streams_and_verifies_digest(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    data = b"0123456789abcdef"
    stored = store.put_stream("k", [data])
    chunks = list(store.get_stream(stored.uri, chunk_size=4))
    assert chunks == [b"0123", b"4567", b"89ab", b"cdef"]
    assert b"".join(store.iter_get(stored.uri, chunk_size=3, verify=True)) == data
    with pytest.raises(EvidenceNotFoundError):
        list(store.iter_get("ab/" + "ab" + "0" * 62, chunk_size=4))
    with pytest.raises(EvidenceStoreError):
        list(store.get_stream(stored.uri, chunk_size=0))

    target = tmp_path / stored.uri
    target.write_bytes(b"X" * len(data))
    with pytest.raises(EvidenceCorruptError):
        list(store.iter_get(stored.uri, chunk_size=4, verify=True))
    assert b"".join(store.iter_get(stored.uri, chunk_size=4, verify=False)) == b"X" * len(data)


def test_in_memory_store_put_stream_and_iter_get_limit_and_corruption():
    store = InMemoryEvidenceStore()
    stored = store.put_stream("k", [b"abc", b"", b"def"], max_bytes=6)
    assert stored.sha256 == hashlib.sha256(b"abcdef").hexdigest()
    assert store.get(stored.uri) == b"abcdef"
    assert list(store.get_stream(stored.uri, chunk_size=2)) == [b"ab", b"cd", b"ef"]
    with pytest.raises(EvidenceTooLargeError):
        store.put_stream("k", [b"abcdefg"], max_bytes=6)
    assert len(store._objects) == 1
    store._objects[stored.uri] = b"tampered"
    with pytest.raises(EvidenceCorruptError):
        list(store.iter_get(stored.uri, chunk_size=3, verify=True))


def test_s3_store_part_size_env_and_validation(monkeypatch):
    _clear_s3_env(monkeypatch)
    base = dict(
        endpoint="http://minio.local:9000",
        bucket="evidence-bucket",
        access_key="AK",
        secret_key="SK",
    )
    assert _s3_store("http://minio.local:9000").part_size == es.DEFAULT_S3_PART_SIZE
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_PART_SIZE", "16")
    assert S3EvidenceStore(**base).part_size == 16
    assert S3EvidenceStore(**base, part_size=4).part_size == 4
    for bad in ("0", "-1", "abc"):
        monkeypatch.setenv("IPPBX_EVIDENCE_S3_PART_SIZE", bad)
        with pytest.raises(ConfigurationError):
            S3EvidenceStore(**base)
    with pytest.raises(ConfigurationError):
        S3EvidenceStore(**base, part_size=0)


def test_s3_loopback_put_stream_multipart_and_stream_download(s3_loopback):
    endpoint, state = s3_loopback
    store = _s3_store(endpoint, part_size=4)
    data = b"abcdefghij"
    digest = hashlib.sha256(data).hexdigest()

    stored = store.put_stream(
        "executions/1/cases/2/evidence/stream",
        iter([b"abc", b"defgh", b"ij"]),
        mime_type="text/plain",
    )

    assert stored.sha256 == digest
    assert stored.size_bytes == len(data)
    key = f"evidence/{digest[:2]}/{digest}"
    assert stored.uri == f"s3://evidence-bucket/{key}"
    assert state.objects[key][0] == data
    assert state.uploads == {}

    create_reqs = [
        req for req in state.requests if req["method"] == "POST" and "uploads" in req["path"]
    ]
    part_reqs = [
        req for req in state.requests if req["method"] == "PUT" and "partNumber=" in req["path"]
    ]
    complete_reqs = [
        req
        for req in state.requests
        if req["method"] == "POST"
        and "uploadId=" in req["path"]
        and "uploads" not in req["path"]
    ]
    assert len(create_reqs) == 1
    assert [req["path"].split("partNumber=")[1][0] for req in part_reqs] == ["1", "2", "3"]
    assert len(complete_reqs) == 1
    assert all(
        req["headers"]["authorization"].startswith("AWS4-HMAC-SHA256 Credential=ACCESS_KEY_ID/")
        for req in state.requests
    )
    assert "SUPER_SECRET_KEY_VALUE" not in str(state.requests)

    chunks = list(store.get_stream(stored.uri, chunk_size=3))
    assert chunks == [b"abc", b"def", b"ghi", b"j"]
    assert b"".join(chunks) == data

    state.objects[key] = (b"X" * len(data), state.fixed_time)
    with pytest.raises(EvidenceCorruptError):
        list(store.get_stream(stored.uri, chunk_size=3))
    assert b"".join(store.iter_get(stored.uri, chunk_size=3, verify=False)) == b"X" * len(data)


def test_s3_loopback_put_stream_limit_and_upload_failure_abort(s3_loopback):
    endpoint, state = s3_loopback
    store = _s3_store(endpoint, part_size=4)

    with pytest.raises(EvidenceTooLargeError):
        store.put_stream("k", [b"abcd", b"efgh"], max_bytes=6)
    assert state.uploads == {}
    assert state.objects == {}

    state.fail_upload_part = True
    with pytest.raises(EvidenceStoreError):
        store.put_stream("k", [b"abcdefgh"])
    assert state.uploads == {}
    assert state.objects == {}
    abort_reqs = [
        req
        for req in state.requests
        if req["method"] == "DELETE" and "uploadId=" in req["path"]
    ]
    assert len(abort_reqs) == 1

    # 空流走单 PUT，不产生 multipart
    state.fail_upload_part = False
    before_posts = len([r for r in state.requests if r["method"] == "POST"])
    empty = store.put_stream("k", [])
    assert store.get(empty.uri) == b""
    assert len([r for r in state.requests if r["method"] == "POST"]) == before_posts


def test_s3_loopback_iter_get_missing_and_bad_chunk_size(s3_loopback):
    endpoint, _state = s3_loopback
    store = _s3_store(endpoint)
    missing_uri = _valid_s3_uri(b"never-uploaded")
    with pytest.raises(EvidenceNotFoundError):
        list(store.iter_get(missing_uri, chunk_size=4))
    stored = store.put("k", b"abc")
    with pytest.raises(EvidenceStoreError):
        list(store.iter_get(stored.uri, chunk_size=0))


# ---------------------------------------------------------------------------
# S3 桶生命周期（lifecycle）配置/解析/幂等（R-06 follow-up）
# ---------------------------------------------------------------------------

def test_s3_lifecycle_put_get_delete_roundtrip_with_transport(monkeypatch):
    _clear_s3_env(monkeypatch)
    state = {"xml": None, "calls": []}

    def transport(method, url, headers, body, timeout):
        state["calls"].append((method, url, dict(headers), body))
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        assert "lifecycle" in query
        if method == "PUT":
            assert parsed.path == "/evidence-bucket"
            assert url.endswith("?lifecycle=")
            assert headers["Content-Type"] == "application/xml"
            assert headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
            assert headers["Authorization"].startswith(
                "AWS4-HMAC-SHA256 Credential=ACCESS_KEY_ID/"
            )
            state["xml"] = body
            return 200, {}, b""
        if method == "GET":
            if state["xml"] is None:
                return 404, {}, b"<Error><Code>NoSuchLifecycleConfiguration</Code></Error>"
            return 200, {"content-type": "application/xml"}, state["xml"]
        if method == "DELETE":
            existed = state["xml"] is not None
            state["xml"] = None
            return (204 if existed else 404), {}, b""
        raise AssertionError(f"unexpected {method}")

    store = _s3_store("http://minio.local:9000", transport=transport)
    result = store.put_bucket_lifecycle()
    assert result["skipped"] is False
    assert result["request_sent"] is True
    assert result["rule"] == {
        "id": "ippbx-evidence-expire",
        "prefix": "evidence/",
        "status": "Enabled",
        "expiration_days": 90,
        "noncurrent_version_expiration_days": None,
        "abort_incomplete_multipart_upload_days": 7,
    }

    root = ET.fromstring(state["xml"])
    assert root.tag == "{http://s3.amazonaws.com/doc/2006-03-01/}LifecycleConfiguration"
    rule_el = next(iter(root))
    assert rule_el.tag.rsplit("}", 1)[-1] == "Rule"
    assert es._xml_child_text(rule_el, "ID") == "ippbx-evidence-expire"
    assert es._xml_child_text(rule_el, "Status") == "Enabled"
    filter_el = es._xml_child_element(rule_el, "Filter")
    assert es._xml_child_text(filter_el, "Prefix") == "evidence/"
    expiration_el = es._xml_child_element(rule_el, "Expiration")
    assert es._xml_child_text(expiration_el, "Days") == "90"
    assert es._xml_child_element(rule_el, "NoncurrentVersionExpiration") is None
    abort_el = es._xml_child_element(rule_el, "AbortIncompleteMultipartUpload")
    assert es._xml_child_text(abort_el, "DaysAfterInitiation") == "7"

    rules = store.get_bucket_lifecycle()
    assert rules == [result["rule"]]

    assert store.delete_bucket_lifecycle() is True
    assert store.get_bucket_lifecycle() is None
    assert store.delete_bucket_lifecycle() is False

    assert all(
        "SUPER_SECRET_KEY_VALUE" not in str(headers)
        for _method, _url, headers, _body in state["calls"]
    )


def test_s3_lifecycle_signature_includes_canonical_lifecycle_query(monkeypatch):
    _clear_s3_env(monkeypatch)
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(es, "_utcnow", lambda: fixed)
    store = _s3_store("http://minio.local:9000")
    body = es.build_bucket_lifecycle_xml(prefix="evidence", days=30)
    _target, _url, headers = store._build_signed_request(
        "PUT",
        "/evidence-bucket",
        query={"lifecycle": ""},
        body=body,
        content_type="application/xml",
    )
    assert es._canonical_query_string({"lifecycle": ""}) == "lifecycle="
    expected_auth = es._build_authorization(
        method="PUT",
        canonical_uri="/evidence-bucket",
        canonical_query="lifecycle=",
        headers={
            "host": store.netloc,
            "x-amz-content-sha256": hashlib.sha256(body).hexdigest(),
            "x-amz-date": "20260102T030405Z",
            "content-type": "application/xml",
        },
        payload_hash=hashlib.sha256(body).hexdigest(),
        access_key=store.access_key,
        secret_key="SUPER_SECRET_KEY_VALUE",
        region=store.region,
        amz_date="20260102T030405Z",
    )
    assert headers["Authorization"] == expected_auth


def test_s3_lifecycle_custom_rule_and_skip_when_days_nonpositive(monkeypatch):
    _clear_s3_env(monkeypatch)
    captured = []

    def transport(method, url, headers, body, timeout):
        captured.append((method, url, body))
        return 200, {}, b""

    store = _s3_store("http://minio.local:9000", transport=transport)
    for days in (0, -1):
        skipped = store.put_bucket_lifecycle(days=days)
        assert skipped["skipped"] is True
        assert skipped["request_sent"] is False
        assert skipped["rule"]["status"] == "Disabled"
        assert captured == []

    result = store.put_bucket_lifecycle(
        days=30,
        prefix="custom",
        noncurrent_days=15,
        abort_incomplete_days=5,
        rule_id="my-rule",
    )
    assert result["skipped"] is False
    assert result["rule"]["prefix"] == "custom/"
    assert store.prefix == "evidence"
    assert len(captured) == 1
    body = captured[0][2]
    root = ET.fromstring(body)
    rule_el = next(iter(root))
    assert es._xml_child_text(rule_el, "ID") == "my-rule"
    filter_el = es._xml_child_element(rule_el, "Filter")
    assert es._xml_child_text(filter_el, "Prefix") == "custom/"
    assert es._xml_child_text(es._xml_child_element(rule_el, "Expiration"), "Days") == "30"
    assert (
        es._xml_child_text(
            es._xml_child_element(rule_el, "NoncurrentVersionExpiration"),
            "NoncurrentDays",
        )
        == "15"
    )
    assert (
        es._xml_child_text(
            es._xml_child_element(rule_el, "AbortIncompleteMultipartUpload"),
            "DaysAfterInitiation",
        )
        == "5"
    )

    minimal = store.put_bucket_lifecycle(
        days=7, noncurrent_days=0, abort_incomplete_days=0
    )
    assert minimal["rule"]["noncurrent_version_expiration_days"] is None
    assert minimal["rule"]["abort_incomplete_multipart_upload_days"] is None
    minimal_root = ET.fromstring(captured[-1][2])
    minimal_rule = next(iter(minimal_root))
    assert es._xml_child_element(minimal_rule, "NoncurrentVersionExpiration") is None
    assert es._xml_child_element(minimal_rule, "AbortIncompleteMultipartUpload") is None


def test_s3_lifecycle_env_defaults_and_validation(monkeypatch):
    _clear_s3_env(monkeypatch)
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS", "45")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS", "30")
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS", "3")
    captured = []

    def transport(method, url, headers, body, timeout):
        captured.append(body)
        return 200, {}, b""

    store = _s3_store("http://minio.local:9000", transport=transport)
    result = store.put_bucket_lifecycle()
    assert result["rule"]["expiration_days"] == 45
    assert result["rule"]["noncurrent_version_expiration_days"] == 30
    assert result["rule"]["abort_incomplete_multipart_upload_days"] == 3
    assert len(captured) == 1

    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS", "bad")
    with pytest.raises(ConfigurationError):
        es.get_bucket_lifecycle_days()
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS", "-1")
    with pytest.raises(ConfigurationError):
        es.get_bucket_lifecycle_days()
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS", "bad")
    with pytest.raises(ConfigurationError):
        es.get_bucket_lifecycle_noncurrent_days()
    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS", "bad")
    with pytest.raises(ConfigurationError):
        es.get_bucket_lifecycle_abort_days()

    for bad_days in (True, "1.5", 3.5):
        with pytest.raises(EvidenceStoreError):
            es.get_bucket_lifecycle_days(bad_days)  # type: ignore[arg-type]
    with pytest.raises(EvidenceStoreError):
        es.get_bucket_lifecycle_noncurrent_days(-1)
    with pytest.raises(EvidenceStoreError):
        es.get_bucket_lifecycle_abort_days(-1)
    with pytest.raises(EvidenceStoreError):
        es.build_bucket_lifecycle_xml(days=0)
    with pytest.raises(EvidenceStoreError):
        es.build_bucket_lifecycle_xml(rule_id="bad id")
    with pytest.raises(EvidenceStoreError):
        es.normalize_lifecycle_prefix("../evil")
    with pytest.raises(EvidenceStoreError):
        store.put_bucket_lifecycle(rule_id="bad id")
    with pytest.raises(EvidenceStoreError):
        store.put_bucket_lifecycle(prefix="../evil")
    with pytest.raises(EvidenceStoreError):
        store.put_bucket_lifecycle(noncurrent_days=-1)


def test_s3_lifecycle_parse_xml_variants_and_errors():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<LifecycleConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        "<Rule><ID>legacy</ID><Prefix>old/</Prefix><Status>Enabled</Status>"
        "<Expiration><Days>10</Days></Expiration></Rule>"
        "<Rule><ID>modern</ID><Filter><And><Prefix>new/</Prefix></And></Filter>"
        "<Status>Disabled</Status><Expiration><Days>20</Days></Expiration>"
        "<NoncurrentVersionExpiration><NoncurrentDays>5</NoncurrentDays>"
        "</NoncurrentVersionExpiration>"
        "<AbortIncompleteMultipartUpload><DaysAfterInitiation>2</DaysAfterInitiation>"
        "</AbortIncompleteMultipartUpload></Rule>"
        "</LifecycleConfiguration>"
    ).encode("utf-8")
    rules = es.parse_bucket_lifecycle_xml(xml)
    assert rules == [
        {
            "id": "legacy",
            "prefix": "old/",
            "status": "Enabled",
            "expiration_days": 10,
            "noncurrent_version_expiration_days": None,
            "abort_incomplete_multipart_upload_days": None,
        },
        {
            "id": "modern",
            "prefix": "new/",
            "status": "Disabled",
            "expiration_days": 20,
            "noncurrent_version_expiration_days": 5,
            "abort_incomplete_multipart_upload_days": 2,
        },
    ]
    empty = (
        b'<LifecycleConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"/>'
    )
    assert es.parse_bucket_lifecycle_xml(empty) == []
    with pytest.raises(EvidenceStoreError):
        es.parse_bucket_lifecycle_xml(b"not-xml")
    with pytest.raises(EvidenceStoreError):
        es.parse_bucket_lifecycle_xml(b"<OtherRoot/>")
    with pytest.raises(EvidenceStoreError):
        es.parse_bucket_lifecycle_xml(
            b"<LifecycleConfiguration><Rule><Expiration><Days>abc</Days>"
            b"</Expiration></Rule></LifecycleConfiguration>"
        )


def test_s3_lifecycle_http_errors_are_typed_and_redacted(monkeypatch):
    _clear_s3_env(monkeypatch)

    def status(code):
        return lambda *args, **kwargs: (code, {}, b"<Error/>")

    for action in ("put", "get", "delete"):
        store = _s3_store("http://minio.local:9000", transport=status(500))
        with pytest.raises(EvidenceStoreError) as excinfo:
            if action == "put":
                store.put_bucket_lifecycle(days=30)
            elif action == "get":
                store.get_bucket_lifecycle()
            else:
                store.delete_bucket_lifecycle()
        assert "500" in str(excinfo.value)
        assert "SUPER_SECRET_KEY_VALUE" not in str(excinfo.value)

    store_400 = _s3_store("http://minio.local:9000", transport=status(400))
    with pytest.raises(EvidenceStoreError):
        store_400.put_bucket_lifecycle(days=30)
    store_404 = _s3_store("http://minio.local:9000", transport=status(404))
    assert store_404.get_bucket_lifecycle() is None
    assert store_404.delete_bucket_lifecycle() is False


# ---------------------------------------------------------------------------
# 真实 MinIO 联调回归：Content-MD5、桶创建、DELETE 幂等语义
# ---------------------------------------------------------------------------

def test_s3_lifecycle_put_includes_signed_content_md5(monkeypatch):
    import base64

    _clear_s3_env(monkeypatch)
    captured = {}

    def transport(method, url, headers, body, timeout):
        captured.update(method=method, url=url, headers=dict(headers), body=body)
        return 200, {}, b""

    store = _s3_store("http://minio.local:9000", transport=transport)
    store.put_bucket_lifecycle(days=30, noncurrent_days=0, abort_incomplete_days=0)
    expected_md5 = base64.b64encode(hashlib.md5(captured["body"]).digest()).decode("ascii")
    assert captured["method"] == "PUT"
    assert captured["headers"]["Content-MD5"] == expected_md5
    auth = captured["headers"]["Authorization"]
    signed = auth.split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
    assert signed == sorted(signed)
    assert "content-md5" in signed

    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(es, "_utcnow", lambda: fixed)
    body = es.build_bucket_lifecycle_xml(prefix="evidence", days=30)
    body_md5 = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
    _target, _url, headers = store._build_signed_request(
        "PUT",
        "/evidence-bucket",
        query={"lifecycle": ""},
        body=body,
        content_type="application/xml",
        content_md5=True,
    )
    expected_auth = es._build_authorization(
        method="PUT",
        canonical_uri="/evidence-bucket",
        canonical_query="lifecycle=",
        headers={
            "host": store.netloc,
            "x-amz-content-sha256": hashlib.sha256(body).hexdigest(),
            "x-amz-date": "20260102T030405Z",
            "content-md5": body_md5,
            "content-type": "application/xml",
        },
        payload_hash=hashlib.sha256(body).hexdigest(),
        access_key=store.access_key,
        secret_key="SUPER_SECRET_KEY_VALUE",
        region=store.region,
        amz_date="20260102T030405Z",
    )
    assert headers["Content-MD5"] == body_md5
    assert headers["Authorization"] == expected_auth


def test_s3_ensure_bucket_head_put_idempotent_and_region(monkeypatch):
    _clear_s3_env(monkeypatch)
    state = {"exists": False, "calls": []}

    def transport(method, url, headers, body, timeout):
        state["calls"].append((method, urlsplit(url).path, body, dict(headers)))
        if method == "HEAD":
            return (200 if state["exists"] else 404), {}, b""
        if method == "PUT":
            state["exists"] = True
            return 200, {}, b""
        raise AssertionError(f"unexpected {method}")

    store = _s3_store("http://minio.local:9000", transport=transport)
    assert store.bucket_exists() is False
    assert store.ensure_bucket() is True
    assert store.ensure_bucket() is False
    assert store.bucket_exists() is True
    methods = [call[0] for call in state["calls"]]
    assert methods == ["HEAD", "HEAD", "PUT", "HEAD", "HEAD"]
    assert all(call[1] == "/evidence-bucket" for call in state["calls"])
    put_headers = state["calls"][2][3]
    assert "SUPER_SECRET_KEY_VALUE" not in str(put_headers)

    region_calls = []

    def region_transport(method, url, headers, body, timeout):
        region_calls.append((method, body, headers))
        if method == "HEAD":
            return 404, {}, b""
        return 200, {}, b""

    regional = _s3_store(
        "http://minio.local:9000", region="cn-north-1", transport=region_transport
    )
    assert regional.create_bucket() is True
    put_body = region_calls[1][1]
    root = ET.fromstring(put_body)
    assert root.tag == "{http://s3.amazonaws.com/doc/2006-03-01/}CreateBucketConfiguration"
    assert es._xml_child_text(root, "LocationConstraint") == "cn-north-1"
    assert region_calls[1][2]["Content-Type"] == "application/xml"

    race_state = {"head_calls": 0}

    def race_transport(method, url, headers, body, timeout):
        if method == "HEAD":
            race_state["head_calls"] += 1
            return (404 if race_state["head_calls"] == 1 else 200), {}, b""
        return 409, {}, b"<Error><Code>BucketAlreadyOwnedByYou</Code></Error>"

    racer = _s3_store("http://minio.local:9000", transport=race_transport)
    assert racer.create_bucket() is False

    def head_error(method, url, headers, body, timeout):
        return 403, {}, b"<Error/>"

    failing = _s3_store("http://minio.local:9000", transport=head_error)
    with pytest.raises(EvidenceStoreError) as excinfo:
        failing.ensure_bucket()
    assert "403" in str(excinfo.value)
    assert "SUPER_SECRET_KEY_VALUE" not in str(excinfo.value)


def test_s3_delete_lifecycle_uses_get_to_report_existed_on_minio_204(monkeypatch):
    _clear_s3_env(monkeypatch)
    calls = []
    lifecycle = {"xml": None}

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        assert "lifecycle" in query
        if method == "GET":
            if lifecycle["xml"] is None:
                return 404, {}, b"<Error><Code>NoSuchLifecycleConfiguration</Code></Error>"
            return 200, {}, lifecycle["xml"]
        if method == "DELETE":
            lifecycle["xml"] = None
            # MinIO 对无规则桶也返回 204
            return 204, {}, b""
        raise AssertionError(f"unexpected {method}")

    store = _s3_store("http://minio.local:9000", transport=transport)
    assert store.delete_bucket_lifecycle() is False
    assert calls == ["GET", "DELETE"]

    calls.clear()
    lifecycle["xml"] = (
        '<LifecycleConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        "<Rule><ID>r</ID><Status>Enabled</Status>"
        "<Filter><Prefix>evidence/</Prefix></Filter>"
        "<Expiration><Days>30</Days></Expiration></Rule>"
        "</LifecycleConfiguration>"
    ).encode("utf-8")
    assert store.delete_bucket_lifecycle() is True
    assert calls == ["GET", "DELETE"]
