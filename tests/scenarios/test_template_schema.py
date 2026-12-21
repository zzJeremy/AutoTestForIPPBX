"""场景模板 DSL 校验与目录测试。"""

import copy

import pytest

from app.scenario_templates import ScenarioCatalog
from app.scenario_templates.schema import validate_template


@pytest.fixture(scope="module")
def catalog() -> ScenarioCatalog:
    return ScenarioCatalog().load()


@pytest.mark.unit
class TestCatalog:
    def test_loads_three_templates(self, catalog):
        assert len(catalog) == 29
        assert catalog.ids() == [
            "call.ip_to_ip",
            "capacity.codec_matrix",
            "capacity.sipp_load",
            "sip.call_basic",
            "sip.call_cancel",
            "sip.cancel_headers",
            "sip.dtmf",
            "sip.dtmf_info",
            "sip.invite_busy",
            "sip.invite_headers",
            "sip.invite_not_found",
            "sip.options",
            "sip.options_headers",
            "sip.prack",
            "sip.prack_headers",
            "sip.register",
            "sip.register_headers",
            "sip.register_min_expires",
            "sip.register_multi_contact",
            "sip.register_negative",
            "sip.register_reregister",
            "sip.register_unregister",
            "sip.sdp_negotiation",
            "sip.sdp_offer",
            "sip.session_timer",
            "sip.session_timer_headers",
            "sip.timer_minse_retry",
            "sup.call_forward",
            "trunk.sip_outbound",
        ]

    def test_get_latest_version(self, catalog):
        template = catalog.get("call.ip_to_ip")
        assert template["version"] == 1
        assert template["category"] == "call"

    def test_unknown_template_raises(self, catalog):
        with pytest.raises(KeyError):
            catalog.get("call.not_exists")

    def test_to_dict_list_exposes_slots(self, catalog):
        items = catalog.to_dict_list()
        by_id = {item["id"]: item for item in items}
        slot_names = {slot["name"] for slot in by_id["call.ip_to_ip"]["slots"]}
        assert slot_names == {"caller", "callee", "talk_duration"}

    def test_matches_by_module_and_interface(self, catalog):
        template = catalog.get("call.ip_to_ip")
        assert catalog.matches(
            template,
            module="基本呼叫",
            caller_interface="IP用户(SIP)",
            callee_interface="IP用户(SIP)",
        )
        assert not catalog.matches(
            template,
            module="补充业务",
            caller_interface="IP用户(SIP)",
            callee_interface="IP用户(SIP)",
        )
        assert not catalog.matches(
            template,
            module="基本呼叫",
            caller_interface="FXS模拟用户",
            callee_interface="IP用户(SIP)",
        )

    def test_excludes_performance_case_type(self, catalog):
        template = catalog.get("call.ip_to_ip")
        assert not catalog.matches(template, module="基本呼叫", case_type="性能测试")


@pytest.mark.unit
class TestTemplateSchema:
    def test_all_templates_valid(self, catalog):
        for template in catalog.all():
            assert validate_template(template) == []

    def test_unknown_action_rejected(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["steps"][0]["action"] = "fly_to_moon"
        errors = validate_template(template)
        assert any("action" in error for error in errors)

    def test_unknown_slot_reference_rejected(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["steps"][0]["params"]["extension"] = "${slots.nobody.account}"
        errors = validate_template(template)
        assert any("未定义槽位" in error for error in errors)

    def test_missing_required_slot_declaration_rejected(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["slots"] = template["slots"][:1]
        errors = validate_template(template)
        assert any("未定义槽位" in error for error in errors)

    def test_illegal_variable_root_rejected(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["steps"][0]["params"]["extension"] = "${os.system}"
        errors = validate_template(template)
        assert any("变量根非法" in error for error in errors)

    def test_empty_evidence_required_rejected(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["evidence"]["required"] = []
        errors = validate_template(template)
        assert any("evidence.required" in error for error in errors)

    def test_evidence_references_existing_assertion(self):
        template = copy.deepcopy(ScenarioCatalog().load().get("call.ip_to_ip"))
        template["evidence"]["required"] = ["not_exists"]
        errors = validate_template(template)
        assert any("不存在的 assertion" in error for error in errors)
