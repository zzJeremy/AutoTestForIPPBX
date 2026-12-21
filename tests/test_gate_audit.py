"""tests/test_gate_audit.py — 门禁固化审计脚本的回归测试（L1，纯逻辑）。

规格：docs/design/workbench-design-autotest-for-ippbx.md §4.10。
"""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gate-audit.py"
spec = importlib.util.spec_from_file_location("gate_audit", SCRIPT)
ga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ga)


def _backlog(**over):
    base = {
        "schema_version": 1,
        "exempt_before": "2026-11-26",
        "items": [
            {
                "id": "B1",
                "class": "mock 进入生产代码",
                "sources": ["FUNC-012"],
                "form": "lint",
                "layer": "static",
                "disposition": "convertible",
            }
        ],
    }
    base.update(over)
    return base


class TestValidateBacklog:
    def test_valid(self):
        assert ga.validate_backlog(_backlog()) == []

    def test_converted_requires_check_ref(self):
        data = _backlog()
        data["items"][0]["disposition"] = "converted"
        errors = ga.validate_backlog(data)
        assert any("check_ref" in e for e in errors)

    def test_not_convertible_requires_reason(self):
        data = _backlog()
        data["items"][0]["disposition"] = "not-convertible"
        assert any("reason" in e for e in ga.validate_backlog(data))

    def test_fourth_state_rejected(self):
        data = _backlog()
        data["items"][0]["disposition"] = "忘了"
        assert any("三态" in e for e in ga.validate_backlog(data))

    def test_duplicate_id_rejected(self):
        data = _backlog()
        data["items"].append(dict(data["items"][0]))
        assert any("重复" in e for e in ga.validate_backlog(data))


class TestBugRows:
    TEXT = (
        "| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 日期 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| 已修复 | High | FUNC-012 | FUNC | mock 进生产 | 实现真实逻辑 | 2026-11-26 |\n"
        "| 已修复 | High | FUNC-013 | FUNC | 吞异常 | log | 2026-07-01 |\n"
        "| 待修复 | High | SEC-002 | SEC | 无认证 | OCR | 2026-07-01 |\n"
        "| **已修复** | 缺陷已修复并通过验证 | 归档，不再处理 |\n"
    )

    def test_parse_closed_only_with_id_and_date(self):
        rows = ga.parse_bug_rows(self.TEXT)
        ids = {r["id"] for r in rows}
        assert ids == {"FUNC-012", "FUNC-013"}  # 待修复与状态说明表（无 ID）不进

    def test_exempt_before_not_flagged(self):
        rows = ga.parse_bug_rows(self.TEXT)
        uncovered = ga.find_uncovered(rows, {"FUNC-012"}, "2026-11-26")
        assert [r["id"] for r in uncovered] == []  # FUNC-013 早于生效日，不追溯

    def test_new_closed_without_disposition_flagged(self):
        rows = ga.parse_bug_rows(self.TEXT)
        uncovered = ga.find_uncovered(rows, set(), "2026-11-26")
        assert [r["id"] for r in uncovered] == ["FUNC-012"]

    def test_covered_by_sources_not_flagged(self):
        rows = ga.parse_bug_rows(self.TEXT)
        assert ga.find_uncovered(rows, ga.covered_ids(_backlog()), "2026-07-01") == [
            r for r in rows if r["id"] == "FUNC-013"
        ]


class TestProseInventory:
    AGENTS = "## 3. 硬性规则（违反必错）\n\n1. 规则一\n2. 规则二\n\n## 4. 经验库\n\n1. 非硬规则节的编号不应计入\n"

    def test_parse_hard_rules_section_only(self):
        assert ga.parse_hard_rules(self.AGENTS) == ["R1", "R2"]

    def test_inventory_dispositions(self):
        text = (
            "| 规则 | 出处 | 内容摘要 | 处置 | 候选/检查 | 理由 |\n"
            "|---|---|---|---|---|---|\n"
            "| R1 | AGENTS §3.1 | x | 可转 | B15 | y |\n"
            "| C1 | COLLAB §2 | z | 不可转 | — | 跨机器 |\n"
        )
        inv = ga.parse_inventory(text)
        assert inv == {"R1": "可转", "C1": "不可转"}


class TestWatermarkScan:
    BUGS = (
        "| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 日期 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| 已修复 | High | TEST-001 | TEST | Playwright 从错误目录运行 | 封装 cwd | 2026-11-26 |\n"
        "| 已修复 | High | TEST-002 | TEST | 无关问题 | 修复 | 2026-11-27 |\n"
        "| 已修复 | High | OLD-001 | TEST | 历史问题 | 修复 | 2026-11-01 |\n"
    )
    EXPERIENCE = (
        "### 2026-11-26 e2e 缓存副本冲突复发\n- 现象：从错误目录运行\n### 2026-10-01 历史条目\n- 不应进入候选\n"
    )

    def _root(self, tmp_path):
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "bug_tracker.md").write_text(self.BUGS, encoding="utf-8")
        exp = tmp_path / "exp"
        exp.mkdir()
        (exp / "经验记录.md").write_text(self.EXPERIENCE, encoding="utf-8")
        return tmp_path, exp

    def _backlog(self):
        return {
            "schema_version": 1,
            "exempt_before": "2026-11-26",
            "items": [
                {
                    "id": "B4",
                    "class": "Playwright 目录",
                    "sources": [],
                    "form": "cli-gate",
                    "layer": "entry",
                    "disposition": "converted",
                    "check_ref": "x",
                    "converted_at": "2026-11-20",
                    "recurrence_patterns": ["(?i)playwright.*目录", "(?i)缓存副本"],
                }
            ],
        }

    def test_parse_experience_entries(self):
        entries = ga.parse_experience_entries(self.EXPERIENCE)
        assert [e["date"] for e in entries] == ["2026-11-26", "2026-10-01"]
        assert entries[0]["title"] == "e2e 缓存副本冲突复发"
        assert "错误目录" in entries[0]["body"]

    def test_scan_reports_new_bugs_experience_and_recurrence(self, tmp_path):
        root, exp = self._root(tmp_path)
        result = ga.scan_watermark(root, self._backlog(), {"last_scan": "2026-11-25"}, exp, today="2026-11-27")
        assert [b["id"] for b in result["new_bug_candidates"]] == ["TEST-001", "TEST-002"]
        assert [e["title"] for e in result["experience_candidates"]] == ["e2e 缓存副本冲突复发"]
        # B4 复发：bug 行 + 经验条目各命中一次
        assert len(result["recurrence_alarms"]) == 2
        assert {a["id"] for a in result["recurrence_alarms"]} == {"B4"}

    def test_first_run_uses_exempt_before(self, tmp_path):
        root, exp = self._root(tmp_path)
        result = ga.scan_watermark(root, self._backlog(), {}, exp, today="2026-11-27")
        assert result["since"] == "2026-11-26"
        assert {b["id"] for b in result["new_bug_candidates"]} == {"TEST-001", "TEST-002"}

    def test_invalid_recurrence_pattern_is_tool_error(self, tmp_path):
        root, exp = self._root(tmp_path)
        backlog = self._backlog()
        backlog["items"][0]["recurrence_patterns"] = ["(["]
        import pytest

        with pytest.raises(ValueError, match="recurrence_pattern"):
            ga.scan_watermark(root, backlog, {}, exp)


class TestBaseline:
    def test_alarm_when_four_samples_not_decreasing(self):
        samples = [{"ruff_total": n} for n in (600, 600, 610, 620)]
        assert "未下降" in ga.baseline_alarm(samples)

    def test_no_alarm_when_decreased(self):
        samples = [{"ruff_total": n} for n in (600, 600, 600, 500)]
        assert ga.baseline_alarm(samples) is None

    def test_no_alarm_before_window(self):
        assert ga.baseline_alarm([{"ruff_total": 600}] * 3) is None

    def test_no_alarm_when_zero(self):
        assert ga.baseline_alarm([{"ruff_total": 0}] * 4) is None

    def test_noqa_conversion_does_not_count_as_progress(self):
        # ruff_total 降 4 但 noqa 升 4：合并计量不变，仍应报警
        samples = [
            {"ruff_total": 600, "noqa": 10},
            {"ruff_total": 598, "noqa": 12},
            {"ruff_total": 596, "noqa": 14},
            {"ruff_total": 594, "noqa": 16},
        ]
        assert "未下降" in ga.baseline_alarm(samples)

    def test_append_dedupes_by_date_and_trims(self):
        state = {"baseline": [{"date": "2026-11-25", "ruff_total": 600}]}
        ga.append_baseline(state, {"date": "2026-11-25", "ruff_total": 500})
        assert state["baseline"] == [{"date": "2026-11-25", "ruff_total": 500}]
        ga.append_baseline(state, {"date": "2026-11-26", "ruff_total": 480}, keep=1)
        assert state["baseline"] == [{"date": "2026-11-26", "ruff_total": 480}]


class TestState:
    def test_missing_state_defaults(self, tmp_path):
        state = ga.load_state(tmp_path / "nope.json")
        assert state["last_scan"] is None and state["baseline"] == []

    def test_save_load_roundtrip(self, tmp_path):
        path = tmp_path / "sub" / "state.json"
        ga.save_state(path, {"schema_version": 1, "last_scan": "2026-11-26", "baseline": []})
        assert ga.load_state(path)["last_scan"] == "2026-11-26"

    def test_cli_scan_json(self, tmp_path, capsys):
        exp = tmp_path / "exp"
        exp.mkdir()
        (exp / "经验记录.md").write_text("### 2026-11-26 新条目\n- x\n", encoding="utf-8")
        code = ga.main(["--scan", "--state", str(tmp_path / "state.json"), "--experience-dir", str(exp), "--json"])
        assert code == 0
        import json

        payload = json.loads(capsys.readouterr().out)
        assert payload["scan"]["today"]
        assert any(e["title"] == "新条目" for e in payload["scan"]["experience_candidates"])


class TestRealRepo:
    """对真实仓库跑审计：台账种子必须自洽（报告模式允许存量发现，但 schema 必须干净）。"""

    def test_seed_backlog_schema_clean(self):
        import yaml

        data = yaml.safe_load((ga.ROOT / "docs" / "gate_backlog.yaml").read_text(encoding="utf-8"))
        assert ga.validate_backlog(data) == []

    def test_all_hard_rules_annotated(self):
        expected = ga.parse_hard_rules((ga.ROOT / "AGENTS.md").read_text(encoding="utf-8"))
        inv = ga.parse_inventory((ga.ROOT / "docs" / "gate_prose_inventory.md").read_text(encoding="utf-8"))
        assert expected, "AGENTS.md 硬规则节解析不应为空"
        for rule in expected:
            assert inv.get(rule) in ga.INVENTORY_DISPOSITIONS, f"{rule} 缺处置标注"
