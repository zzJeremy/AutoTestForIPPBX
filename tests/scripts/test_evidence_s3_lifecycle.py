"""R-06 S3 生命周期脚本测试（离线，仅 loopback 假 S3 服务，不访问真实网络）。"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET

import pytest

pytestmark = pytest.mark.unit

_ENV_NAMES = (
    "IPPBX_EVIDENCE_S3_ENDPOINT",
    "IPPBX_EVIDENCE_S3_BUCKET",
    "IPPBX_EVIDENCE_S3_ACCESS_KEY",
    "IPPBX_EVIDENCE_S3_SECRET_KEY",
    "IPPBX_EVIDENCE_S3_REGION",
    "IPPBX_EVIDENCE_S3_PREFIX",
    "IPPBX_EVIDENCE_S3_TIMEOUT",
    "IPPBX_EVIDENCE_S3_PRESIGN_TTL",
    "IPPBX_EVIDENCE_S3_PART_SIZE",
    "IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS",
    "IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS",
    "IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS",
    "IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID",
)


def _load_script():
    path = (
        Path(__file__).resolve().parents[2] / "scripts" / "evidence_s3_lifecycle.py"
    )
    spec = importlib.util.spec_from_file_location(
        "evidence_s3_lifecycle_under_test", path
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clear_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _set_env(monkeypatch, endpoint: str, **overrides):
    values = {
        "IPPBX_EVIDENCE_S3_ENDPOINT": endpoint,
        "IPPBX_EVIDENCE_S3_BUCKET": "evidence-bucket",
        "IPPBX_EVIDENCE_S3_ACCESS_KEY": "ACCESS_KEY_ID",
        "IPPBX_EVIDENCE_S3_SECRET_KEY": "SUPER_SECRET_KEY_VALUE",
        "IPPBX_EVIDENCE_S3_PREFIX": "evidence",
    }
    values.update(overrides)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


class _LifecycleHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _state(self):
        return self.server.state

    def _record(self, method: str, body: bytes = b""):
        self.headers.get("Host")
        self._state().requests.append(
            {
                "method": method,
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/xml"):
        self.send_response(status)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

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

    def _target(self):
        parsed = urlsplit(self.path)
        raw_path = unquote(parsed.path).lstrip("/")
        if "/" in raw_path:
            bucket, key = raw_path.split("/", 1)
        else:
            bucket, key = raw_path, ""
        query = parse_qs(parsed.query, keep_blank_values=True)
        return bucket, key, query

    def do_PUT(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._record("PUT", body)
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket or key != "" or "lifecycle" not in query:
            self._send(404)
            return
        if state.fail_put:
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        if (self.headers.get("Content-Type") or "") != "application/xml":
            self._send(400, b"<Error><Code>InvalidRequest</Code></Error>")
            return
        # 与真实 MinIO 一致：PutBucketLifecycle 必须有正确 Content-MD5
        content_md5 = self.headers.get("Content-MD5")
        expected_md5 = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
        if content_md5 != expected_md5:
            self._send(
                400,
                b"<Error><Code>MissingContentMD5</Code></Error>",
            )
            return
        expected = hashlib.sha256(body).hexdigest()
        if self.headers.get("x-amz-content-sha256") != expected:
            self._send(400, b"<Error><Code>XAmzContentSHA256Mismatch</Code></Error>")
            return
        try:
            ET.fromstring(body)
        except ET.ParseError:
            self._send(400, b"<Error><Code>MalformedXML</Code></Error>")
            return
        state.lifecycle = body
        self._send(200)

    def do_GET(self):  # noqa: N802
        self._record("GET")
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket or key != "" or "lifecycle" not in query:
            self._send(404)
            return
        if state.fail_get:
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        if state.lifecycle is None:
            self._send(
                404,
                b"<Error><Code>NoSuchLifecycleConfiguration</Code></Error>",
            )
            return
        self._send(200, state.lifecycle)

    def do_DELETE(self):  # noqa: N802
        self._record("DELETE")
        if not self._authorized():
            return
        bucket, key, query = self._target()
        state = self._state()
        if bucket != state.bucket or key != "" or "lifecycle" not in query:
            self._send(404)
            return
        if state.fail_delete:
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        existed = state.lifecycle is not None
        state.lifecycle = None
        self._send(204 if existed else 404)


@pytest.fixture
def lifecycle_loopback():
    state = SimpleNamespace(
        bucket="evidence-bucket",
        lifecycle=None,
        requests=[],
        fail_put=False,
        fail_get=False,
        fail_delete=False,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LifecycleHandler)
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


def _json(capsys):
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    return payload, captured.err


def test_lifecycle_script_imports_and_defaults_to_dry_run():
    mod = _load_script()
    args = mod.build_parser().parse_args([])
    assert args.apply is False
    assert args.get is False
    assert args.delete is False
    assert args.dry_run is False
    assert args.days is None
    assert args.noncurrent_days is None
    assert args.abort_days is None
    assert args.prefix is None
    assert args.backend == "s3"
    assert mod.resolve_mode(args) == "dry_run"
    assert mod.resolve_mode(mod.build_parser().parse_args(["--apply"])) == "apply"
    assert mod.resolve_mode(mod.build_parser().parse_args(["--get"])) == "get"
    assert mod.resolve_mode(mod.build_parser().parse_args(["--delete"])) == "delete"


def test_lifecycle_script_rejects_invalid_args_without_running(capsys):
    mod = _load_script()
    assert mod.main(["--days", "-1"]) == 3
    assert mod.main(["--noncurrent-days", "-1"]) == 3
    assert mod.main(["--abort-days", "-1"]) == 3
    assert mod.main(["--backend", "local"]) == 3
    assert mod.main(["--rule-id", ""]) == 3
    assert mod.main(["--prefix", "../evil"]) == 3
    assert mod.main(["--days", "abc"]) == 3
    assert mod.main(["--apply", "--get"]) == 3
    assert capsys.readouterr().out == ""


def test_lifecycle_dry_run_complete_config_no_network(
    monkeypatch, capsys, lifecycle_loopback
):
    endpoint, state = lifecycle_loopback
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)

    mod = _load_script()
    assert mod.main(["--dry-run"]) == 0
    payload, err = _json(capsys)
    assert payload["ok"] is True
    assert payload["action"] == "dry_run"
    assert payload["dry_run"] is True
    assert payload["config_ready"] is True
    assert payload["missing_config"] == []
    assert payload["request_sent"] is False
    assert payload["rule"] == {
        "id": "ippbx-evidence-expire",
        "prefix": "evidence/",
        "status": "Enabled",
        "expiration_days": 90,
        "noncurrent_version_expiration_days": None,
        "abort_incomplete_multipart_upload_days": 7,
    }
    assert state.requests == []
    assert "SUPER_SECRET_KEY_VALUE" not in err

    assert mod.main(["--days", "0"]) == 0
    payload, _ = _json(capsys)
    assert payload["skipped"] is True
    assert payload["rule"]["status"] == "Disabled"
    assert payload["request_sent"] is False
    assert state.requests == []

    assert mod.main(["--prefix", "custom", "--days", "45"]) == 0
    payload, _ = _json(capsys)
    assert payload["rule"]["prefix"] == "custom/"
    assert payload["rule"]["expiration_days"] == 45


def test_lifecycle_dry_run_missing_config_shows_missing_no_network(
    monkeypatch, capsys
):
    mod = _load_script()
    _clear_env(monkeypatch)
    assert mod.main([]) == 0
    payload, _err = _json(capsys)
    assert payload["ok"] is True
    assert payload["config_ready"] is False
    assert set(payload["missing_config"]) == {
        "IPPBX_EVIDENCE_S3_ENDPOINT",
        "IPPBX_EVIDENCE_S3_BUCKET",
        "IPPBX_EVIDENCE_S3_ACCESS_KEY",
        "IPPBX_EVIDENCE_S3_SECRET_KEY",
    }
    assert payload["request_sent"] is False
    assert payload["rule"]["prefix"] == "evidence/"
    assert payload["rule"]["expiration_days"] == 90


def test_lifecycle_apply_missing_config_fails_closed(monkeypatch, capsys):
    mod = _load_script()
    _clear_env(monkeypatch)
    assert mod.main(["--apply"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["blocked"] is True
    assert payload["request_sent"] is False
    assert "IPPBX_EVIDENCE_S3_ENDPOINT" in payload["error"]
    assert "error:" in err
    assert mod.main(["--get"]) == 2
    _json(capsys)
    assert mod.main(["--delete"]) == 2
    _json(capsys)


def test_lifecycle_loopback_apply_get_delete_roundtrip(
    monkeypatch, capsys, lifecycle_loopback
):
    endpoint, state = lifecycle_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)

    assert (
        mod.main(
            [
                "--apply",
                "--days",
                "30",
                "--noncurrent-days",
                "15",
                "--abort-days",
                "5",
                "--prefix",
                "evt",
            ]
        )
        == 0
    )
    applied, err = _json(capsys)
    assert applied["ok"] is True
    assert applied["action"] == "apply"
    assert applied["request_sent"] is True
    assert applied["skipped"] is False
    rule = applied["rule"]
    assert rule == {
        "id": "ippbx-evidence-expire",
        "prefix": "evt/",
        "status": "Enabled",
        "expiration_days": 30,
        "noncurrent_version_expiration_days": 15,
        "abort_incomplete_multipart_upload_days": 5,
    }
    assert len(state.requests) == 1
    request = state.requests[0]
    assert request["method"] == "PUT"
    assert request["path"] == "/evidence-bucket?lifecycle="
    assert request["headers"]["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=ACCESS_KEY_ID/"
    )
    assert request["headers"]["content-type"] == "application/xml"
    assert request["headers"]["content-md5"] == base64.b64encode(
        hashlib.md5(request["body"]).digest()
    ).decode("ascii")
    root = ET.fromstring(request["body"])
    rule_el = next(iter(root))
    assert rule_el.findtext("{http://s3.amazonaws.com/doc/2006-03-01/}ID") == (
        "ippbx-evidence-expire"
    )
    assert rule_el.findtext(
        "{http://s3.amazonaws.com/doc/2006-03-01/}Filter/"
        "{http://s3.amazonaws.com/doc/2006-03-01/}Prefix"
    ) == "evt/"
    assert rule_el.findtext(
        "{http://s3.amazonaws.com/doc/2006-03-01/}Expiration/"
        "{http://s3.amazonaws.com/doc/2006-03-01/}Days"
    ) == "30"
    assert state.lifecycle is not None
    assert "SUPER_SECRET_KEY_VALUE" not in str(state.requests)
    assert "SUPER_SECRET_KEY_VALUE" not in err

    assert mod.main(["--get"]) == 0
    fetched, _ = _json(capsys)
    assert fetched["ok"] is True
    assert fetched["rules_present"] is True
    assert fetched["rules"] == [rule]
    assert state.requests[-1]["method"] == "GET"
    assert state.requests[-1]["path"] == "/evidence-bucket?lifecycle="

    before = len(state.requests)
    assert mod.main(["--apply", "--days", "0"]) == 0
    skipped, _ = _json(capsys)
    assert skipped["skipped"] is True
    assert skipped["request_sent"] is False
    assert skipped["rule"]["status"] == "Disabled"
    assert len(state.requests) == before

    assert mod.main(["--delete"]) == 0
    deleted, _ = _json(capsys)
    assert deleted["ok"] is True
    assert deleted["deleted"] is True
    assert deleted["request_sent"] is True
    assert state.lifecycle is None
    assert state.requests[-1]["method"] == "DELETE"

    assert mod.main(["--get"]) == 0
    missing, _ = _json(capsys)
    assert missing["ok"] is True
    assert missing["rules_present"] is False
    assert missing["rules"] == []

    assert mod.main(["--delete"]) == 0
    again, _ = _json(capsys)
    assert again["ok"] is True
    assert again["deleted"] is False


def test_lifecycle_env_defaults_and_invalid_config(
    monkeypatch, capsys, lifecycle_loopback
):
    endpoint, state = lifecycle_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(
        monkeypatch,
        endpoint,
        IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS="45",
        IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS="30",
        IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS="3",
        IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID="custom-rule",
    )
    assert mod.main(["--dry-run"]) == 0
    payload, _ = _json(capsys)
    assert payload["rule"]["expiration_days"] == 45
    assert payload["rule"]["noncurrent_version_expiration_days"] == 30
    assert payload["rule"]["abort_incomplete_multipart_upload_days"] == 3
    assert payload["rule"]["id"] == "custom-rule"
    assert state.requests == []

    monkeypatch.setenv("IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS", "bad")
    assert mod.main(["--apply"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert payload["blocked"] is True
    assert "IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS" in payload["error"]
    assert mod.main(["--dry-run"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert state.requests == []

    _clear_env(monkeypatch)
    _set_env(
        monkeypatch,
        "http://user:ExampleUrlsecret007@127.0.0.1:9000",
    )
    assert mod.main(["--apply"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["endpoint"] == "http://127.0.0.1:9000"
    assert "pass" not in payload["error"]
    assert "pass" not in err
    assert state.requests == []


def test_lifecycle_server_errors_return_exit_2(
    monkeypatch, capsys, lifecycle_loopback
):
    endpoint, state = lifecycle_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)

    state.fail_put = True
    assert mod.main(["--apply", "--days", "30"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["blocked"] is True
    assert payload["request_sent"] is False
    assert "500" in payload["error"]
    assert "SUPER_SECRET_KEY_VALUE" not in err
    state.fail_put = False

    state.fail_get = True
    assert mod.main(["--get"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert "500" in payload["error"]
    state.fail_get = False

    state.fail_delete = True
    assert mod.main(["--delete"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert "500" in payload["error"]
