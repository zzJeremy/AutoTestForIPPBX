"""
测试用例管理 API — CRUD 端点
/api/case
"""

import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_repos, page_data
from app.api.schemas import (
    ApiResponse,
    CaseAutoFillData,
    CaseAutoFillRequest,
    CaseBatchStatusBlockedData,
    CaseBatchStatusSuccessData,
    CaseCreateSuccessData,
    CaseItem,
    CasePageData,
    CaseStepWarningsData,
    CaseValidationErrorsData,
    TestCaseCreate,
    TestCaseUpdate,
    ValidationError,
)
from app.engine.step_flow import validate_steps_structured as validate_structured_flow
from app.engine.step_preview import step_warnings_payload
from app.models.test_case import CaseStatus
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services.case_plan_service import case_spec_activation_blocked, is_case_spec
from app.services.case_service import (
    case_to_dict,
    convert_update_enums,
    merge_steps_structured,
    prepare_case_data,
    validate_case_fields,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["case"])

# flow-v1：图/列表/NL 三视图共用 IR（设计 docs/design/flowchart-steps-design.md）。
# 路由层只做格式识别与门禁，不 import flow 校验（校验由保存/导入接口负责）。
_FLOW_FORMAT = "flow-v1"


def _is_flow_case(steps) -> bool:
    return isinstance(steps, dict) and steps.get("format") == _FLOW_FORMAT


def _flow_activation_blocked(case, target_status) -> bool:
    """flow-v1 激活门禁：必须人工审批 approved 且有 required 证据。"""
    steps = getattr(case, "steps", None)
    if not _is_flow_case(steps):
        return False
    if getattr(target_status, "value", target_status) != CaseStatus.ACTIVE.value:
        return False
    if getattr(case, "spec_review_status", None) != "approved":
        return True
    compiled = steps.get("compiled")
    compiled = compiled if isinstance(compiled, dict) else {}
    evidence = compiled.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    return not (evidence.get("required") or [])


# SEC-011 修复：文件上传大小限制（10MB）
MAX_UPLOAD_SIZE = 10 * 1024 * 1024


# ---- 辅助函数（M10：逻辑在 app.services.case_service） ----

def _validate_case_fields(data: dict) -> list[ValidationError]:
    """校验用例字段，转换为 API 响应用的 ValidationError"""
    return [ValidationError(field=e.field, message=e.message) for e in validate_case_fields(data)]


async def _validate_device_bindings(repos: Repositories, data: dict) -> list[ValidationError]:
    """校验用例绑定的主叫/被叫设备存在（对呼对测）。"""
    errors: list[ValidationError] = []
    for key in ("caller_device_id", "callee_device_id"):
        value = data.get(key)
        if value in (None, ""):
            continue
        try:
            device_id = int(value)
        except (TypeError, ValueError):
            errors.append(ValidationError(field=key, message=f"设备 ID 非法: {value}"))
            continue
        device = await repos.device.get(device_id)
        if device is None:
            errors.append(ValidationError(field=key, message=f"绑定的设备不存在: {device_id}"))
    return errors


def _validate_steps_structured(steps_structured) -> list[ValidationError]:
    """结构化步骤深度校验（词汇表/when 语法/times 语义）。

    浅校验（容器形态）已在 validate_case_fields；深度规则依赖 app.engine.step_flow，
    API 层允许依赖 engine（分层规则见 tests/architecture/test_layering.py）。
    """
    if steps_structured is None:
        return []
    if not isinstance(steps_structured, list):
        return [ValidationError(field="steps_structured", message="必须为步骤对象数组")]
    return [
        ValidationError(field="steps_structured", message=m)
        for m in validate_structured_flow(steps_structured)
    ]


_case_to_response = case_to_dict
_prepare_create_data = prepare_case_data


# ---- 端点 ----

@router.get("/list", response_model=ApiResponse[CasePageData])
async def list_cases(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    keyword: Optional[str] = Query(None, description="关键词搜索"),
    module: Optional[str] = Query(None, description="所属模块"),
    priority: Optional[str] = Query(None, description="优先级"),
    status: Optional[str] = Query(None, description="用例状态"),
    case_type: Optional[str] = Query(None, description="用例类型"),
    device_model: Optional[str] = Query(None, description="设备型号"),
    protocol: Optional[str] = Query(None, description="协议类型"),
    scenario_id: Optional[str] = Query(None, description="场景模板 ID"),
    spec_review_status: Optional[str] = Query(None, description="场景评审状态"),
    include_deprecated: bool = Query(False, description="是否包含已废弃（默认隐藏旧用例）"),
    repos: Repositories = Depends(get_repos),
):
    """获取测试用例列表（支持复合过滤；默认隐藏已废弃用例）"""
    items, total = await repos.test_case.list_with_filters(
        page=page,
        page_size=page_size,
        keyword=keyword,
        module=module,
        priority=priority,
        status=status,
        case_type=case_type,
        device_model=device_model,
        protocol=protocol,
        scenario_id=scenario_id,
        spec_review_status=spec_review_status,
        include_deprecated=include_deprecated,
    )

    return ApiResponse(
        success=True,
        data=page_data(
            [_case_to_response(item) for item in items],
            total,
            page,
            page_size,
        ),
    )


@router.get("/detail/{case_id}", response_model=ApiResponse[CaseItem])
async def get_case_detail(
    case_id: int,
    repos: Repositories = Depends(get_repos),
):
    """获取测试用例详情（按 int id）"""
    test_case = await repos.test_case.get(case_id)
    if not test_case:
        raise HTTPException(status_code=404, detail="Test case not found")
    return ApiResponse(success=True, data=_case_to_response(test_case))


@router.get("/by-case-id/{case_id}", response_model=ApiResponse[CaseItem])
async def get_case_by_case_id(
    case_id: str,
    repos: Repositories = Depends(get_repos),
):
    """获取测试用例详情（按字符串 case_id）"""
    test_case = await repos.test_case.get_by_case_id_str(case_id)
    if not test_case:
        raise HTTPException(status_code=404, detail=f"Test case '{case_id}' not found")
    return ApiResponse(success=True, data=_case_to_response(test_case))


@router.post("/create", response_model=ApiResponse[CaseCreateSuccessData | CaseValidationErrorsData])
async def create_case(
    case: TestCaseCreate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """创建测试用例"""
    # 校验
    errors = _validate_case_fields(case.model_dump())
    errors.extend(_validate_steps_structured(case.steps_structured))
    errors.extend(await _validate_device_bindings(repos, case.model_dump()))
    if errors:
        return ApiResponse(success=False, message="校验失败", data={"errors": [e.model_dump() for e in errors]})

    # 检查 case_id 唯一
    existing = await repos.test_case.get_by_case_id_str(case.case_id)
    if existing:
        raise HTTPException(status_code=400, detail=f"用例ID '{case.case_id}' 已存在")

    # 创建（steps_structured → steps 存储格式 {"format":"structured-v1","steps":[...]}，不动 test_steps）
    data = _prepare_create_data(merge_steps_structured(case.model_dump()))
    if not data.get("create_date"):
        data["create_date"] = date.today().isoformat()
    if not data.get("update_date"):
        data["update_date"] = date.today().isoformat()

    test_case = await repos.test_case.create(**data)
    await repos.session.commit()

    logger.info(f"Test case created: {case.case_id} (id={test_case.id})")
    # 步骤预检（advisory，不阻断保存）：test_steps 非空时附带 warn 级提示
    response_data = {"case_id": case.case_id, "id": test_case.id}
    step_warnings = step_warnings_payload(
        case.test_steps or "",
        caller_number=case.caller_number,
        callee_number=case.callee_number,
    )
    if step_warnings:
        response_data["step_warnings"] = step_warnings
    return ApiResponse(
        success=True,
        message="Test case created",
        data=response_data
    )


@router.put("/update/{case_id}", response_model=ApiResponse[CaseStepWarningsData | CaseValidationErrorsData | None])
async def update_case(
    case_id: int,
    case: TestCaseUpdate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """更新测试用例"""
    existing = await repos.test_case.get(case_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Test case not found")

    update_data = case.model_dump(exclude_unset=True)

    if is_case_spec(existing.steps) and "steps_structured" in update_data:
        incoming_ss = update_data.get("steps_structured")
        if incoming_ss != getattr(existing, "steps_structured", None):
            raise HTTPException(
                status_code=409,
                detail="case-spec-v2 用例不能通过 steps_structured 覆盖，请使用 /plan/apply 或 /spec/preview",
            )
        update_data.pop("steps_structured", None)
    if _is_flow_case(existing.steps) and "steps_structured" in update_data:
        incoming_ss = update_data.get("steps_structured")
        if incoming_ss != getattr(existing, "steps_structured", None):
            raise HTTPException(
                status_code=409,
                detail="flow-v1 用例不能通过 steps_structured 覆盖，请使用 /api/case/{id}/flow 维护流程图",
            )
        update_data.pop("steps_structured", None)
    if _is_flow_case(existing.steps) and "test_steps" in update_data:
        # flow 模式下 test_steps 由流程图渲染维护（C3 一致性），直接改写会破坏 SSOT。
        if (update_data.get("test_steps") or "") != (existing.test_steps or ""):
            raise HTTPException(
                status_code=409,
                detail="flow-v1 用例的测试步骤由流程图渲染维护，请使用 /api/case/{id}/flow/sync-text",
            )
        # 值未变化（通用编辑表单会回传全量字段）时静默忽略，避免阻断其他字段保存
        update_data.pop("test_steps", None)

    # 结构化步骤深度校验（steps_structured 显式提供时）
    steps_errors = _validate_steps_structured(update_data.get("steps_structured"))
    device_errors = await _validate_device_bindings(repos, update_data)
    if steps_errors or device_errors:
        return ApiResponse(
            success=False,
            message="校验失败",
            data={
                "errors": [
                    e.model_dump() for e in [*steps_errors, *device_errors]
                ]
            },
        )

    # 转换枚举值（无效值保持原样）
    convert_update_enums(update_data)

    if case_spec_activation_blocked(existing, update_data.get("status", existing.status)):
        raise HTTPException(
            status_code=409,
            detail="case-spec-v2 必须先人工审批为 approved，才能激活",
        )
    if _flow_activation_blocked(existing, update_data.get("status", existing.status)):
        raise HTTPException(
            status_code=409,
            detail="flow-v1 必须先人工审批为 approved 且编译快照含 required 证据，才能激活",
        )

    # steps_structured → steps 存储格式（不动 test_steps）；显式清空请发送 []（空数组）
    merge_steps_structured(update_data)

    # 更新修改日期
    update_data["update_date"] = date.today().isoformat()

    # 步骤预检（advisory，不阻断保存）：本次更新携带非空 test_steps 时，
    # 用"更新值优先、未更新字段取现值"的号码做 dry-run，warn 级提示随响应返回
    step_warnings = None
    if str(update_data.get("test_steps") or "").strip():
        step_warnings = step_warnings_payload(
            update_data["test_steps"],
            caller_number=update_data.get("caller_number", existing.caller_number),
            callee_number=update_data.get("callee_number", existing.callee_number),
            parameters=existing.parameters,
        )

    await repos.test_case.update(case_id, **update_data)
    await repos.session.commit()

    logger.info(f"Test case updated: {case_id}")
    return ApiResponse(
        success=True,
        message="Test case updated",
        data={"step_warnings": step_warnings} if step_warnings else None,
    )


@router.delete("/delete/{case_id}", response_model=ApiResponse[None])
async def delete_case(
    case_id: int,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """删除测试用例"""
    deleted = await repos.test_case.delete(case_id)
    await repos.session.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="Test case not found")

    logger.info(f"Test case deleted: {case_id}")
    return ApiResponse(success=True, message="Test case deleted")


@router.post("/batch-status", response_model=ApiResponse[CaseBatchStatusSuccessData | CaseBatchStatusBlockedData])
async def batch_update_status(
    ids: list[int],
    status: str = Query(..., description="目标状态"),
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """批量更新用例状态"""
    # 校验状态值
    try:
        CaseStatus(status)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"无效状态: {status}")

    if status == CaseStatus.ACTIVE.value:
        cases = await repos.test_case.list_by_ids(ids)
        blocked = [
            case.case_id
            for case in cases
            if case_spec_activation_blocked(case, status)
            or _flow_activation_blocked(case, status)
        ]
        if blocked:
            return ApiResponse(
                success=False,
                message="存在未审批或缺少 required 证据的用例，不能批量激活",
                data={"blocked_case_ids": blocked},
            )

    count = await repos.test_case.batch_update_status(ids, status)
    await repos.session.commit()
    return ApiResponse(success=True, message=f"已更新 {count} 条用例状态", data={"updated": count})


@router.post("/auto-fill-numbers", response_model=ApiResponse[CaseAutoFillData])
async def auto_fill_numbers(
    payload: CaseAutoFillRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """按目标被测设备自动填充用例主叫/被叫号码与出局字冠（换设备免手改）。

    - 号码取自设备 ippbx 库（num_list，未闭塞且有可注册账号），排他分配；
    - 中继/路由类用例被叫优先使用出局字冠（route_list.dial_rule）；
    - 同时写 caller_device_id 绑定；解析明细随响应返回。
    """
    device = await repos.device.get(payload.device_id)
    if not device:
        raise HTTPException(status_code=404, detail=f"Device {payload.device_id} not found")

    try:
        credentials = repos.device.decrypt_credentials(
            device, include_sip=False, include_web=False, include_db=True
        )
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"设备数据库凭据不可用，请到设备管理重新保存数据库密码: {exc}",
        ) from exc

    from app.services.case_number_autofill import auto_fill_case_numbers

    try:
        result = await auto_fill_case_numbers(
            repos,
            device,
            credentials,
            case_ids=payload.case_ids,
            overwrite=payload.overwrite,
            fill_prefix=payload.fill_prefix,
            length=payload.length,
        )
    except Exception as exc:
        logger.exception("Failed to auto-fill case numbers")
        raise HTTPException(status_code=500, detail=f"自动填充失败: {exc}") from exc

    return ApiResponse(
        success=True,
        message=f"自动填充完成：{len(result['filled'])} 条填充，{len(result['skipped'])} 条跳过",
        data=result,
    )
