"""R-06 S3 证据存储冒烟脚本测试（离线，仅 loopback 假 S3 服务）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import pytest

from app.services.evidence_store import EvidenceStoreError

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
)


def _load_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "evidence_s3_smoke.py"
    spec = importlib.util.spec_from_file_location("evidence_s3_smoke_under_test", path)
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


class _SmokeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _state(self):
        return self.server.state

    def _record(self, method: str):
        self._state().requests.append(
            {
                "method": method,
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/xml"):
        self.send_response(status)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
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
            if state.fail_upload_part:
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
        if state.fail_delete:
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        if key in state.objects:
            del state.objects[key]
            self._send(204)
        else:
            self._send(404)

    def do_GET(self):  # noqa: N802
        self._record("GET")
        bucket, key, query = self._target()
        presigned = (
            "X-Amz-Signature" in query
            and query.get("X-Amz-Algorithm") == ["AWS4-HMAC-SHA256"]
        )
        if not presigned and not self._authorized():
            return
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
        if state.corrupt_get:
            body = b"corrupted-" + body
        self._send(200, body, content_type="application/octet-stream")

    def _list_objects(self, bucket: str, query):
        state = self._state()
        prefix = (query.get("prefix") or [""])[0]
        keys = [key for key in sorted(state.objects) if key.startswith(prefix)]
        items = []
        for key in keys:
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
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<Name>{escape(bucket)}</Name>"
            f"<Prefix>{escape(prefix)}</Prefix>"
            f"<KeyCount>{len(keys)}</KeyCount>"
            "<MaxKeys>1000</MaxKeys>"
            "<IsTruncated>false</IsTruncated>"
            + "".join(items)
            + "</ListBucketResult>"
        ).encode("utf-8")
        self._send(200, xml)


@pytest.fixture
def smoke_loopback():
    state = SimpleNamespace(
        bucket="evidence-bucket",
        objects={},
        uploads={},
        upload_seq=0,
        requests=[],
        fixed_time=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        corrupt_get=False,
        fail_delete=False,
        fail_upload_part=False,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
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
    return json.loads(captured.out), captured.err


def test_smoke_script_imports_and_defaults_to_dry_run():
    mod = _load_script()
    args = mod.build_parser().parse_args([])
    assert args.dry_run is False
    assert args.execute is False
    assert args.part_size is None
    assert args.chunk_size == 65536
    assert args.keep is False
    execute_args = mod.build_parser().parse_args(["--execute", "--keep"])
    assert execute_args.execute is True
    assert execute_args.keep is True


def test_smoke_rejects_invalid_args_without_running(capsys):
    mod = _load_script()
    assert mod.main(["--part-size", "0"]) == 3
    assert mod.main(["--part-size", "-5"]) == 3
    assert mod.main(["--chunk-size", "0"]) == 3
    assert mod.main(["--part-size", "abc"]) == 3
    assert mod.main(["--execute", "--dry-run"]) == 3
    assert capsys.readouterr().out == ""


def test_smoke_dry_run_no_network_and_missing_config(monkeypatch, capsys):
    mod = _load_script()
    _clear_env(monkeypatch)
    assert mod.main([]) == 0
    payload, err = _json(capsys)
    assert payload["ok"] is True
    assert payload["status"] == "dry_run"
    assert payload["dry_run"] is True
    assert payload["execute"] is False
    assert payload["request_sent"] is False
    assert payload["config_ready"] is False
    assert set(payload["missing_config"]) == {
        "IPPBX_EVIDENCE_S3_ENDPOINT",
        "IPPBX_EVIDENCE_S3_BUCKET",
        "IPPBX_EVIDENCE_S3_ACCESS_KEY",
        "IPPBX_EVIDENCE_S3_SECRET_KEY",
    }
    assert payload["part_size"] == 5 * 1024 * 1024
    names = [step["name"] for step in payload["steps"]]
    assert names == [
        "put",
        "exists",
        "verify",
        "get",
        "put_stream",
        "iter_get",
        "list_objects",
        "presigned_url",
        "delete",
        "exists_after_delete",
    ]
    assert all(step["status"] == "planned" for step in payload["steps"])
    assert payload["cleanup"]["status"] == "not_started"
    assert len(payload["sha256"]["small"]) == 64
    assert len(payload["sha256"]["stream"]) == 64
    assert err == ""


def test_smoke_dry_run_complete_config_sends_no_requests(
    monkeypatch, capsys, smoke_loopback
):
    endpoint, state = smoke_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert mod.main(["--dry-run", "--part-size", "32", "--chunk-size", "8"]) == 0
    payload, err = _json(capsys)
    assert payload["ok"] is True
    assert payload["config_ready"] is True
    assert payload["missing_config"] == []
    assert payload["bucket"] == "evidence-bucket"
    assert payload["prefix"] == "evidence"
    assert payload["part_size"] == 32
    assert payload["request_sent"] is False
    assert state.requests == []
    assert "SUPER_SECRET_KEY_VALUE" not in err


def test_smoke_execute_missing_config_is_blocked(monkeypatch, capsys):
    mod = _load_script()
    _clear_env(monkeypatch)
    assert mod.main(["--execute"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["request_sent"] is False
    assert payload["config_ready"] is False
    assert "IPPBX_EVIDENCE_S3_ENDPOINT" in payload["error"]
    assert "error:" in err


def test_smoke_execute_full_roundtrip_passes(monkeypatch, capsys, smoke_loopback):
    endpoint, state = smoke_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert mod.main(["--execute", "--part-size", "64", "--chunk-size", "16"]) == 0
    payload, err = _json(capsys)
    assert payload["ok"] is True
    assert payload["status"] == "pass"
    assert payload["dry_run"] is False
    assert payload["execute"] is True
    assert payload["request_sent"] is True
    assert payload["config_ready"] is True
    small = b'{"smoke":"s3-evidence","ok":true}'
    stream = (
        b"ippbx-evidence-s3-smoke-" * 3
    )[:65]
    assert len(small) == 33
    assert payload["sha256"]["small"] == hashlib.sha256(small).hexdigest()
    assert payload["sha256"]["stream"] == hashlib.sha256(stream).hexdigest()
    steps = {step["name"]: step for step in payload["steps"]}
    assert list(steps) == [
        "put",
        "exists",
        "verify",
        "get",
        "put_stream",
        "iter_get",
        "list_objects",
        "presigned_url",
        "delete",
        "exists_after_delete",
    ]
    assert all(step["ok"] is True and step["status"] == "pass" for step in steps.values())
    assert all(
        isinstance(step["duration_ms"], (int, float)) and step["duration_ms"] >= 0
        for step in steps.values()
    )
    assert steps["put"]["detail"]["sha256"] == payload["sha256"]["small"]
    assert steps["put_stream"]["detail"]["part_size"] == 64
    assert steps["put_stream"]["detail"]["size_bytes"] == 65
    assert steps["put_stream"]["detail"]["parts"] == 2
    assert steps["iter_get"]["detail"]["chunks"] == 5
    assert steps["iter_get"]["detail"]["bytes"] == 65
    assert steps["list_objects"]["detail"]["found"] == 2
    presign = steps["presigned_url"]["detail"]
    assert presign["algorithm"] == "AWS4-HMAC-SHA256"
    assert presign["signature_len"] == 64
    assert "X-Amz-Signature" not in json.dumps(payload)
    assert payload["cleanup"]["status"] == "deleted"
    assert len(payload["cleanup"]["removed"]) == 2
    assert payload["cleanup"]["kept_uris"] == []
    assert payload["cleanup"]["errors"] == []
    assert state.objects == {}
    assert state.uploads == {}
    multipart_creates = [
        req
        for req in state.requests
        if req["method"] == "POST" and "uploads" in req["path"]
    ]
    part_puts = [
        req
        for req in state.requests
        if req["method"] == "PUT" and "partNumber=" in req["path"]
    ]
    assert len(multipart_creates) == 1
    assert len(part_puts) == 2
    assert "SUPER_SECRET_KEY_VALUE" not in err
    assert "SUPER_SECRET_KEY_VALUE" not in json.dumps(payload)
    assert "ACCESS_KEY_ID" not in json.dumps(payload)


def test_smoke_keep_skips_delete_and_preserves_objects(
    monkeypatch, capsys, smoke_loopback
):
    endpoint, state = smoke_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert mod.main(["--execute", "--part-size", "32", "--keep"]) == 0
    payload, _ = _json(capsys)
    assert payload["ok"] is True
    assert payload["status"] == "pass"
    steps = {step["name"]: step for step in payload["steps"]}
    assert steps["delete"]["status"] == "skipped"
    assert steps["delete"]["ok"] is None
    assert steps["exists_after_delete"]["status"] == "skipped"
    assert payload["cleanup"]["status"] == "kept"
    assert len(payload["cleanup"]["kept_uris"]) == 2
    assert payload["cleanup"]["removed"] == []
    assert len(state.objects) == 2


def test_smoke_step_failure_cleans_up_created_objects(
    monkeypatch, capsys, smoke_loopback
):
    endpoint, state = smoke_loopback
    state.corrupt_get = True
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert mod.main(["--execute", "--part-size", "32"]) == 1
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["status"] == "fail"
    steps = {step["name"]: step for step in payload["steps"]}
    assert steps["put"]["status"] == "pass"
    assert steps["exists"]["status"] == "pass"
    assert steps["verify"]["status"] == "fail"
    assert steps["verify"]["ok"] is False
    assert "verify 返回 False" in steps["verify"]["error"]
    assert steps["get"]["status"] == "skipped"
    assert steps["delete"]["status"] == "skipped"
    assert payload["cleanup"]["status"] == "deleted"
    assert len(payload["cleanup"]["removed"]) == 1
    assert payload["cleanup"]["kept_uris"] == []
    assert state.objects == {}
    assert "error:" in err
    assert "SUPER_SECRET_KEY_VALUE" not in err


def test_smoke_cleanup_failure_is_reported(monkeypatch, capsys, smoke_loopback):
    endpoint, state = smoke_loopback
    state.corrupt_get = True
    state.fail_delete = True
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert mod.main(["--execute", "--part-size", "32"]) == 1
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert payload["status"] == "fail"
    assert payload["cleanup"]["status"] == "cleanup_failed"
    assert payload["cleanup"]["errors"]
    assert len(payload["cleanup"]["kept_uris"]) == 1
    assert len(state.objects) == 1


def test_smoke_network_error_is_blocked_exit_2(monkeypatch, capsys):
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, "http://127.0.0.1:1")

    class _NetworkFailStore:
        def __init__(self, **_kwargs):
            self.bucket = "evidence-bucket"
            self.prefix = "evidence"
            self.region = "us-east-1"
            self.endpoint = "http://127.0.0.1:1"
            self.access_key = "ACCESS_KEY_ID"

        def put(self, *_args, **_kwargs):
            raise EvidenceStoreError(
                "S3 请求失败（PUT）: ConnectionRefusedError: refused"
            )

        def delete(self, *_args, **_kwargs):
            raise EvidenceStoreError(
                "S3 请求失败（DELETE）: ConnectionRefusedError: refused"
            )

    monkeypatch.setattr(mod, "S3EvidenceStore", _NetworkFailStore)
    assert mod.main(["--execute", "--part-size", "32"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    steps = {step["name"]: step for step in payload["steps"]}
    assert steps["put"]["status"] == "fail"
    assert "S3 请求失败" in payload["blocked_reason"]
    assert "SUPER_SECRET_KEY_VALUE" not in err


def test_smoke_part_size_env_and_invalid_config(monkeypatch, capsys, smoke_loopback):
    endpoint, state = smoke_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint, IPPBX_EVIDENCE_S3_PART_SIZE="32")
    assert mod.main(["--dry-run"]) == 0
    payload, _ = _json(capsys)
    assert payload["part_size"] == 32
    assert state.requests == []

    monkeypatch.setenv("IPPBX_EVIDENCE_S3_PART_SIZE", "bad")
    assert mod.main(["--execute"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert "IPPBX_EVIDENCE_S3_PART_SIZE" in payload["error"]
    assert mod.main(["--dry-run"]) == 2
    payload, _ = _json(capsys)
    assert payload["ok"] is False

    _clear_env(monkeypatch)
    _set_env(monkeypatch, "http://user:ExampleUrlsecret007@127.0.0.1:9000")
    assert mod.main(["--execute"]) == 2
    payload, err = _json(capsys)
    assert payload["ok"] is False
    assert payload["endpoint"] == "http://127.0.0.1:9000"
    assert "pass" not in payload["error"]
    assert "pass" not in err


def test_smoke_verify_presigned_fetch_downloads_and_matches(
    monkeypatch, capsys, smoke_loopback
):
    endpoint, state = smoke_loopback
    mod = _load_script()
    _clear_env(monkeypatch)
    _set_env(monkeypatch, endpoint)
    assert (
        mod.main(
            [
                "--execute",
                "--part-size",
                "64",
                "--chunk-size",
                "16",
                "--verify-presigned-fetch",
            ]
        )
        == 0
    )
    payload, err = _json(capsys)
    assert payload["ok"] is True
    assert payload["verify_presigned_fetch"] is True
    steps = {step["name"]: step for step in payload["steps"]}
    presign = steps["presigned_url"]["detail"]
    assert presign["algorithm"] == "AWS4-HMAC-SHA256"
    assert presign["fetched"] is True
    assert presign["http_status"] == 200
    assert presign["fetched_bytes"] == 33
    assert presign["fetched_match"] is True
    assert "X-Amz-Signature" not in json.dumps(payload)
    presigned_gets = [
        req
        for req in state.requests
        if req["method"] == "GET"
        and "X-Amz-Signature=" in req["path"]
        and "X-Amz-Algorithm=AWS4-HMAC-SHA256" in req["path"]
    ]
    assert len(presigned_gets) == 1
    assert state.objects == {}
    assert "SUPER_SECRET_KEY_VALUE" not in err
    assert "SUPER_SECRET_KEY_VALUE" not in json.dumps(payload)
