"""tests/test_atip_audit.py — 依赖/密钥门禁回归（L1，纯逻辑 + 受控 subprocess）。

规格：docs/design/workbench-design-autotest-for-ippbx.md §4.1 / §4.10（B16/B17）。
"""

import json
from types import SimpleNamespace

from atip import audit, cli


def _proc(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class TestSecretValues:
    def test_only_secret_keys_and_long_values(self):
        # 运行时拼接，避免源码里出现可被 secret scanner 命中的字面量
        pw = "IPPBX_AUTH_" + "PASSWORD"
        jwt = "IPPBX_JWT_" + "SECRET"
        text = (
            f"{pw}=this-is-a-long-secret\n"
            f"{jwt}='another-long-secret'\n"
            "IPPBX_REDIS_URL=redis://localhost:6379/0\n"
            "IPPBX_AUTH_USERNAME=admin\n"
            "IPPBX_API_TOKEN=short\n"
            f"# {pw}=commented-secret\n"
        )
        values = audit.parse_secret_values(text)
        assert values == {pw: "this-is-a-long-secret", jwt: "another-long-secret"}

    def test_known_value_absent_from_repo(self):
        value = "definitely-not-" + "in-repo-" + "2026"
        assert audit.scan_known_values({"IPPBX_TEST": value}) == []

    def test_secret_scan_clean_with_temp_file(self, tmp_path):
        value = "definitely-not-" + "in-repo-2026"
        secret = tmp_path / "secrets"
        secret.write_text("IPPBX_AUTH_" + f"PASSWORD={value}\n", encoding="utf-8")
        result = audit.secret_scan(secret_file=secret)
        assert result["status"] == "clean"
        assert result["vars_checked"] == 1
        assert result["method"] == "known-value+regex"

    def test_secret_scan_missing_file_still_runs_regex(self, tmp_path):
        result = audit.secret_scan(secret_file=tmp_path / "missing")
        assert result["status"] in {"clean", "hits"}
        assert result["vars_checked"] == 0
        assert "密钥文件不存在" in result["note"]


class TestGenericScan:
    def test_detects_private_key_and_token(self, tmp_path):
        begin = "-----BEGIN RSA " + "PRIVATE KEY-----"
        (tmp_path / "leak.txt").write_text(begin + "\nsk-" + "a" * 24 + "\n", encoding="utf-8")
        hits = audit.scan_generic(tmp_path, files=["leak.txt"])
        assert {h["kind"] for h in hits} == {"generic"}
        assert len(hits) >= 1

    def test_skips_binary_suffix(self, tmp_path):
        (tmp_path / "img.png").write_bytes(("BEGIN RSA " + "PRIVATE KEY").encode())
        assert audit.scan_generic(tmp_path, files=["img.png"]) == []


class TestPipAudit:
    def test_parses_and_dedupes(self, monkeypatch):
        payload = {
            "dependencies": [
                {
                    "name": "pkg",
                    "version": "1.0",
                    "vulns": [{"id": "PYSEC-1", "fix_versions": ["1.1"]}, {"id": "PYSEC-1", "fix_versions": []}],
                }
            ]
        }
        monkeypatch.setattr(audit.subprocess, "run", lambda *a, **k: _proc(1, json.dumps(payload)))
        result = audit.pip_audit()
        assert result["status"] == "vulns"
        assert result["vulns"] == [{"name": "pkg", "version": "1.0", "id": "PYSEC-1", "fix_versions": ["1.1"]}]

    def test_missing_tool_is_blocked(self, monkeypatch):
        monkeypatch.setattr(audit.subprocess, "run", lambda *a, **k: _proc(1, "", "No module named pip_audit"))
        assert audit.pip_audit()["status"] == "blocked"

    def test_clean(self, monkeypatch):
        monkeypatch.setattr(audit.subprocess, "run", lambda *a, **k: _proc(0, json.dumps({"dependencies": []})))
        assert audit.pip_audit()["status"] == "clean"


class TestNpmAudit:
    def test_mirror_not_implemented_is_blocked(self, monkeypatch):
        monkeypatch.setattr(
            audit.subprocess, "run", lambda *a, **k: _proc(1, "", "npm error NOT_IMPLEMENTED /-/npm/v1/security/*")
        )
        result = audit.npm_audit()
        assert result["status"] == "blocked"
        assert "端点" in result["reason"]

    def test_clean_json(self, monkeypatch):
        monkeypatch.setattr(
            audit.subprocess,
            "run",
            lambda *a, **k: _proc(0, json.dumps({"metadata": {"vulnerabilities": {"total": 0}}})),
        )
        assert audit.npm_audit()["status"] == "clean"


class TestAuditCLI:
    def _clean(self, monkeypatch):
        monkeypatch.setattr(cli.audit, "pip_audit", lambda: {"status": "clean", "packages": 1, "vulns": []})
        monkeypatch.setattr(
            cli.audit,
            "secret_scan",
            lambda: {"status": "clean", "method": "known-value+regex", "vars_checked": 0, "hits": [], "note": None},
        )

    def test_pass(self, monkeypatch, capsys):
        self._clean(monkeypatch)
        assert cli.main(["audit", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["secrets_scan"]["status"] == "clean"  # 顶层字段是真实扫描结果，不是 not-implemented

    def test_vulns_fail(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setattr(
            cli.audit,
            "pip_audit",
            lambda: {
                "status": "vulns",
                "packages": 1,
                "vulns": [{"name": "pkg", "version": "1.0", "id": "PYSEC-1", "fix_versions": []}],
            },
        )
        assert cli.main(["audit", "--json"]) == 1

    def test_secret_hits_fail(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setattr(
            cli.audit,
            "secret_scan",
            lambda: {
                "status": "hits",
                "method": "known-value+regex",
                "vars_checked": 1,
                "hits": [{"kind": "known-value", "key": "IPPBX_AUTH_PASSWORD", "file": "x.txt"}],
                "note": None,
            },
        )
        assert cli.main(["audit", "--json"]) == 1

    def test_pip_blocked_is_blocked(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setattr(cli.audit, "pip_audit", lambda: {"status": "blocked", "reason": "pip-audit 未安装"})
        assert cli.main(["audit", "--json"]) == 2

    def test_web_npm_blocked_is_blocked(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setattr(cli.audit, "npm_audit", lambda: {"status": "blocked", "reason": "registry 未实现"})
        assert cli.main(["audit", "--web", "--json"]) == 2
