"""场景正则规则目录完整性。"""

import re

import pytest

from app.services.pbx_log.rules import SCENARIO_RULES, get_rule

pytestmark = pytest.mark.unit


def test_rule_ids_unique_and_regex_compiles():
    ids = [rule["id"] for rule in SCENARIO_RULES]
    assert len(ids) == len(set(ids))
    for rule in SCENARIO_RULES:
        re.compile(rule["regex"])
        assert rule["modules"]
        assert rule["boards"]


def test_circuit_and_dsp_failure_rules_match_real_samples():
    circuit = get_rule("circuit.alloc_fail")
    assert circuit
    assert re.search(circuit["regex"], "app_cmm_ss7_alloc_cic: direction:1, cic:7168, idle_cic:0")
    dsp = get_rule("media.dsp_alloc_fail")
    assert dsp
    assert re.search(dsp["regex"], "S03=>S03: DSP RES (devno:3, Line[165], result:0, codec:0)")
