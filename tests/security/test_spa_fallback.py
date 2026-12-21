"""SPA fallback 安全回归测试：路径穿越与 API 404。"""

from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

import app.main as main


@pytest.fixture
def spa_root(tmp_path, monkeypatch):
    """构造临时前端产物，并让 SPA 路由指向它。"""
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<html>index</html>", encoding="utf-8")
    (root / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    resolved = root.resolve()
    monkeypatch.setattr(main, "WEB_ROOT", resolved)
    monkeypatch.setattr(main, "FRONTEND_INDEX", resolved / "index.html")
    return root


def _response_path(response) -> Path:
    return Path(response.path).resolve()


async def test_unknown_route_serves_index(spa_root):
    response = await main.serve_spa("cases/123")

    assert _response_path(response) == (spa_root / "index.html").resolve()


async def test_existing_static_file_is_served(spa_root):
    response = await main.serve_spa("app.js")

    assert _response_path(response) == (spa_root / "app.js").resolve()


async def test_root_serves_index(spa_root):
    response = await main.root()

    assert _response_path(response) == (spa_root / "index.html").resolve()


@pytest.mark.parametrize(
    "full_path",
    [
        "../../secret.txt",
        "../secret.txt",
        "/etc/passwd",
        "..\\..\\secret.txt",
    ],
)
async def test_traversal_is_rejected(spa_root, full_path):
    with pytest.raises(HTTPException) as exc:
        await main.serve_spa(full_path)

    assert exc.value.status_code == 404


async def test_symlink_escape_is_rejected(spa_root, tmp_path):
    (spa_root / "link.txt").symlink_to(tmp_path / "secret.txt")

    with pytest.raises(HTTPException) as exc:
        await main.serve_spa("link.txt")

    assert exc.value.status_code == 404


@pytest.mark.parametrize("full_path", ["api", "api/does-not-exist", "docs", "redoc"])
async def test_api_and_doc_paths_do_not_fall_back_to_index(spa_root, full_path):
    with pytest.raises(HTTPException) as exc:
        await main.serve_spa(full_path)

    assert exc.value.status_code == 404


async def test_missing_frontend_index_returns_404(tmp_path, monkeypatch):
    root = (tmp_path / "empty-dist").resolve()
    root.mkdir()
    monkeypatch.setattr(main, "WEB_ROOT", root)
    monkeypatch.setattr(main, "FRONTEND_INDEX", root / "index.html")

    with pytest.raises(HTTPException) as exc:
        await main.root()

    assert exc.value.status_code == 404


async def test_asgi_encoded_traversal_returns_404(spa_root, monkeypatch):
    monkeypatch.setattr("app.security.auth.is_auth_enabled", lambda: False)
    transport = httpx.ASGITransport(app=main.app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/%2e%2e/%2e%2e/secret.txt")

    assert response.status_code == 404


async def test_asgi_unknown_api_returns_json_404(spa_root, monkeypatch):
    monkeypatch.setattr("app.security.auth.is_auth_enabled", lambda: False)
    transport = httpx.ASGITransport(app=main.app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
