"""tests/test_atip_verdict.py — atip verdict schema/退出码的回归测试（L1，纯逻辑）。

规格：docs/design/workbench-design-autotest-for-ippbx.md §4.2/§4.3。
"""

import datetime as _dt
from pathlib import Path

import pytest

from atip import cli
from atip.verdict import EXIT_CODES, INVALID_INPUT_EXIT, emit, junit_failures, make_verdict, parse_junit

ROOT = Path(__file__).resolve().parent.parent
STARTED = _dt.datetime(2026, 11, 26, 12, 0, tzinfo=_dt.timezone.utc)

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="4" failures="1" errors="1" skipped="1">
    <testcase classname="tests.test_x" name="test_ok"/>
    <testcase classname="tests.test_x" name="test_bad"><failure message="assert 1 == 2">trace</failure></testcase>
    <testcase classname="tests.test_x" name="test_err"><error message="boom"/></testcase>
    <testcase classname="tests.test_x" name="test_skip"><skipped/></testcase>
  </testsuite>
</testsuites>
"""


class TestExitCodes:
    def test_mapping(self):
        assert EXIT_CODES == {"pass": 0, "fail": 1, "blocked": 2, "skip": 0, "error": 4}
        assert INVALID_INPUT_EXIT == 3

    def test_emit_returns_exit(self, capsys):
        v = make_verdict("atip check", "L0", "blocked", root=ROOT, started_at=STARTED, duration_s=0.1)
        assert emit(v, as_json=True) == 2
        assert '"verdict": "blocked"' in capsys.readouterr().out

    def test_unknown_verdict_rejected(self):
        with pytest.raises(ValueError):
            make_verdict("atip x", "L0", "忘了", root=ROOT, started_at=STARTED, duration_s=0)


class TestVerdictSchema:
    def test_required_fields(self):
        v = make_verdict("atip unit", "L1", "pass", root=ROOT, started_at=STARTED, duration_s=1.2345)
        for field in (
            "schema_version",
            "atip_version",
            "command",
            "gate",
            "verdict",
            "started_at",
            "duration_s",
            "agent",
            "git",
            "secrets_scan",
        ):
            assert field in v, f"缺必填字段 {field}"
        assert v["schema_version"] == 1
        assert v["git"]["head"]  # 真实仓库内运行，HEAD 可解析
        assert v["duration_s"] == 1.234  # round 3
        assert v["secrets_scan"]["status"] == "not-implemented"  # v1a 如实报告，不自报 clean

    def test_agent_from_env(self, monkeypatch):
        monkeypatch.setenv("ATIP_AGENT", "opencode-test")
        v = make_verdict("atip env", "L0", "pass", root=ROOT, started_at=STARTED, duration_s=0)
        assert v["agent"] == "opencode-test"


class TestJunit:
    def test_parse_counts(self, tmp_path):
        p = tmp_path / "j.xml"
        p.write_text(JUNIT, encoding="utf-8")
        assert parse_junit(p) == {"total": 4, "passed": 1, "failed": 2, "skipped": 1}

    def test_failures_carry_first_look(self, tmp_path):
        p = tmp_path / "j.xml"
        p.write_text(JUNIT, encoding="utf-8")
        fails = junit_failures(p)
        assert {f["id"] for f in fails} == {"tests.test_x.test_bad", "tests.test_x.test_err"}
        assert all("环境优先" in f["first_look"] for f in fails)


class TestInvalidInput:
    def test_bad_subcommand_exits_3_not_2(self, capsys):
        with pytest.raises(SystemExit) as exc:
            cli.main(["--json", "no-such-cmd"])
        assert exc.value.code == INVALID_INPUT_EXIT  # 不得与 blocked=2 混淆
        assert "invalid-input" in capsys.readouterr().out


class TestGlobalFlags:
    def test_json_flag_after_subcommand(self, capsys):
        """回归：`atip env --json` 曾因全局标志只在主解析器而报 invalid-input。"""
        import json

        rc = cli.main(["env", "--json"])
        out = capsys.readouterr().out
        v = json.loads(out)
        assert v["verdict"] in EXIT_CODES
        assert rc == EXIT_CODES[v["verdict"]]  # 退出码与 verdict 一致，环境无关
