"""用例工作台 API：队列分桶、批量补断言、机器检查、批量批准。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routers import case_authoring, case_flow
from app.api.schemas import (
    AuthoringCaseIdsRequest,
    AuthoringDeriveRequest,
    FlowDeriveAssertionsRequest,
)
from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    ProtocolType,
    TestCase,
)
from app.services import flow_service
from app.services.flow_graph import parse_text

pytestmark = pytest.mark.unit

TEXT_NO_ASSERT = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.被叫489995应答；
6.双方通话30秒；
7.主叫489999挂机；
8.被叫489995挂机；"""

TEXT_WITH_ASSERT = TEXT_NO_ASSERT + "\n9.断言[cdr][required] 话单显示通话不少于25秒；"


def _case(index: int, **overrides) -> TestCase:
    data = dict(
        id=index,
        case_id=f"TC-WB-{index:03d}",
        case_name=f"工作台用例 {index}",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        protocol=ProtocolType.SIP,
        caller_number="489999",
        callee_number="489995",
        parameters={},
        status=CaseStatus.DRAFT,
        test_steps="1.拨号489995；",
    )
    data.update(overrides)
    return TestCase(**data)


def _flow_case(index: int, verify_method: str, text: str = TEXT_NO_ASSERT, **overrides) -> TestCase:
    case = _case(index, **overrides)
    flow_service.save_flow(case, parse_text(text, case=case))
    # save_flow 会按 compiled 断言重算 verify_method；补断言测试需要先有存量验证方式。
    case.verify_method = verify_method
    return case


def _repos(cases: list[TestCase]) -> MagicMock:
    repos = MagicMock()
    repos.test_case.list_all = AsyncMock(return_value=cases)
    repos.test_case.list_by_ids = AsyncMock(
        side_effect=lambda ids: [case for case in cases if case.id in ids]
    )
    repos.session.commit = AsyncMock()
    return repos


def _blocked_flow_case(index: int) -> TestCase:
    case = _flow_case(index, "CDR话单", text=TEXT_WITH_ASSERT)
    for node in case.steps["nodes"]:
        if node.get("type") == "action":
            node["action"] = "bogus_action"
            break
    return case


async def test_summary_buckets_counts_and_limits_items():
    cases = [
        _flow_case(1, "CDR话单"),                    # needs_assertion
        _flow_case(2, "CDR话单", text=TEXT_WITH_ASSERT),  # ready
        _blocked_flow_case(3),                       # blocked
        _case(4),                                    # needs_migration (text draft)
        _case(7, parameters={"blocked": True, "blocked_reason": "需要真实硬件插拔"}),  # manual
        _case(5, status=CaseStatus.ACTIVE),          # active
        _case(6, status=CaseStatus.DEPRECATED),      # deprecated
    ]
    repos = _repos(cases)

    resp = await case_authoring.authoring_summary(repos=repos, limit_per_bucket=1)

    counts = resp.data["counts"]
    assert counts["total"] == 7
    assert counts["needs_assertion"] == 1
    assert counts["ready"] == 1
    assert counts["blocked"] == 1
    assert counts["needs_migration"] == 1
    assert counts["manual"] == 1
    assert counts["active"] == 1
    assert counts["deprecated"] == 1
    assert len(resp.data["buckets"]["needs_assertion"]["items"]) == 1
    assert resp.data["buckets"]["needs_assertion"]["count"] == 1
    manual_item = resp.data["buckets"]["manual"]["items"][0]
    assert manual_item["case_id"] == "TC-WB-007"
    assert manual_item["blocked_reason"] == "需要真实硬件插拔"


async def test_manual_bucket_accepts_case_kind_marker_without_blocked_flag():
    case = _case(8, parameters={"case_kind": "manual"})
    repos = _repos([case])

    resp = await case_authoring.authoring_summary(repos=repos, limit_per_bucket=50)

    assert resp.data["counts"]["manual"] == 1
    assert resp.data["counts"]["needs_migration"] == 0
    assert resp.data["buckets"]["manual"]["items"][0]["blocked_reason"] == "已标注为人工用例（无阻断说明）"


async def test_derive_assertions_apply_updates_case_and_commits_once():
    case = _flow_case(1, "CDR话单")
    repos = _repos([case])
    request = AuthoringDeriveRequest(case_ids=[1], apply=True)

    resp = await case_authoring.authoring_derive_assertions(request, repos)

    assert resp.data["summary"]["ok"] == 1
    assert resp.data["summary"]["added"] == 1
    assert any(node.get("type") == "assertion" for node in case.steps["nodes"])
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    repos.session.commit.assert_awaited_once()


async def test_derive_assertions_dry_run_does_not_commit():
    case = _flow_case(1, "CDR话单")
    repos = _repos([case])
    request = AuthoringDeriveRequest(case_ids=[1], apply=False)

    resp = await case_authoring.authoring_derive_assertions(request, repos)

    assert resp.data["applied"] is False
    assert not any(node.get("type") == "assertion" for node in case.steps["nodes"])
    repos.session.commit.assert_not_awaited()


async def test_machine_check_flags_approvable_and_blocked():
    ready = _flow_case(1, "CDR话单", text=TEXT_WITH_ASSERT)
    blocked = _blocked_flow_case(2)
    repos = _repos([ready, blocked])
    request = AuthoringCaseIdsRequest(case_ids=[1, 2])

    resp = await case_authoring.authoring_machine_check(request, repos)

    results = {item["id"]: item for item in resp.data["results"]}
    assert results[1]["approvable"] is True
    assert results[1]["block_count"] == 0
    assert results[2]["approvable"] is False
    assert results[2]["block_count"] > 0
    assert resp.data["summary"]["approvable"] == 1
    repos.session.commit.assert_not_awaited()


async def test_bulk_approve_rejects_blocked_and_approves_ready():
    ready = _flow_case(1, "CDR话单", text=TEXT_WITH_ASSERT)
    blocked = _blocked_flow_case(2)
    repos = _repos([ready, blocked])
    request = AuthoringCaseIdsRequest(case_ids=[1, 2])

    resp = await case_authoring.authoring_approve(request, repos)

    results = {item["id"]: item for item in resp.data["results"]}
    assert results[1]["ok"] is True
    assert ready.spec_review_status == "approved"
    assert ready.status == CaseStatus.ACTIVE
    assert results[2]["ok"] is False
    assert results[2]["error"]
    assert blocked.status == CaseStatus.REVIEW
    assert resp.data["summary"] == {"total": 2, "approved": 1, "rejected": 1}
    repos.session.commit.assert_awaited_once()


async def test_bulk_approve_rejects_flow_without_assertion():
    case = _flow_case(1, "CDR话单")
    repos = _repos([case])
    request = AuthoringCaseIdsRequest(case_ids=[1])

    resp = await case_authoring.authoring_approve(request, repos)

    assert resp.data["results"][0]["ok"] is False
    assert "断言" in resp.data["results"][0]["error"]
    assert case.status == CaseStatus.REVIEW
    repos.session.commit.assert_not_awaited()


async def test_bulk_approve_rejects_non_flow_case():
    case = _case(1)
    repos = _repos([case])
    request = AuthoringCaseIdsRequest(case_ids=[1])

    resp = await case_authoring.authoring_approve(request, repos)

    assert resp.data["results"][0]["ok"] is False
    assert "flow-v1" in resp.data["results"][0]["error"]


async def test_summary_bucket_keyword_filter_is_case_insensitive_and_keeps_counts():
    cases = [
        _case(1, case_id="TC-ALPHA-001", case_name="Alpha 呼叫"),
        _case(2, case_id="TC-BETA-002", case_name="Beta 呼叫", verify_method="CDR话单"),
        _case(
            3,
            case_id="TC-GAMMA-003",
            case_name="Gamma",
            parameters={"blocked": True, "blocked_reason": "需要真实 HARDWARE 插拔"},
        ),
        _case(4, case_id="TC-ACT-004", case_name="Active 呼叫", status=CaseStatus.ACTIVE),
    ]
    repos = _repos(cases)

    by_id = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        keyword="alpha",
        page=1,
        page_size=20,
    )
    migration = by_id.data["buckets"]["needs_migration"]
    assert [item["id"] for item in migration["items"]] == [1]
    assert migration["count"] == 2
    assert migration["filtered_count"] == 1
    assert by_id.data["filtered_count"] == 1
    assert by_id.data["bucket"] == "needs_migration"
    counts = by_id.data["counts"]
    assert counts["total"] == 4
    assert counts["needs_migration"] == 2
    assert counts["manual"] == 1
    assert counts["active"] == 1
    assert counts["deprecated"] == 0

    by_method = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        keyword="cdr",
        page=1,
        page_size=20,
    )
    assert [
        item["id"] for item in by_method.data["buckets"]["needs_migration"]["items"]
    ] == [2]

    by_reason = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="manual",
        keyword="hardware",
        page=1,
        page_size=20,
    )
    manual = by_reason.data["buckets"]["manual"]
    assert [item["id"] for item in manual["items"]] == [3]
    assert manual["filtered_count"] == 1
    assert manual["count"] == 1
    assert by_reason.data["counts"]["needs_migration"] == 2

    by_format = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        keyword="TEXT",
        page=1,
        page_size=20,
    )
    assert [item["id"] for item in by_format.data["buckets"]["needs_migration"]["items"]] == [1, 2]


async def test_summary_bucket_pagination_slices_requested_bucket():
    cases = [
        _case(index, case_id=f"TC-PAGE-{index:03d}", case_name=f"分页用例 {index}")
        for index in range(1, 6)
    ]
    repos = _repos(cases)

    resp = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        keyword="分页",
        page=2,
        page_size=2,
    )

    bucket = resp.data["buckets"]["needs_migration"]
    assert bucket["count"] == 5
    assert bucket["filtered_count"] == 5
    assert bucket["page"] == 2
    assert bucket["page_size"] == 2
    assert bucket["total_pages"] == 3
    assert [item["id"] for item in bucket["items"]] == [3, 4]
    assert resp.data["page"] == 2
    assert resp.data["page_size"] == 2
    assert resp.data["filtered_count"] == 5
    assert resp.data["counts"]["total"] == 5
    assert resp.data["counts"]["needs_migration"] == 5
    assert resp.data["limit_per_bucket"] == 50
    assert set(resp.data["buckets"]) == set(case_authoring.case_authoring_service.QUEUE_BUCKETS)

    last_page = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        page=3,
        page_size=2,
    )
    assert [item["id"] for item in last_page.data["buckets"]["needs_migration"]["items"]] == [5]

    beyond = await case_authoring.authoring_summary(
        repos=repos,
        limit_per_bucket=50,
        bucket="needs_migration",
        page=4,
        page_size=2,
    )
    assert beyond.data["buckets"]["needs_migration"]["items"] == []
    assert beyond.data["filtered_count"] == 5


def test_summary_rejects_invalid_bucket_and_page_params_with_422():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.deps import get_repos

    app = FastAPI()
    app.include_router(case_authoring.router)
    app.dependency_overrides[get_repos] = lambda: _repos([_case(1)])

    with TestClient(app) as client:
        bad_bucket = client.get("/authoring/summary", params={"bucket": "bogus"})
        bad_page = client.get(
            "/authoring/summary", params={"bucket": "needs_migration", "page": 0}
        )
        bad_size = client.get(
            "/authoring/summary", params={"bucket": "needs_migration", "page_size": 201}
        )
        ok = client.get(
            "/authoring/summary",
            params={"bucket": "needs_migration", "keyword": "tc", "page": 1, "page_size": 20},
        )

    assert bad_bucket.status_code == 422
    assert bad_page.status_code == 422
    assert bad_size.status_code == 422
    assert ok.status_code == 200
    assert ok.json()["data"]["buckets"]["needs_migration"]["filtered_count"] == 1


async def test_single_case_derive_assertions_endpoint_applies():
    case = _flow_case(1, "CDR话单")
    repos = _repos([case])
    repos.test_case.get = AsyncMock(return_value=case)
    request = FlowDeriveAssertionsRequest(apply=True)

    resp = await case_flow.derive_assertions_endpoint(1, request, repos)

    assert resp.data["added_count"] == 1
    assert resp.data["applied"] is True
    assert any(node.get("type") == "assertion" for node in case.steps["nodes"])
    assert case.spec_review_status == "ai_draft"
    repos.session.commit.assert_awaited_once()
