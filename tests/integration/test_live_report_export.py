"""Opt-in live report export smoke test for the 181 deployment."""

import os

import httpx
import pytest

BASE_URL = os.getenv("IPPBX_API_URL", "http://127.0.0.1:8003/api").rstrip("/")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1",
        reason="set IPPBX_RUN_LIVE_API_TESTS=1 to run live report export smoke",
    ),
]


@pytest.mark.asyncio
async def test_live_report_pdf_html_csv_exports():
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    assert username and password

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        login = await client.post(
            "/auth/login", json={"username": username, "password": password}
        )
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        history = await client.get("/report/history", params={"page": 1, "page_size": 1})
        assert history.status_code == 200
        items = history.json()["data"]["items"]
        assert items, "no execution available for report export smoke"
        execution_id = items[0]["execution_id"]

        pdf = await client.post(f"/report/export/{execution_id}", params={"format": "pdf"})
        html = await client.post(f"/report/export/{execution_id}", params={"format": "html"})
        csv = await client.post(f"/report/export/{execution_id}", params={"format": "csv"})

        assert pdf.status_code == 200, pdf.text
        assert html.status_code == 200, html.text
        assert csv.status_code == 200, csv.text
        assert pdf.content.startswith(b"%PDF-")
        assert b"<html" in html.content.lower()
        assert b"step_name" in csv.content.lower()
