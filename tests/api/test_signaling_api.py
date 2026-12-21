"""FA03：信令 PCAP 下载 API 契约测试。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import signaling_api
from app.api.exceptions import register_exception_handlers
from app.capabilities.signaling_trace_plugin import SignalingTracePlugin
from app.core.errors import DependencyUnavailableError, ExternalServiceError
from app.main import AuthMiddleware, app
from app.security import auth

pytestmark = pytest.mark.unit

PCAP_BYTES = bytes.fromhex(
    "d4c3b2a1"  # little-endian microsecond PCAP magic
    "0200"  # major version
    "0400"  # minor version
    "00000000"  # timezone
    "00000000"  # timestamp accuracy
    "ffff0000"  # snaplen
    "01000000"  # Ethernet link type
)
AUTH_HEADERS = {"Authorization": "Bearer test-token"}


class _FakeSignalingTracePlugin:
    def __init__(self, *, content=PCAP_BYTES, error=None):
        self.content = content
        self.error = error
        self.calls = []

    async def execute(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if self.error is not None:
            raise self.error
        return self.content


@pytest.fixture
def client(monkeypatch):
    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.include_router(signaling_api.router)
    test_app.add_middleware(AuthMiddleware)
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(auth, "decode_token", lambda token: {"sub": "tester"})

    with TestClient(test_app, raise_server_exceptions=False) as test_client:
        yield test_client
    test_client.app.dependency_overrides.clear()


@pytest.fixture
def use_plugin(client):
    def install(plugin):
        client.app.dependency_overrides[signaling_api.get_signaling_trace_plugin] = lambda: plugin
        return plugin

    return install


def test_pcap_download_route_is_registered_with_existing_auth_middleware():
    assert "/api/signaling/pcap/{filename}" in app.openapi()["paths"]
    assert any(middleware.cls is AuthMiddleware for middleware in app.user_middleware)


def test_download_returns_raw_pcap_bytes_and_attachment(client, use_plugin):
    plugin = use_plugin(_FakeSignalingTracePlugin())

    response = client.get("/api/signaling/pcap/capture.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.tcpdump.pcap"
    assert response.headers["content-disposition"] == 'attachment; filename="capture.pcap"'
    assert response.content == PCAP_BYTES
    assert plugin.calls == [("export_pcap", {"source_file": "capture.pcap"})]


def test_new_plugin_instance_downloads_existing_pcap(client, use_plugin, tmp_path):
    source = tmp_path / "existing.pcap"
    source.write_bytes(PCAP_BYTES)
    plugin = SignalingTracePlugin()
    plugin._pcap_dir = str(tmp_path)
    assert plugin._capture_files == []
    use_plugin(plugin)

    response = client.get("/api/signaling/pcap/existing.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.content == PCAP_BYTES
    assert response.headers["content-type"] == "application/vnd.tcpdump.pcap"


@pytest.mark.parametrize(
    "filename",
    [
        "%2E%2E%2Foutside.pcap",
        "..%2Foutside.pcap",
        "%2Ftmp%2Foutside.pcap",
        "..%5Coutside.pcap",
        "nested%2Fcapture.pcap",
        "%2E",
        "%00capture.pcap",
    ],
)
def test_path_traversal_and_non_leaf_filenames_return_404_without_plugin_call(client, use_plugin, filename):
    plugin = use_plugin(_FakeSignalingTracePlugin())

    response = client.get(f"/api/signaling/pcap/{filename}", headers=AUTH_HEADERS)

    assert response.status_code == 404
    assert plugin.calls == []


def test_path_traversal_returns_404_before_plugin_lookup(client, monkeypatch):
    lookups = []

    def registry_lookup():
        lookups.append(True)
        return SimpleNamespace(get=lambda name: None)

    monkeypatch.setattr(signaling_api, "get_plugin_registry", registry_lookup)

    response = client.get("/api/signaling/pcap/%2E%2E%2Foutside.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 404
    assert lookups == []


def test_missing_pcap_returns_404_without_filesystem_details(client, use_plugin, tmp_path):
    plugin = SignalingTracePlugin()
    plugin._pcap_dir = str(tmp_path)
    use_plugin(plugin)

    response = client.get("/api/signaling/pcap/missing.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 404
    assert str(tmp_path) not in response.text


def test_invalid_pcap_content_returns_404(client, use_plugin, tmp_path):
    (tmp_path / "fake.pcap").write_text('{"status": "exported"}', encoding="utf-8")
    plugin = SignalingTracePlugin()
    plugin._pcap_dir = str(tmp_path)
    use_plugin(plugin)

    response = client.get("/api/signaling/pcap/fake.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 404


def test_dependency_unavailable_returns_sanitized_503(client, use_plugin):
    secret = "/private/tools/mergecap"
    plugin = use_plugin(
        _FakeSignalingTracePlugin(
            error=DependencyUnavailableError(f"missing dependency at {secret}", details={"dependency": "mergecap"})
        )
    )

    response = client.get("/api/signaling/pcap/capture.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "dependency_unavailable"
    assert body["message"] == "依赖服务不可用"
    assert body["request_id"]
    assert secret not in response.text
    assert plugin.calls == [("export_pcap", {"source_file": "capture.pcap"})]


def test_missing_plugin_registration_returns_503(client, monkeypatch):
    monkeypatch.setattr(
        signaling_api,
        "get_plugin_registry",
        lambda: SimpleNamespace(get=lambda name: None),
    )

    response = client.get("/api/signaling/pcap/capture.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 503
    assert response.json()["error"] == "dependency_unavailable"
    assert "SignalingTrace" not in response.text


@pytest.mark.parametrize(
    "error, expected_status, expected_message",
    [
        (RuntimeError("private traceback detail"), 500, "internal error"),
        (ExternalServiceError("private device detail"), 502, "外部系统调用失败"),
    ],
)
def test_other_server_errors_do_not_leak_details(client, use_plugin, error, expected_status, expected_message):
    use_plugin(_FakeSignalingTracePlugin(error=error))

    response = client.get("/api/signaling/pcap/capture.pcap", headers=AUTH_HEADERS)

    assert response.status_code == expected_status
    assert response.json()["message"] == expected_message
    assert "private" not in response.text


def test_non_bytes_plugin_result_fails_closed_instead_of_json_serialization(client, use_plugin):
    use_plugin(_FakeSignalingTracePlugin(content={"status": "exported"}))

    response = client.get("/api/signaling/pcap/capture.pcap", headers=AUTH_HEADERS)

    assert response.status_code == 500
    assert response.json()["message"] == "internal error"
    assert response.content != b'{"status": "exported"}'


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid"}])
def test_pcap_download_requires_valid_auth_before_plugin_call(client, use_plugin, monkeypatch, headers):
    plugin = use_plugin(_FakeSignalingTracePlugin())

    def reject_token(token):
        raise auth.InvalidTokenError("expired")

    monkeypatch.setattr(auth, "decode_token", reject_token)

    response = client.get("/api/signaling/pcap/capture.pcap", headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert plugin.calls == []
