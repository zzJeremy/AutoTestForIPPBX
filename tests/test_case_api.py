"""
测试用例 API 集成测试
通过 HTTP 请求测试运行中的 API 服务。

这是会写入用例数据的 live-service 测试，默认跳过。显式设置：
    IPPBX_RUN_LIVE_API_TESTS=1
    IPPBX_API_URL=http://127.0.0.1:8003/api
    IPPBX_AUTH_USERNAME=<用户名>
    IPPBX_AUTH_PASSWORD=<密码>
"""

import json
import os
import uuid

import pytest

from tests._helpers import live_api_skip_mark, login_client

BASE_URL = os.getenv("IPPBX_API_URL", "http://localhost:8003/api")
RUN_ID = uuid.uuid4().int % 900_000 + 100_000


def _case_id(offset: int = 0) -> str:
    return f"TC-CALL-{RUN_ID + offset:06d}"


pytestmark = [
    pytest.mark.integration,
    live_api_skip_mark(BASE_URL),
]


@pytest.fixture(scope="module")
def client():
    yield from login_client(BASE_URL)


@pytest.fixture(scope="module")
def created_case_ids():
    return []


@pytest.fixture(scope="module", autouse=True)
def cleanup_live_cases(client, created_case_ids):
    yield
    for case_id in reversed(created_case_ids):
        client.delete(f"/case/delete/{case_id}")


def make_valid_case(case_id=None, name="API测试用例"):
    """创建一个有效的测试用例数据"""
    return {
        "case_id": case_id or _case_id(),
        "case_name": name,
        "module": "基本呼叫",
        "sub_function": "测试功能",
        "req_test_id": "F101",
        "priority": "P2",
        "case_type": "功能测试",
        "device_model": "全系列",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "precondition": "1.话机已注册",
        "test_steps": "1.主叫摘机;2.拨号;3.被叫应答",
        "expected_result": "1.听拨号音;2.被叫振铃;3.通话建立",
        "verify_points": "SIP信令INVITE→200OK完整",
        "verify_method": "SIP信令",
        "timeout_sec": 30,
        "is_concurrent": "否",
        "need_capture": "否",
        "status": "草稿",
    }


class TestCaseDropdowns:
    """GET /api/case/dropdowns"""

    def test_dropdowns_returns_groups(self, client):
        resp = client.get("/case/dropdowns")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        groups = data["data"]["groups"]
        assert isinstance(groups, list)
        assert len(groups) > 0

    def test_dropdowns_contains_module(self, client):
        resp = client.get("/case/dropdowns")
        groups = resp.json()["data"]["groups"]
        keys = [g["key"] for g in groups]
        assert "module" in keys
        assert "priority" in keys
        assert "case_type" in keys
        assert "status" in keys

    def test_dropdowns_module_has_options(self, client):
        resp = client.get("/case/dropdowns")
        groups = resp.json()["data"]["groups"]
        module_group = next(g for g in groups if g["key"] == "module")
        assert "基本呼叫" in module_group["options"]
        assert "补充业务" in module_group["options"]


class TestCaseTemplate:
    """GET /api/case/template"""

    def test_template_download(self, client):
        resp = client.get("/case/template")
        assert resp.status_code == 200
        assert "spreadsheetml" in resp.headers["content-type"]
        assert len(resp.content) > 0


class TestCaseList:
    """GET /api/case/list"""

    def test_list_returns_paginated(self, client):
        resp = client.get("/case/list?page=1&page_size=10")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "items" in data["data"]
        assert "total" in data["data"]

    def test_list_filter_by_module(self, client):
        resp = client.get("/case/list?module=基本呼叫")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True

    def test_list_filter_by_priority(self, client):
        resp = client.get("/case/list?priority=P0")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True

    def test_list_filter_by_keyword(self, client):
        resp = client.get("/case/list?keyword=呼叫")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True

    def test_list_items_have_32_fields(self, client):
        resp = client.get("/case/list?page=1&page_size=1")
        items = resp.json()["data"]["items"]
        if items:
            item = items[0]
            # 检查关键字段存在
            required_fields = [
                "case_id",
                "case_name",
                "module",
                "sub_function",
                "priority",
                "case_type",
                "device_model",
                "protocol",
                "scenario_id",
                "scenario_version",
                "spec_review_status",
                "status",
                "designer",
                "caller_number",
                "callee_number",
                "timeout_sec",
                "is_concurrent",
                "need_capture",
                "create_date",
                "update_date",
                "remark",
            ]
            for field in required_fields:
                assert field in item, f"Missing field: {field}"


class TestCaseImport:
    """POST /api/case/import"""

    def test_import_json_dry_run(self, client):
        cases = [make_valid_case("TC-DRY-001", "Dry Run测试")]
        resp = client.post(
            "/case/import?dry_run=1",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["valid"] == 1

    def test_import_json_real(self, client, created_case_ids):
        cases = [make_valid_case(_case_id(1), "实际导入测试")]
        resp = client.post(
            "/case/import?dry_run=0",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["success_count"] == 1
        found = client.get(f"/case/by-case-id/{_case_id(1)}")
        assert found.status_code == 200
        created_case_ids.append(found.json()["data"]["id"])

    def test_import_invalid_data(self, client):
        cases = [{"case_id": "TC-INVALID"}]  # 缺少必填字段
        resp = client.post(
            "/case/import?dry_run=1",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is False
        assert len(data["data"]["errors"]) > 0


class TestCaseByCaseId:
    """GET /api/case/by-case-id/{case_id}"""

    def test_by_case_id_not_found(self, client):
        resp = client.get("/case/by-case-id/TC-NONEXIST-999")
        assert resp.status_code == 404

    def test_by_case_id_found(self, client, created_case_ids):
        # First ensure the case exists
        cases = [make_valid_case(_case_id(2), "查找测试")]
        imported = client.post(
            "/case/import?dry_run=0",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert imported.status_code == 200
        assert imported.json()["success"] is True
        # Now find it
        resp = client.get(f"/case/by-case-id/{_case_id(2)}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["case_id"] == _case_id(2)
        created_case_ids.append(data["data"]["id"])


class TestCaseBatchStatus:
    """POST /api/case/batch-status"""

    def test_batch_status_update(self, client, created_case_ids):
        """批量状态更新只操作本测试创建的临时用例。"""
        created = client.post(
            "/case/create",
            json=make_valid_case(_case_id(3), "批量状态测试"),
        )
        assert created.status_code == 200
        assert created.json().get("success") is True, created.text
        case_id = created.json()["data"]["id"]
        created_case_ids.append(case_id)

        resp = client.post("/case/batch-status?status=已激活", json=[case_id])
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["updated"] == 1


class TestCaseValidate:
    """POST /api/case/validate"""

    def test_validate_json_valid(self, client):
        cases = [make_valid_case("TC-VALID-001", "校验测试")]
        resp = client.post(
            "/case/validate",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["valid_count"] == 1
        assert data["data"]["invalid_count"] == 0


class TestCaseStepPreview:
    """POST /case/validate 步骤预检模式 + create/update 的 step_warnings（advisory）"""

    def test_validate_json_body_returns_step_preview(self, client):
        # 步骤缺被叫号码 → call_without_callee warn，但 success 仍为 True（不阻断）
        resp = client.post(
            "/case/validate",
            json={"test_steps": "1.主叫摘机;2.拨号;3.被叫应答"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["mode"] == "step_preview"
        assert len(data["data"]["steps"]) == 3
        assert data["data"]["summary"]["call_without_callee"] == 1
        assert data["data"]["summary"]["warn"] >= 1
        assert data["data"]["warnings"], "warn 级问题应出现在 warnings 列表"

    def test_validate_json_body_clean_steps_no_warnings(self, client):
        resp = client.post(
            "/case/validate",
            json={
                "test_steps": "1.主叫摘机;2.拨号633001;3.被叫应答",
                "caller_number": "633000",
                "callee_number": "633001",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["mode"] == "step_preview"
        assert data["data"]["warnings"] == []
        assert data["data"]["summary"] == {}

    def test_validate_file_mode_still_works(self, client):
        # 既有文件校验语义不变（无新增 mode 键）
        cases = [make_valid_case("TC-VALID-002", "文件校验模式")]
        resp = client.post(
            "/case/validate",
            files={
                "file": ("test.json", json.dumps(cases).encode(), "application/json")
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "mode" not in data["data"]
        assert data["data"]["valid_count"] == 1

    def test_create_response_carries_step_warnings(self, client, created_case_ids):
        created = client.post(
            "/case/create",
            json=make_valid_case(_case_id(4), "步骤预检测试"),
        )
        assert created.status_code == 200
        assert created.json().get("success") is True, created.text
        data = created.json()["data"]
        created_case_ids.append(data["id"])
        # make_valid_case 的步骤无号码 → step_warnings 只含 warn 级 + summary
        warnings = data.get("step_warnings")
        assert warnings is not None
        assert all(w["severity"] == "warn" for w in warnings["warnings"])
        assert warnings["summary"]["call_without_callee"] >= 1

    def test_create_clean_steps_no_step_warnings(self, client, created_case_ids):
        payload = make_valid_case(_case_id(5), "无告警用例")
        payload["caller_number"] = "633000"
        payload["callee_number"] = "633001"
        payload["test_steps"] = "1.主叫摘机;2.拨号633001;3.被叫应答"
        created = client.post("/case/create", json=payload)
        assert created.status_code == 200
        assert created.json().get("success") is True, created.text
        data = created.json()["data"]
        created_case_ids.append(data["id"])
        assert data.get("step_warnings") is None

    def test_update_response_carries_step_warnings(self, client, created_case_ids):
        created = client.post(
            "/case/create",
            json=make_valid_case(_case_id(6), "更新预检测试"),
        )
        assert created.status_code == 200
        case_id = created.json()["data"]["id"]
        created_case_ids.append(case_id)

        resp = client.put(f"/case/update/{case_id}", json={"test_steps": "1.拨号"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        warnings = data["data"]["step_warnings"]
        assert warnings is not None
        assert warnings["summary"]["call_without_callee"] >= 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
