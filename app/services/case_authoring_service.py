"""用例工作台：批量派生断言 / 机器检查 / 批量批准 / 作者队列。

服务边界：
- 所有「能否批准」的判断复用 ``flow_graph.validate.validate_flow``（C1~C12），
  工作台不新增判据；
- 批量操作逐条返回结果，单条失败不中断整批；
- 只有「0 阻断 + 至少 1 个断言」的 flow 用例才允许批量批准，且审批仍走
  ``flow_service.review_action``（与单条审批同一门禁）。

设计：``docs/design/case-authoring-v3.md``。
"""

from __future__ import annotations

import copy
import json
from collections import OrderedDict
from typing import Any, Iterable

from sqlalchemy import select

from app.models.test_case import CaseStatus, TestCase
from app.services import flow_service
from app.services.flow_graph import (
    ir_digest,
    is_flow,
    issues_payload,
    render_text,
    validate_flow,
)
from app.services.flow_graph.model import source_marks

# 机器检查是纯派生结果：列表/工作台刷新会反复扫描同一批 flow。
# 以用例内容摘要为键缓存，内容变化（IR/验证方式/状态）自动失效。
_INSPECT_CACHE: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
_INSPECT_CACHE_MAX = 4096


def _inspect_key(case: Any, flow: dict[str, Any]) -> tuple:
    status = getattr(case, "status", None)
    params = getattr(case, "parameters", None) or {}
    return (
        getattr(case, "id", None) or id(case),
        ir_digest(flow),
        source_marks(flow),
        str(getattr(case, "verify_method", None) or ""),
        str(getattr(status, "value", status) or ""),
        str(getattr(case, "spec_review_status", None) or ""),
        str(getattr(case, "caller_number", None) or ""),
        str(getattr(case, "callee_number", None) or ""),
        json.dumps(params, ensure_ascii=False, sort_keys=True, default=str),
    )

QUEUE_BUCKETS: tuple[str, ...] = (
    "needs_migration",
    "manual",
    "needs_assertion",
    "blocked",
    "ready",
    "active",
    "deprecated",
)

#: 用例 ``parameters`` 里的分类标记：``case_kind=manual`` 或 ``blocked=true``
#: 表示「已确认不可自动化」，工作台不再把它算作待迁移，避免反复自动迁移
#: 生成看似可执行的假流程（设计 §5、case-scenario-redesign §9 L4）。
MANUAL_CASE_KIND = "manual"


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status) or "")


def case_format(case: Any) -> str:
    """返回用例步骤格式：flow-v1 / structured-v1 / case-spec-v2 / text。"""
    steps = getattr(case, "steps", None)
    if is_flow(steps):
        return "flow-v1"
    if isinstance(steps, dict):
        fmt = steps.get("format")
        if fmt:
            return str(fmt)
        return "structured-v1"
    if isinstance(steps, list):
        return "structured-v1"
    return "text"


def _assertion_count(flow: dict[str, Any] | None) -> int:
    if not isinstance(flow, dict):
        return 0
    return sum(
        1
        for node in flow.get("nodes") or []
        if isinstance(node, dict) and node.get("type") == "assertion"
    )


def _compile_issue(exc: Exception) -> dict[str, Any]:
    return {
        "rule": "compile",
        "level": "block",
        "message": str(exc),
        "node_id": None,
        "fix": None,
    }


def inspect_case(case: Any) -> dict[str, Any]:
    """机器检查单条用例（不落库）。

    返回 ``assertion_count / block_count / warn_count / block / warn /
    approvable / prepared / error``。flow 用例会重新编译一次，避免旧 ``compiled``
    快照掩盖结构问题；非 flow 用例不做迁移判断，``approvable`` 恒为 False。
    """
    flow = flow_service.read_flow(case)
    if flow is None:
        return {
            "format": case_format(case),
            "is_flow": False,
            "assertion_count": 0,
            "block_count": 0,
            "warn_count": 0,
            "block": [],
            "warn": [],
            "approvable": False,
            "reason": "not_flow",
            "prepared": None,
        }

    cache_key = _inspect_key(case, flow)
    cached = _INSPECT_CACHE.get(cache_key)
    if cached is not None:
        _INSPECT_CACHE.move_to_end(cache_key)
        return copy.deepcopy(cached)

    assertion_count = _assertion_count(flow)
    try:
        prepared = flow_service.prepare_flow(case, flow, apply_auto=False)
        text = render_text(prepared, case=case)
        payload = issues_payload(validate_flow(prepared, case=case, test_steps=text, rendered=text))
    except Exception as exc:  # noqa: BLE001 - 单条用例的编译/结构异常要报给工作台
        issue = _compile_issue(exc)
        return {
            "format": "flow-v1",
            "is_flow": True,
            "assertion_count": assertion_count,
            "block_count": 1,
            "warn_count": 0,
            "block": [issue],
            "warn": [],
            "approvable": False,
            "reason": str(exc),
            "prepared": None,
        }

    block = payload.get("block") or []
    warn = payload.get("warn") or []
    approvable = bool(not block and assertion_count > 0)
    result = {
        "format": "flow-v1",
        "is_flow": True,
        "assertion_count": assertion_count,
        "block_count": len(block),
        "warn_count": len(warn),
        "block": block,
        "warn": warn,
        "approvable": approvable,
        "reason": "" if approvable else ("no_assertion" if assertion_count == 0 else "blocked"),
        "prepared": prepared,
    }
    _INSPECT_CACHE[cache_key] = copy.deepcopy(result)
    if len(_INSPECT_CACHE) > _INSPECT_CACHE_MAX:
        _INSPECT_CACHE.popitem(last=False)
    return result


def _queue_item(case: Any, info: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": getattr(case, "id", None),
        "case_id": getattr(case, "case_id", None),
        "case_name": getattr(case, "case_name", None),
        "format": info["format"],
        "status": _status_value(getattr(case, "status", None)),
        "review_status": getattr(case, "spec_review_status", None),
        "assertion_count": info["assertion_count"],
        "block_count": info["block_count"],
        "warn_count": info["warn_count"],
        "verify_method": getattr(case, "verify_method", None),
        "approvable": info["approvable"],
        "blocked_reason": manual_reason(case),
    }


def manual_reason(case: Any) -> str:
    """人工/不可自动化原因；空字符串表示不是人工用例。

    历史迁移补丁把不可自动化用例标在 ``parameters`` 里
    （``blocked=true`` + ``blocked_reason``）。这里集中解释该标记，
    工作台与批量操作共用，避免各处分叉。
    """
    parameters = getattr(case, "parameters", None)
    if not isinstance(parameters, dict):
        return ""
    if parameters.get("case_kind") != MANUAL_CASE_KIND and parameters.get("blocked") is not True:
        return ""
    return str(parameters.get("blocked_reason") or "").strip() or "已标注为人工用例（无阻断说明）"


def is_manual_case(case: Any) -> bool:
    return bool(manual_reason(case))


def _bucket_for(case: Any, info: dict[str, Any]) -> str:
    status = _status_value(getattr(case, "status", None))
    if status == CaseStatus.DEPRECATED.value:
        return "deprecated"
    if status == CaseStatus.ACTIVE.value:
        return "active"
    if info["format"] == "flow-v1":
        if info["assertion_count"] == 0:
            return "needs_assertion"
        if info["block_count"] > 0:
            return "blocked"
        if str(getattr(case, "spec_review_status", None) or "") != "approved":
            return "ready"
        return "active"
    if is_manual_case(case):
        return "manual"
    return "needs_migration"


async def _all_cases(repos: Any) -> list[Any]:
    lister = getattr(repos.test_case, "list_all", None)
    if lister is not None:
        return list(await lister())
    result = await repos.session.execute(select(TestCase))
    return list(result.scalars().all())


def _item_matches_keyword(item: dict[str, Any], needle: str) -> bool:
    """不区分大小写的关键词匹配：case_id/名称/验证方式/格式/说明。"""
    fields = ("case_id", "case_name", "verify_method", "blocked_reason", "format")
    haystack = " ".join(str(item.get(name) or "") for name in fields).casefold()
    return needle in haystack


def _filter_items(items: list[dict[str, Any]], keyword: str) -> list[dict[str, Any]]:
    needle = str(keyword or "").strip().casefold()
    if not needle:
        return list(items)
    return [item for item in items if _item_matches_keyword(item, needle)]


async def build_queue(
    repos: Any,
    limit_per_bucket: int = 50,
    *,
    bucket: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int | None = None,
) -> dict[str, Any]:
    """构建作者队列：全量分桶 + 每桶限量条目。

    指定 ``bucket`` 时，计数仍按全量计算（卡片/页签不因筛选变化），仅对该桶
    应用关键词过滤与分页；未指定时保持原有 ``limit_per_bucket`` 截断行为。
    """
    if bucket is not None and bucket not in QUEUE_BUCKETS:
        raise ValueError(f"无效的 bucket：{bucket}")
    limit = min(200, max(1, int(limit_per_bucket or 50)))
    resolved_page = max(1, int(page or 1))
    resolved_page_size = min(200, max(1, int(page_size or limit)))
    keyword_text = str(keyword or "").strip()

    cases = await _all_cases(repos)

    buckets: dict[str, list[dict[str, Any]]] = {name: [] for name in QUEUE_BUCKETS}
    for case in cases:
        info = inspect_case(case) if is_flow(getattr(case, "steps", None)) else {
            "format": case_format(case),
            "assertion_count": 0,
            "block_count": 0,
            "warn_count": 0,
            "approvable": False,
        }
        buckets[_bucket_for(case, info)].append(_queue_item(case, info))

    counts = {"total": len(cases)}
    items: dict[str, dict[str, Any]] = {}
    for name in QUEUE_BUCKETS:
        bucket_items = buckets[name]
        counts[name] = len(bucket_items)
        filtered = _filter_items(bucket_items, keyword_text)
        if name == bucket:
            filtered_count = len(filtered)
            start = (resolved_page - 1) * resolved_page_size
            sliced = filtered[start:start + resolved_page_size]
            total_pages = (
                (filtered_count + resolved_page_size - 1) // resolved_page_size
                if filtered_count
                else 0
            )
            items[name] = {
                "count": len(bucket_items),
                "filtered_count": filtered_count,
                "page": resolved_page,
                "page_size": resolved_page_size,
                "total_pages": total_pages,
                "items": sliced,
            }
        else:
            items[name] = {
                "count": len(bucket_items),
                "filtered_count": len(filtered),
                "items": filtered[:limit],
            }

    filtered_total = items[bucket]["filtered_count"] if bucket is not None else None
    return {
        "counts": counts,
        "buckets": items,
        "limit_per_bucket": limit,
        "bucket": bucket,
        "keyword": keyword_text,
        "page": resolved_page,
        "page_size": resolved_page_size,
        "filtered_count": filtered_total,
    }


async def _load_cases(repos: Any, case_ids: Iterable[int]) -> dict[int, Any]:
    ids = list(dict.fromkeys(int(item) for item in case_ids))
    if not ids:
        return {}
    list_by_ids = getattr(repos.test_case, "list_by_ids", None)
    if list_by_ids is not None:
        rows = await list_by_ids(ids)
    else:
        rows = []
        for case_id in ids:
            case = await repos.test_case.get(case_id)
            if case is not None:
                rows.append(case)
    return {int(getattr(case, "id", 0)): case for case in rows}


def _failure(case: Any, case_id: int, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": case_id,
        "case_id": getattr(case, "case_id", None),
        "ok": False,
        "error": message,
        **extra,
    }


async def bulk_derive_assertions(
    repos: Any, case_ids: Iterable[int], apply: bool = False
) -> dict[str, Any]:
    """批量补断言；逐条结果，单条失败不影响其他用例。"""
    ids = [int(item) for item in case_ids]
    cases = await _load_cases(repos, ids)
    results: list[dict[str, Any]] = []
    for case_id in ids:
        case = cases.get(case_id)
        if case is None:
            results.append({"id": case_id, "ok": False, "error": "用例不存在"})
            continue
        try:
            result = flow_service.derive_assertions(case, apply=apply)
        except Exception as exc:  # noqa: BLE001 - 批量操作必须隔离单条异常
            results.append(_failure(case, case_id, str(exc)))
            continue
        results.append({
            "id": case_id,
            "case_id": getattr(case, "case_id", None),
            "ok": True,
            "applied": bool(apply),
            "added": result["added"],
            "added_count": result["added_count"],
            "block_count": result["issues"]["blocking"],
            "warn_count": len(result["issues"].get("warn") or []),
            "skipped": result.get("skipped") or [],
        })

    if apply and any(item.get("ok") for item in results):
        await repos.session.commit()

    ok_count = sum(1 for item in results if item.get("ok"))
    return {
        "applied": bool(apply),
        "results": results,
        "summary": {
            "total": len(results),
            "ok": ok_count,
            "failed": len(results) - ok_count,
            "added": sum(int(item.get("added_count") or 0) for item in results),
        },
    }


async def bulk_machine_check(repos: Any, case_ids: Iterable[int]) -> dict[str, Any]:
    """批量机器检查：逐条返回 block/warn 与是否可批准。"""
    ids = [int(item) for item in case_ids]
    cases = await _load_cases(repos, ids)
    results: list[dict[str, Any]] = []
    for case_id in ids:
        case = cases.get(case_id)
        if case is None:
            results.append({"id": case_id, "ok": False, "error": "用例不存在"})
            continue
        info = inspect_case(case)
        results.append({
            "id": case_id,
            "case_id": getattr(case, "case_id", None),
            "ok": True,
            "format": info["format"],
            "assertion_count": info["assertion_count"],
            "block_count": info["block_count"],
            "warn_count": info["warn_count"],
            "approvable": info["approvable"],
            "reason": info["reason"],
            "block": info["block"],
            "warn": info["warn"],
        })
    return {
        "results": results,
        "summary": {
            "total": len(results),
            "approvable": sum(1 for item in results if item.get("approvable")),
            "blocked": sum(1 for item in results if item.get("block_count")),
        },
    }


async def bulk_approve(repos: Any, case_ids: Iterable[int]) -> dict[str, Any]:
    """批量批准：只处理 0 阻断且至少 1 个断言的 flow 用例。

    批准前先按最新 IR 重编译落库（保证 ``compiled`` 与 ``test_steps`` 同步），
    再调用 ``flow_service.review_action("approve")``，与单条审批同一门禁。
    """
    ids = [int(item) for item in case_ids]
    cases = await _load_cases(repos, ids)
    results: list[dict[str, Any]] = []

    def _reject(case: Any, case_id: int, error: str, **extra: Any) -> None:
        results.append(_failure(case, case_id, error, **extra))

    for case_id in ids:
        case = cases.get(case_id)
        if case is None:
            results.append({"id": case_id, "ok": False, "error": "用例不存在"})
            continue
        info = inspect_case(case)
        if not info["is_flow"]:
            _reject(case, case_id, "不是 flow-v1 用例，批量批准只接受流程用例")
            continue
        if info["assertion_count"] <= 0:
            _reject(case, case_id, "没有断言节点，不能批准")
            continue
        if info["block_count"] > 0 or info["prepared"] is None:
            messages = [str(item.get("message")) for item in (info["block"] or [])[:5]]
            _reject(
                case, case_id,
                "存在阻断项：" + "；".join(messages) if messages else "存在阻断项",
                block=info["block"],
            )
            continue
        try:
            flow_service.save_flow(case, info["prepared"], apply_auto=False)
            flow_service.review_action(case, "approve", note="用例工作台批量批准", by="workbench")
        except Exception as exc:  # noqa: BLE001 - 逐条隔离
            _reject(case, case_id, str(exc))
            continue
        results.append({
            "id": case_id,
            "case_id": getattr(case, "case_id", None),
            "ok": True,
            "status": "approved",
            "review_status": getattr(case, "spec_review_status", None),
            "case_status": _status_value(getattr(case, "status", None)),
        })

    approved = sum(1 for item in results if item.get("ok"))
    if approved:
        await repos.session.commit()
    return {
        "results": results,
        "summary": {
            "total": len(results),
            "approved": approved,
            "rejected": len(results) - approved,
        },
    }


__all__ = [
    "MANUAL_CASE_KIND",
    "QUEUE_BUCKETS",
    "build_queue",
    "bulk_approve",
    "bulk_derive_assertions",
    "bulk_machine_check",
    "case_format",
    "inspect_case",
    "is_manual_case",
    "manual_reason",
]
