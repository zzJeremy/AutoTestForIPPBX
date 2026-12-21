"""测试方案 API 集成测试（live-service，默认跳过）

通过 HTTP 请求测试运行中的 API 服务（/api/plan 全链路：create→cases→preview→run→cleanup）。
显式设置：
    IPPBX_RUN_LIVE_API_TESTS=1
    IPPBX_API_URL=http://127.0.0.1:8003/api
    IPPBX_AUTH_USERNAME=<用户名>
    IPPBX_AUTH_PASSWORD=<密码>

run 用例不真正等批次跑完（提交成功即验证投递链路），批次由 /test 批次接口独立覆盖。
"""

import os
import time

import pytest

from tests._helpers import live_api_skip_mark, login_client

BASE_URL = os.getenv("IPPBX_API_URL", "http://localhost:8003/api")
# 时间驱动（0.1s 精度）：避免与库内既有/并行运行用例撞号；TC-PLN/TP-LIVETEST 为本文件专属命名空间
RUN_ID = int(time.time() * 10) % 900_000 + 100_000


def _plan_id() -> str:
    return f"TP-LIVETEST-{RUN_ID}"


def _case_id(offset: int = 0) -> str:
    # TC-PLN 前缀：与真实用例（TC-CALL/TC-SUP/...）命名空间隔离，避免撞号
    return f"TC-PLN-{RUN_ID + offset:06d}"


pytestmark = [
    pytest.mark.integration,
    live_api_skip_mark(BASE_URL),
]


@pytest.fixture(scope="module")
def client():
    yield from login_client(BASE_URL)


@pytest.fixture(scope="module")
def created_resources():
    """清理登记：方案（业务 ID）与用例（DB int id，/case/delete 按 id 删）"""
    return {"plans": [], "cases": []}


@pytest.fixture(scope="module", autouse=True)
def cleanup_live(client, created_resources):
    yield
    for plan_id in reversed(created_resources["plans"]):
        client.delete(f"/plan/delete/{plan_id}")
    for case_db_id in reversed(created_resources["cases"]):
        client.delete(f"/case/delete/{case_db_id}")


def make_valid_case(case_id=None, name="方案支撑用例"):
    return {
        "case_id": case_id or _case_id(),
        "case_name": name,
        "module": "基本呼叫",
        "priority": "P2",
        "case_type": "功能测试",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "caller_number": "633001",
        "callee_number": "633002",
        "test_steps": "1.主叫摘机;2.拨号633002;3.被叫应答",
        "verify_method": "SIP信令",
        "timeout_sec": 30,
        "status": "草稿",
    }


class TestPlanApi:
    """方案 CRUD + cases + preview + run 全链路"""

    def test_plan_full_lifecycle(self, client, created_resources):
        # 1. 创建两个支撑用例（草稿态，验证 preview 告警与 run 的 SKIPPED 语义）
        case_ids = []
        for i in range(2):
            resp = client.post("/case/create", json=make_valid_case(case_id=_case_id(i)))
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["success"], body
            case_id = body["data"]["case_id"]
            case_db_id = body["data"]["id"]
            case_ids.append(case_id)
            created_resources["cases"].append(case_db_id)

        # 2. 创建方案（静态两例 + 动态筛选基本呼叫）
        plan_id = _plan_id()
        resp = client.post("/plan/create", json={
            "plan_id": plan_id,
            "name": "回归冒烟方案-LIVE",
            "objective": "live API 全链路验证",
            "case_items": [{"case_id": case_ids[0], "note": "先打"}],
            "dynamic_filter": {"modules": ["基本呼叫"], "keyword": case_ids[1],
                               "statuses": ["草稿"]},  # 支撑用例保持草稿：run 时 worker 记 SKIPPED，不触真机
            "designer": "live-test",
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["success"], resp.text
        created_resources["plans"].append(plan_id)

        # 3. detail：cases 含 note，summary 告警未激活
        detail = client.get(f"/plan/detail/{plan_id}").json()["data"]
        assert [c["case_id"] for c in detail["cases"]] == [case_ids[0]]
        assert detail["cases"][0]["note"] == "先打"
        assert detail["summary"]["static_count"] == 1
        assert any("未激活" in w for w in detail["summary"]["warnings"])

        # 4. preview：静态 1 + 动态 1（keyword 命中第二例），total=2
        preview = client.post("/plan/preview", json={"plan_id": plan_id}).json()["data"]
        assert preview["total"] == 2
        assert preview["static_count"] == 1
        assert preview["dynamic_count"] == 1

        # 5. cases 全量替换为两例
        resp = client.put(f"/plan/cases/{plan_id}", json={
            "case_items": [{"case_id": cid} for cid in case_ids]
        })
        assert resp.status_code == 200 and resp.json()["success"], resp.text
        detail = client.get(f"/plan/detail/{plan_id}").json()["data"]
        assert [c["seq"] for c in detail["cases"]] == [1, 2]

        # 6. update 状态与目标
        resp = client.put(f"/plan/update/{plan_id}", json={
            "objective": "更新后的目标", "status": "已激活",
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "已激活"

        # 7. run：提交成功（草稿用例会由 worker 记 SKIPPED，不在本断言范围）
        resp = client.post("/plan/run", json={"plan_id": plan_id, "triggered_by": "live-test"})
        assert resp.status_code == 200, resp.text
        run_data = resp.json()["data"]
        assert run_data["plan_id"] == plan_id
        assert run_data["total_cases"] == 2
        assert run_data["batch_id"].startswith("EXEC-")

        # 8. 执行列表回显 plan_id
        status = client.get(f"/test/status/{run_data['batch_id']}")
        assert status.status_code == 200, status.text
        executions = client.get("/test/list", params={"keyword": run_data["batch_id"]}).json()["data"]["items"]
        assert executions and executions[0].get("plan_id") == plan_id

    def test_plan_conflict_and_404(self, client, created_resources):
        plan_id = _plan_id() + "-C"
        resp = client.post("/plan/create", json={"plan_id": plan_id, "name": "冲突方案"})
        assert resp.status_code == 200 and resp.json()["success"], resp.text
        created_resources["plans"].append(plan_id)

        dup = client.post("/plan/create", json={"plan_id": plan_id, "name": "重复"})
        assert dup.status_code == 409, dup.text

        missing = client.get("/plan/detail/TP-NOPE-9999")
        assert missing.status_code == 404

        empty_run = client.post("/plan/run", json={"plan_id": plan_id})
        assert empty_run.status_code == 400, empty_run.text
        body = empty_run.json()
        error_text = body.get("detail") or body.get("message") or ""
        assert "解析结果为空" in error_text

    def test_plan_dynamic_filter_validation(self, client):
        resp = client.post("/plan/create", json={
            "name": "非法筛选", "dynamic_filter": {"modules": ["不存在的模块"]},
        })
        assert resp.status_code == 400, resp.text
        body = resp.json()
        assert "非法值" in (body.get("detail") or body.get("message") or "")

        resp = client.post("/plan/create", json={
            "name": "未知键", "dynamic_filter": {"whatever": 1},
        })
        assert resp.status_code == 400, resp.text
