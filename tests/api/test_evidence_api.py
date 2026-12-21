"""证据内容读取 API 单元测试（R-06，直接调用路由函数，无数据库/网络）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.api import evidence_api
from app.api.deps import get_repos
from app.security.deps import get_current_user
from app.services.evidence_store import (
    ConfigurationError,
    EvidenceCorruptError,
    EvidenceNotFoundError,
    EvidenceStoreError,
    InMemoryEvidenceStore,
    LocalEvidenceStore,
    S3EvidenceStore,
    payload_digest,
    serialize_payload,
)

pytestmark = pytest.mark.unit


def _repos_with(evidence):
    repos = MagicMock()
    repos.result_evidence.get = AsyncMock(return_value=evidence)
    return repos


def _evidence(**kwargs):
    base = dict(
        id=1,
        storage="inline",
        uri=None,
        sha256=None,
        digest=None,
        payload=None,
        mime_type=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_router_exposes_expected_path():
    paths = {getattr(route, "path", None) for route in evidence_api.router.routes}
    assert "/api/evidence/{evidence_id}/content" in paths
    assert "/api/evidence/{evidence_id}/url" in paths
    assert "/api/evidence/upload" in paths


async def test_get_content_inline_returns_bytes_and_etag():
    payload = {"signal": "200", "msg": "中文"}
    data = serialize_payload(payload)
    sha = payload_digest(data)
    evidence = _evidence(payload=payload, sha256=sha, mime_type="application/json")

    resp = await evidence_api.get_evidence_content(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=InMemoryEvidenceStore(),
    )

    assert resp.body == data
    assert resp.media_type == "application/json"
    assert resp.headers["content-length"] == str(len(data))
    assert resp.headers["etag"] == f'"{sha}"'
    assert resp.headers["x-evidence-verified"] == "true"


async def test_get_content_legacy_inline_without_metadata_returns_bytes_unverified():
    payload = {"legacy": True}
    evidence = _evidence(payload=payload, storage=None, sha256=None)

    resp = await evidence_api.get_evidence_content(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=InMemoryEvidenceStore(),
    )

    assert json.loads(resp.body) == payload
    assert resp.headers["x-evidence-verified"] == "false"


async def test_get_content_local_store_roundtrip():
    store = InMemoryEvidenceStore()
    payload = {"large": "x" * 100}
    data = serialize_payload(payload)
    stored = store.put("k", data, mime_type="application/json")
    evidence = _evidence(
        storage="local",
        uri=stored.uri,
        sha256=stored.sha256,
        payload=None,
        mime_type="application/json",
    )

    resp = await evidence_api.get_evidence_content(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=store,
    )

    assert resp.body == data
    assert resp.headers["etag"] == f'"{stored.sha256}"'
    assert resp.headers["x-evidence-verified"] == "true"


async def test_get_content_missing_row_returns_404():
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=99,
            repos=_repos_with(None),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 404
    assert "Evidence not found" in exc.value.detail


async def test_get_content_missing_local_object_returns_404():
    evidence = _evidence(
        storage="local",
        uri="ab/" + "ab" + "0" * 62,
        sha256="ab" + "0" * 62,
        payload=None,
    )
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 404
    assert "Evidence content not found" in exc.value.detail


async def test_get_content_sha_mismatch_returns_409():
    payload = {"a": 1}
    evidence = _evidence(payload=payload, sha256="0" * 64)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 409
    assert "integrity" in exc.value.detail.lower()


async def test_get_content_corrupt_local_object_returns_409():
    store = InMemoryEvidenceStore()
    stored = store.put("k", b'{"a":1}')
    store._objects[stored.uri] = b"tampered"
    evidence = _evidence(
        storage="local",
        uri=stored.uri,
        sha256=stored.sha256,
        payload=None,
    )
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 409


async def test_get_content_missing_inline_payload_returns_409():
    evidence = _evidence(storage="inline", payload=None, sha256=None)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 409


async def test_get_content_store_unavailable_returns_503(monkeypatch):
    payload = {"a": 1}
    evidence = _evidence(payload=payload, sha256=payload_digest(serialize_payload(payload)))
    repos = _repos_with(evidence)

    def boom(*args, **kwargs):
        raise ConfigurationError("S3EvidenceStore 尚未实现")

    monkeypatch.setattr(evidence_api, "read_content", boom)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=repos,
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 503


async def test_get_content_store_read_error_returns_503(monkeypatch):
    evidence = _evidence(payload={"a": 1}, sha256="0" * 64)
    repos = _repos_with(evidence)

    def boom(*args, **kwargs):
        raise evidence_api.EvidenceStoreError("disk io")

    monkeypatch.setattr(evidence_api, "read_content", boom)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=repos,
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 503


async def test_get_content_not_found_error_class_direct(monkeypatch):
    evidence = _evidence(payload={"a": 1}, sha256="0" * 64)
    repos = _repos_with(evidence)

    def boom(*args, **kwargs):
        raise EvidenceNotFoundError("gone")

    monkeypatch.setattr(evidence_api, "read_content", boom)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=repos,
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 404


async def test_get_content_corrupt_error_class_direct(monkeypatch):
    evidence = _evidence(payload={"a": 1}, sha256="0" * 64)
    repos = _repos_with(evidence)

    def boom(*args, **kwargs):
        raise EvidenceCorruptError("bad")

    monkeypatch.setattr(evidence_api, "read_content", boom)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=repos,
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 409


# ---------------------------------------------------------------------------
# GET /api/evidence/{evidence_id}/url（预签名 URL）
# ---------------------------------------------------------------------------

def _s3_evidence(data: bytes = b"hello", **overrides):
    digest = payload_digest(data)
    base = dict(
        id=1,
        storage="s3",
        uri=f"s3://evidence-bucket/evidence/{digest[:2]}/{digest}",
        sha256=digest,
        digest=digest,
        payload=None,
        mime_type="application/json",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _s3_store_for_api(*, transport=None, **overrides):
    kwargs = dict(
        endpoint="http://minio.local:9000",
        bucket="evidence-bucket",
        access_key="AKIA_TEST_ACCESS",
        secret_key="SECRET_MUST_NOT_LEAK",
        region="us-east-1",
        prefix="evidence",
        presign_ttl=300,
        transport=transport,
    )
    kwargs.update(overrides)
    return S3EvidenceStore(**kwargs)


async def test_get_evidence_url_s3_returns_presigned_metadata_without_secret_leak():
    evidence = _s3_evidence()
    store = _s3_store_for_api(transport=lambda *args, **kwargs: (200, {}, b""))

    result = await evidence_api.get_evidence_url(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=store,
    )

    assert set(result) == {"url", "expires_at", "storage", "sha256"}
    assert result["storage"] == "s3"
    assert result["sha256"] == evidence.sha256
    parsed = urlsplit(result["url"])
    assert parsed.scheme == "http"
    assert parsed.netloc == "minio.local:9000"
    assert parsed.path.endswith(evidence.uri.split("s3://evidence-bucket", 1)[1])
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    assert query["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert query["X-Amz-Credential"].startswith("AKIA_TEST_ACCESS/")
    assert query["X-Amz-Expires"] == "300"
    assert len(query["X-Amz-Signature"]) == 64
    expires_at = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00"))
    delta = (expires_at - datetime.now(timezone.utc)).total_seconds()
    assert 250 <= delta <= 310
    assert "SECRET_MUST_NOT_LEAK" not in json.dumps(result)
    assert "SECRET_MUST_NOT_LEAK" not in result["url"]


async def test_get_evidence_url_custom_expires_flows_to_url_and_expires_at():
    evidence = _s3_evidence()
    store = _s3_store_for_api(transport=lambda *args, **kwargs: (200, {}, b""))

    result = await evidence_api.get_evidence_url(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=store,
        expires=60,
    )

    query = parse_qs(urlsplit(result["url"]).query)
    assert query["X-Amz-Expires"] == ["60"]
    expires_at = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00"))
    delta = (expires_at - datetime.now(timezone.utc)).total_seconds()
    assert 10 <= delta <= 70


@pytest.mark.parametrize("storage", ["local", "inline", "db_inline"])
async def test_get_evidence_url_non_s3_returns_409(storage):
    evidence = _s3_evidence(storage=storage)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 409
    assert "s3" in exc.value.detail


async def test_get_evidence_url_missing_row_returns_404():
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=99,
            repos=_repos_with(None),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 404
    assert "Evidence not found" in exc.value.detail


async def test_get_evidence_url_missing_uri_returns_409():
    evidence = _s3_evidence(uri=None)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 409
    assert "URI" in exc.value.detail


@pytest.mark.parametrize("expires", [0, -5, 604801, True])
async def test_get_evidence_url_invalid_expires_returns_400(expires):
    evidence = _s3_evidence()
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=_s3_store_for_api(transport=lambda *a, **k: (200, {}, b"")),
            expires=expires,
        )
    assert exc.value.status_code == 400


async def test_get_evidence_url_missing_object_returns_404():
    evidence = _s3_evidence()
    store = _s3_store_for_api(transport=lambda *args, **kwargs: (404, {}, b""))

    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 404
    assert "Evidence content not found" in exc.value.detail


async def test_get_evidence_url_store_network_error_returns_503_without_secret():
    evidence = _s3_evidence()

    def boom(*args, **kwargs):
        raise ConnectionRefusedError("refused")

    store = _s3_store_for_api(transport=boom)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 503
    assert "SECRET_MUST_NOT_LEAK" not in str(exc.value.detail)


class _UrlStore:
    storage_name = "s3"

    def __init__(self, *, exists=True, url="http://example.invalid/presigned", exists_error=None, presign_error=None):
        self.presign_ttl = 300
        self._exists = exists
        self._url = url
        self._exists_error = exists_error
        self._presign_error = presign_error
        self.presign_calls = []

    def exists(self, uri):
        if self._exists_error:
            raise self._exists_error
        return self._exists

    def presigned_get_url(self, uri, expires=None):
        self.presign_calls.append((uri, expires))
        if self._presign_error:
            raise self._presign_error
        return self._url


async def test_get_evidence_url_store_without_presign_returns_409():
    evidence = _s3_evidence()
    store = _UrlStore(url=None)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 409
    assert "presigned" in exc.value.detail.lower()


@pytest.mark.parametrize(
    "error",
    [ConfigurationError("missing config"), EvidenceStoreError("io error")],
)
async def test_get_evidence_url_store_errors_return_503(error):
    evidence = _s3_evidence()
    store = _UrlStore(exists_error=error)
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 503

    store2 = _UrlStore(presign_error=error)
    with pytest.raises(HTTPException) as exc2:
        await evidence_api.get_evidence_url(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store2,
        )
    assert exc2.value.status_code == 503


async def test_get_evidence_url_uses_store_ttl_and_sha_fallback():
    evidence = _s3_evidence(sha256=None)
    store = _UrlStore()
    result = await evidence_api.get_evidence_url(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=store,
    )
    assert result["sha256"] == evidence.uri.rsplit("/", 1)[-1]
    assert store.presign_calls == [(evidence.uri, 300)]


# ---------------------------------------------------------------------------
# 大对象流式下载 / 流式上传（R-06 follow-up）
# ---------------------------------------------------------------------------

async def test_get_content_large_local_uses_streaming_response(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    data = b"x" * (evidence_api.STREAM_THRESHOLD_BYTES + 100)
    stored = store.put_stream("k", [data[:4096], data[4096:]], mime_type="application/octet-stream")
    evidence = _evidence(
        storage="local",
        uri=stored.uri,
        sha256=stored.sha256,
        digest=stored.sha256,
        size_bytes=stored.size_bytes,
        payload=None,
        mime_type="application/octet-stream",
    )

    resp = await evidence_api.get_evidence_content(
        evidence_id=1,
        repos=_repos_with(evidence),
        store=store,
    )

    assert isinstance(resp, StreamingResponse)
    assert resp.media_type == "application/octet-stream"
    assert resp.headers["etag"] == f'"{stored.sha256}"'
    assert resp.headers["x-evidence-verified"] == "true"
    assert resp.headers["content-length"] == str(len(data))
    chunks = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk)
    assert b"".join(chunks) == data


async def test_get_content_large_stream_metadata_mismatch_returns_409(tmp_path):
    store = LocalEvidenceStore(tmp_path)
    stored = store.put_stream("k", [b"x" * (evidence_api.STREAM_THRESHOLD_BYTES + 1)])
    evidence = _evidence(
        storage="local",
        uri=stored.uri,
        sha256="0" * 64,
        digest="0" * 64,
        size_bytes=stored.size_bytes,
        payload=None,
    )
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_content(
            evidence_id=1,
            repos=_repos_with(evidence),
            store=store,
        )
    assert exc.value.status_code == 409


def _upload_app(monkeypatch, repos, store):
    monkeypatch.setattr("app.security.auth.is_auth_enabled", lambda: False)
    app = FastAPI()
    app.include_router(evidence_api.router)
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[evidence_api.get_evidence_store] = lambda: store
    app.dependency_overrides[get_current_user] = lambda: {"sub": "anonymous"}
    return app


def _upload_repos(calls):
    repos = MagicMock()

    async def fake_record_stored(**kwargs):
        calls.append(kwargs)
        stored = kwargs["stored"]
        return SimpleNamespace(
            id=7,
            execution_id=kwargs["execution_id"],
            test_case_id=kwargs["test_case_id"],
            assertion_id=kwargs["assertion_id"],
            assertion_type=kwargs["assertion_type"],
            status=kwargs["status"],
            source=kwargs["source"],
            step_index=kwargs["step_index"],
            result_id=kwargs["result_id"],
            storage=kwargs["storage"],
            uri=stored.uri,
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
            mime_type=kwargs["mime_type"],
        )

    repos.result_evidence.record_stored = AsyncMock(side_effect=fake_record_stored)
    return repos


def test_upload_endpoint_streams_raw_body_and_records_metadata(tmp_path, monkeypatch):
    store = LocalEvidenceStore(tmp_path / "evidence")
    calls = []
    repos = _upload_repos(calls)
    client = TestClient(_upload_app(monkeypatch, repos, store))
    payload = b"raw-evidence-bytes"

    resp = client.post(
        "/api/evidence/upload",
        params={
            "execution_id": 11,
            "test_case_id": 22,
            "assertion_id": "web_check",
            "assertion_type": "web",
            "status": "pass",
            "source": "uploader",
            "step_index": 3,
            "result_id": 4,
            "mime_type": "image/png",
            "storage": "local",
        },
        content=payload,
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["evidence_id"] == 7
    assert body["storage"] == "local"
    assert body["mime_type"] == "image/png"
    assert body["size_bytes"] == len(payload)
    assert body["uri"] == calls[0]["stored"].uri
    assert body["sha256"] == payload_digest(payload)
    assert store.get(body["uri"]) == payload
    assert calls[0]["storage"] == "local"
    assert calls[0]["execution_id"] == 11
    assert calls[0]["test_case_id"] == 22
    assert calls[0]["step_index"] == 3
    assert calls[0]["result_id"] == 4
    assert calls[0]["source"] == "uploader"


def test_upload_endpoint_rejects_oversized_body_with_413(tmp_path, monkeypatch):
    store = LocalEvidenceStore(tmp_path / "evidence")
    calls = []
    repos = _upload_repos(calls)
    monkeypatch.setenv("IPPBX_EVIDENCE_MAX_UPLOAD_BYTES", "5")
    client = TestClient(_upload_app(monkeypatch, repos, store))

    resp = client.post(
        "/api/evidence/upload",
        params={
            "execution_id": 1,
            "test_case_id": 2,
            "assertion_id": "a",
            "assertion_type": "web",
            "status": "pass",
        },
        content=b"0123456789",
    )

    assert resp.status_code == 413
    assert calls == []
    assert not [p for p in (tmp_path / "evidence").rglob("*") if p.is_file()]


def test_upload_endpoint_validates_storage(tmp_path, monkeypatch):
    store = LocalEvidenceStore(tmp_path / "evidence")
    calls = []
    repos = _upload_repos(calls)
    client = TestClient(_upload_app(monkeypatch, repos, store))
    base_params = {
        "execution_id": 1,
        "test_case_id": 2,
        "assertion_id": "a",
        "assertion_type": "web",
        "status": "pass",
    }
    assert (
        client.post(
            "/api/evidence/upload", params={**base_params, "storage": "inline"}, content=b"x"
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/evidence/upload", params={**base_params, "storage": "s3"}, content=b"x"
        ).status_code
        == 400
    )


async def test_upload_endpoint_stream_error_cleans_tmp(tmp_path):
    store = LocalEvidenceStore(tmp_path / "evidence")
    calls = []
    repos = _upload_repos(calls)

    class _BrokenRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            yield b"partial"
            raise RuntimeError("client disconnected")

    with pytest.raises(HTTPException) as exc:
        await evidence_api.upload_evidence_content(
            request=_BrokenRequest(),
            execution_id=1,
            test_case_id=2,
            assertion_id="a",
            assertion_type="web",
            status="pass",
            source=None,
            step_index=None,
            result_id=None,
            mime_type="application/octet-stream",
            storage="local",
            repos=repos,
            store=store,
            _current={"sub": "anonymous"},
        )
    assert exc.value.status_code == 400
    assert calls == []
    assert not [p for p in (tmp_path / "evidence").rglob("*") if p.is_file()]


def test_upload_route_hidden_from_openapi_and_requires_evidence_write_scope():
    app = FastAPI()
    app.include_router(evidence_api.router)
    assert "/api/evidence/upload" not in app.openapi()["paths"]
    route = next(
        route
        for route in evidence_api.router.routes
        if getattr(route, "path", None) == "/api/evidence/upload"
    )
    scopes = [
        getattr(dep.call, "required_scope", None) for dep in route.dependant.dependencies
    ]
    assert "evidence:write" in scopes
