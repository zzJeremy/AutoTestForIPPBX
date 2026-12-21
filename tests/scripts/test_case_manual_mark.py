# -*- coding: utf-8 -*-
"""case_manual_mark 人工用例复核规则（纯函数，不连库）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "case_manual_mark.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("case_manual_mark", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mark = _load_module()


def test_marks_blocked_case_with_reason():
    decision = mark.review_case(
        "TC-X-001", {"blocked": True, "blocked_reason": "需要真实硬件插拔"}
    )

    assert decision == {
        "case_id": "TC-X-001",
        "action": "mark",
        "ok": True,
        "reason": "需要真实硬件插拔",
    }


def test_idempotent_when_already_manual():
    decision = mark.review_case(
        "TC-X-002",
        {"blocked": True, "blocked_reason": "需要 PEERGW", "case_kind": "manual"},
    )

    assert decision["action"] == "skip"
    assert decision["ok"] is True


@pytest.mark.parametrize(
    "parameters, fragment",
    [
        (None, "parameters 不是对象"),
        ({}, "未标注 blocked=true"),
        ({"blocked": False, "blocked_reason": "x"}, "未标注 blocked=true"),
        ({"blocked": True}, "缺少 blocked_reason"),
        ({"blocked": True, "blocked_reason": "   "}, "缺少 blocked_reason"),
    ],
)
def test_rejects_incomplete_blocked_marker(parameters, fragment):
    decision = mark.review_case("TC-X-003", parameters)

    assert decision["action"] == "reject"
    assert decision["ok"] is False
    assert fragment in decision["reason"]


def test_already_manual_without_reason_is_not_ok():
    decision = mark.review_case("TC-X-004", {"case_kind": "manual", "blocked": True})

    assert decision["action"] == "skip"
    assert decision["ok"] is False
    assert "缺少 blocked_reason" in decision["reason"]
