"""证据资产（evidence_assets）列表/内容 API 单元测试（直接调用路由函数）。"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from app.api import evidence_api
from app.services.evidence_store import (
    ConfigurationError,
    EvidenceStoreError,
    InMemoryEvidenceStore,
)

pytestmark = pytest.mark.unit


def _repos_with(asset_repo):
    repos = MagicMock()
    repos.evidence_asset = asset_repo
    return repos


def _asset_repo(get_result=None, list_result=None, list_side_effect=None):
    repo = SimpleNamespace()
    repo.get = AsyncMock(return_value=get_result)
    if list_side_effect is not None:
        repo.list_by_execution = AsyncMock(side_effect=list_side_effect)
    else:
        repo.list_by_execution = AsyncMock(return_value=list_result or [])
    return repo


def _asset(**kwargs):
    base = dict(
        id=1,
        execution_id=10,
        result_id=None,
        test_case_id=20,
        kind="screenshot",
        storage="local",
        uri=None,
        sha256=None,
        size_bytes=None,
        mime_type="image/png",
        original_path=None,
        created_at=None,
        updated_at=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_router_exposes_asset_routes_hidden_from_openapi():
    routes = {
        getattr(route, "path", None): route for route in evidence_api.router.routes
    }
    assert "/api/evidence/assets/{execution_id}" in routes
    assert "/api/evidence/assets/{asset_id}/content" in routes
    assert routes["/api/evidence/assets/{execution_id}"].include_in_schema is False
    assert routes["/api/evidence/assets/{asset_id}/content"].include_in_schema is False
    # 既有端点保持存在且契约不变
    assert "/api/evidence/{evidence_id}/content" in routes
    assert "/api/evidence/{evidence_id}/url" in routes
    assert "/api/evidence/upload" in routes


async def test_list_assets_returns_success_data_and_total():
    row = _asset()
    repo = _asset_repo(list_result=[row])
    resp = await evidence_api.list_evidence_assets(
        execution_id=10,
        kind=None,
        limit=200,
        repos=_repos_with(repo),
    )
    assert isinstance(resp, JSONResponse)
    body = json.loads(resp.body)
    assert body["success"] is True
    assert body["data"]["execution_id"] == 10
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["id"] == 1
    assert body["data"]["items"][0]["kind"] == "screenshot"
    repo.list_by_execution.assert_awaited_once_with(10, kind=None, limit=200)


async def test_list_assets_passes_kind_filter_and_maps_invalid_kind_to_400():
    repo = _asset_repo(list_result=[])
    await evidence_api.list_evidence_assets(
        execution_id=10, kind="pcap", limit=5, repos=_repos_with(repo)
    )
    repo.list_by_execution.assert_awaited_once_with(10, kind="pcap", limit=5)

    bad = _asset_repo(list_side_effect=ValueError("不支持的证据资产类型: 'bad'"))
    with pytest.raises(HTTPException) as exc:
        await evidence_api.list_evidence_assets(
            execution_id=10, kind="bad", limit=5, repos=_repos_with(bad)
        )
    assert exc.value.status_code == 400


async def test_asset_content_small_returns_bytes_and_headers():
    store = InMemoryEvidenceStore()
    data = b"\x89PNGsmall"
    stored = store.put("k", data, mime_type="image/png")
    asset = _asset(
        uri=stored.uri,
        sha256=stored.sha256,
        size_bytes=len(data),
        mime_type="image/png",
    )
    resp = await evidence_api.get_evidence_asset_content(
        asset_id=1,
        repos=_repos_with(_asset_repo(get_result=asset)),
        store=store,
    )
    assert resp.body == data
    assert resp.media_type == "image/png"
    assert resp.headers["etag"] == f'"{stored.sha256}"'
    assert resp.headers["x-evidence-verified"] == "true"
    assert resp.headers["content-length"] == str(len(data))


async def test_asset_content_large_streams_chunks():
    store = InMemoryEvidenceStore()
    data = b"x" * (evidence_api.STREAM_THRESHOLD_BYTES + 128)
    stored = store.put("k", data, mime_type="application/octet-stream")
    asset = _asset(
        kind="pcap",
        uri=stored.uri,
        sha256=stored.sha256,
        size_bytes=len(data),
        mime_type="application/vnd.tcpdump.pcap",
    )
    resp = await evidence_api.get_evidence_asset_content(
        asset_id=2,
        repos=_repos_with(_asset_repo(get_result=asset)),
        store=store,
    )
    assert isinstance(resp, StreamingResponse)
    assert resp.media_type == "application/vnd.tcpdump.pcap"
    assert resp.headers["content-length"] == str(len(data))
    assert resp.headers["etag"] == f'"{stored.sha256}"'
    assert resp.headers["x-evidence-verified"] == "true"
    chunks = [chunk async for chunk in resp.body_iterator]
    assert b"".join(chunks) == data
    assert len(chunks) >= 2


async def test_asset_content_404_when_row_missing():
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_asset_content(
            asset_id=99,
            repos=_repos_with(_asset_repo(get_result=None)),
            store=InMemoryEvidenceStore(),
        )
    assert exc.value.status_code == 404


async def test_asset_content_409_metadata_checks():
    store = InMemoryEvidenceStore()
    cases = [
        _asset(storage="inline", uri="ab/" + "a" * 62, sha256="a" * 64),
        _asset(storage=None, uri="ab/" + "a" * 62, sha256="a" * 64),
        _asset(storage="local", uri=None, sha256="a" * 64),
        _asset(storage="local", uri="ab/" + "a" * 62, sha256="nothex"),
        _asset(storage="local", uri="ab/" + "b" * 62, sha256="a" * 64),
    ]
    for asset in cases:
        with pytest.raises(HTTPException) as exc:
            await evidence_api.get_evidence_asset_content(
                asset_id=1,
                repos=_repos_with(_asset_repo(get_result=asset)),
                store=store,
            )
        assert exc.value.status_code == 409


async def test_asset_content_404_when_object_missing_for_small_and_large():
    store = InMemoryEvidenceStore()
    missing_sha = "a" * 64
    uri = f"aa/{missing_sha}"
    for size in (10, evidence_api.STREAM_THRESHOLD_BYTES + 1):
        asset = _asset(uri=uri, sha256=missing_sha, size_bytes=size)
        with pytest.raises(HTTPException) as exc:
            await evidence_api.get_evidence_asset_content(
                asset_id=1,
                repos=_repos_with(_asset_repo(get_result=asset)),
                store=store,
            )
        assert exc.value.status_code == 404


async def test_asset_content_409_when_content_corrupt():
    store = InMemoryEvidenceStore()
    data = b"corrupt-me"
    stored = store.put("k", data, mime_type="image/png")
    store._objects[stored.uri] = b"tampered"
    large_store = InMemoryEvidenceStore()
    large_data = b"y" * (evidence_api.STREAM_THRESHOLD_BYTES + 1)
    large_stored = large_store.put("k", large_data)
    large_store._objects[large_stored.uri] = b"tampered"

    small_asset = _asset(uri=stored.uri, sha256=stored.sha256, size_bytes=len(data))
    with pytest.raises(HTTPException) as exc:
        await evidence_api.get_evidence_asset_content(
            asset_id=1,
            repos=_repos_with(_asset_repo(get_result=small_asset)),
            store=store,
        )
    assert exc.value.status_code == 409

    large_asset = _asset(
        uri=large_stored.uri,
        sha256=large_stored.sha256,
        size_bytes=len(large_data),
    )
    resp = await evidence_api.get_evidence_asset_content(
        asset_id=2,
        repos=_repos_with(_asset_repo(get_result=large_asset)),
        store=large_store,
    )
    # 流式路径摘要校验在流结束时执行，篡改在消费流时暴露。
    with pytest.raises(Exception):
        [chunk async for chunk in resp.body_iterator]


class _BrokenStore:
    storage_name = "local"

    def __init__(self, exc):
        self.exc = exc

    def exists(self, uri):
        raise self.exc

    def get(self, uri):
        raise self.exc


async def test_asset_content_503_when_store_unavailable():
    sha = "a" * 64
    uri = f"aa/{sha}"
    for exc in (ConfigurationError("s3 down"), EvidenceStoreError("boom")):
        for size in (10, evidence_api.STREAM_THRESHOLD_BYTES + 1):
            asset = _asset(uri=uri, sha256=sha, size_bytes=size)
            with pytest.raises(HTTPException) as err:
                await evidence_api.get_evidence_asset_content(
                    asset_id=1,
                    repos=_repos_with(_asset_repo(get_result=asset)),
                    store=_BrokenStore(exc),
                )
            assert err.value.status_code == 503


async def test_asset_content_uses_existing_content_helpers(monkeypatch):
    """小对象 ETag 来自校验后的内容摘要。"""
    store = InMemoryEvidenceStore()
    data = b"abc"
    stored = store.put("k", data, mime_type="image/png")
    asset = _asset(uri=stored.uri, sha256=stored.sha256, size_bytes=len(data))
    resp = await evidence_api.get_evidence_asset_content(
        asset_id=1,
        repos=_repos_with(_asset_repo(get_result=asset)),
        store=store,
    )
    assert resp.headers["etag"] == f'"{hashlib.sha256(data).hexdigest()}"'
