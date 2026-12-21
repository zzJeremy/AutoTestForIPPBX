"""
测试用例管理 API — 导入导出/模板/校验 端点
/api/case
"""

import io
import json
import logging
import os
import tempfile
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from app.api.deps import get_repos
from app.api.schemas import (
    ApiResponse,
    CaseValidateFileData,
    ImportDryRunData,
    ImportResultData,
    ImportValidationFailureData,
    StepPreviewData,
)
from app.models.test_case import (
    AccessMode,
    BoardType,
    CaseStatus,
    CaseType,
    DeviceModel,
    DtmfMode,
    InterfaceType,
    Module,
    Priority,
    ProtocolType,
    TrunkDirection,
    YesNo,
)
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services.case_service import (
    attach_device_bindings,
)
from app.services.case_service import (
    prepare_case_data as _prepare_create_data,
)
from app.services.testcase_io import (
    generate_template,
    import_excel,
    serialize_cases,
    validate_cases_detailed,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["case"])


# SEC-011 修复：文件上传大小限制（10MB）
MAX_UPLOAD_SIZE = 10 * 1024 * 1024


_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(content: bytes, filename: str, extra_headers: dict | None = None) -> StreamingResponse:
    """构造 xlsx 附件下载响应（模板/导出共用）。"""
    return StreamingResponse(
        io.BytesIO(content),
        media_type=_XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            **(extra_headers or {}),
        },
    )


def _format_validation_errors(errors) -> list[dict]:
    formatted = []
    for error in errors:
        if isinstance(error, dict):
            formatted.append({
                "row": error.get("row"),
                "field": error.get("field", ""),
                "message": error.get("message", ""),
            })
        else:
            formatted.append({"row": None, "field": "", "message": str(error)})
    return formatted


@router.get("/template")
async def download_template():
    """下载 Excel 模板"""
    try:
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
            tmp_path = tmp.name

        generate_template(tmp_path)

        with open(tmp_path, 'rb') as f:
            content = f.read()

        os.unlink(tmp_path)

        return _xlsx_response(content, "IPPBX_testcase_template.xlsx")
    except Exception:
        logger.exception("Failed to generate template")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/import", response_model=ApiResponse[ImportValidationFailureData | ImportDryRunData | ImportResultData])
async def import_cases(
    file: UploadFile = File(...),
    dry_run: int = Query(0, description="仅校验不入库"),
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """导入测试用例（Excel/JSON）"""
    try:
        content = await file.read()

        # SEC-011 修复：检查上传文件大小，超限返回 413
        if len(content) > MAX_UPLOAD_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"File too large: {len(content)} bytes (max {MAX_UPLOAD_SIZE} bytes)",
            )

        if file.filename.endswith('.json'):
            return await _import_json(content, dry_run, repos)
        elif file.filename.endswith('.xlsx'):
            return await _import_excel(content, dry_run, repos)
        else:
            raise HTTPException(status_code=400, detail="支持 .json 或 .xlsx 格式")

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to import test cases")
        raise HTTPException(status_code=500, detail="internal error")


async def _import_json(content: bytes, dry_run: int, repos: Repositories) -> ApiResponse:
    """导入 JSON 格式"""
    data = json.loads(content)
    return await _import_cases(data if isinstance(data, list) else [data], dry_run, repos)


async def _import_excel(content: bytes, dry_run: int, repos: Repositories) -> ApiResponse:
    """导入 Excel 格式"""
    with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    try:
        cases = import_excel(tmp_path)
    finally:
        os.unlink(tmp_path)
    return await _import_cases(cases, dry_run, repos)


async def _import_cases(cases: list[dict], dry_run: int, repos: Repositories) -> ApiResponse:
    """JSON/Excel 共用的校验 + 入库流程（校验失败整批拒绝，避免半成品落库）。"""
    device_errors = await attach_device_bindings(repos.device, cases)
    existing = await _existing_cases(repos, cases)
    errors = validate_cases_detailed(cases, existing=existing) + device_errors
    if errors:
        return ApiResponse(
            success=False,
            message=f"校验失败: {len(errors)} 个错误",
            data={"errors": _format_validation_errors(errors)},
        )

    if dry_run:
        return ApiResponse(success=True, message="校验通过", data={"valid": len(cases)})

    today = date.today().isoformat()
    success_count = 0
    import_errors = []
    for i, item in enumerate(cases):
        try:
            known = existing.get(str(item.get("case_id", "")))
            if known is not None:
                update_data = _prepare_create_data(item)
                update_data["update_date"] = today
                await repos.test_case.update(known.id, **update_data)
            else:
                create_data = _prepare_create_data(item)
                if not create_data.get("create_date"):
                    create_data["create_date"] = today
                if not create_data.get("update_date"):
                    create_data["update_date"] = today
                await repos.test_case.create(**create_data)
            success_count += 1
        except Exception as e:
            import_errors.append({"row": i + 1, "message": str(e)})

    await repos.session.commit()
    return ApiResponse(
        success=True,
        message=f"导入完成: {success_count} 成功, {len(import_errors)} 失败",
        data={"success_count": success_count, "failed_count": len(import_errors), "errors": import_errors}
    )


async def _existing_cases(repos: Repositories, cases: list[dict]) -> dict:
    """按 case_id 预取已存在用例，供导入校验判断"纯文本覆盖 flow"等场景。

    返回的映射同时供入库阶段复用，避免同一批用例再逐条重查（原实现查两遍）。
    """
    existing: dict = {}
    for item in cases:
        case_id = str(item.get("case_id") or "").strip()
        if not case_id or case_id in existing:
            continue
        row = await repos.test_case.get_by_case_id_str(case_id)
        if row is not None:
            existing[case_id] = row
    return existing


@router.get("/export")
async def export_cases(
    keyword: Optional[str] = Query(None),
    module: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    case_type: Optional[str] = Query(None),
    device_model: Optional[str] = Query(None),
    protocol: Optional[str] = Query(None),
    scenario_id: Optional[str] = Query(None),
    spec_review_status: Optional[str] = Query(None),
    include_spec: bool = Query(False, description="末尾追加场景元数据与完整 case-spec"),
    format: str = Query("excel", description="导出格式：excel/json"),
    repos: Repositories = Depends(get_repos),
):
    """导出测试用例为 Excel 或 JSON；默认保持旧 32 字段模板。"""
    export_format = format.lower()
    if export_format not in {"excel", "json"}:
        raise HTTPException(status_code=400, detail="format 仅支持 excel 或 json")
    try:
        from app.services.testcase_io import export_excel

        items, _ = await repos.test_case.list_with_filters(
            page=1, page_size=10000,
            keyword=keyword, module=module, priority=priority,
            status=status, case_type=case_type, device_model=device_model,
            protocol=protocol, scenario_id=scenario_id,
            spec_review_status=spec_review_status,
        )

        # 转换为模板格式（设备绑定为名称列，导出前建 id→name 映射）
        all_devices, _device_total = await repos.device.list(page=1, page_size=500)
        device_names = {d.id: d.name for d in all_devices}
        cases = []
        for item in items:
            cases.append({
                "case_id": item.case_id,
                "case_name": item.case_name,
                "module": item.module.value if isinstance(item.module, Module) else item.module,
                "sub_function": item.sub_function or "",
                "req_product_id": item.req_product_id or "",
                "req_test_id": item.req_test_id or "",
                "priority": item.priority.value if isinstance(item.priority, Priority) else item.priority,
                "case_type": item.case_type.value if isinstance(item.case_type, CaseType) else item.case_type,
                "device_model": item.device_model.value if isinstance(item.device_model, DeviceModel) else item.device_model,
                "board_type": item.board_type.value if isinstance(item.board_type, BoardType) else (item.board_type or ""),
                "caller_interface": item.caller_interface.value if isinstance(item.caller_interface, InterfaceType) else item.caller_interface,
                "callee_interface": item.callee_interface.value if isinstance(item.callee_interface, InterfaceType) else item.callee_interface,
                "trunk_direction": item.trunk_direction.value if isinstance(item.trunk_direction, TrunkDirection) else (item.trunk_direction or ""),
                "protocol": item.protocol.value if isinstance(item.protocol, ProtocolType) else item.protocol,
                "access_mode": item.access_mode.value if isinstance(item.access_mode, AccessMode) else item.access_mode,
                "dtmf_mode": item.dtmf_mode.value if isinstance(item.dtmf_mode, DtmfMode) else (item.dtmf_mode or ""),
                "caller_number": item.caller_number or "",
                "callee_number": item.callee_number or "",
                "caller_device_name": device_names.get(item.caller_device_id) or "",
                "callee_device_name": device_names.get(item.callee_device_id) or "",
                "precondition": item.precondition or "",
                "test_steps": item.test_steps or "",
                "expected_result": item.expected_result or "",
                "verify_points": item.verify_points or "",
                "verify_method": item.verify_method or "",
                "timeout_sec": item.timeout_sec or 30,
                "retry_count": item.retry_count or 1,
                "is_concurrent": item.is_concurrent.value if isinstance(item.is_concurrent, YesNo) else (item.is_concurrent or "否"),
                "need_capture": item.need_capture.value if isinstance(item.need_capture, YesNo) else (item.need_capture or "否"),
                "status": item.status.value if isinstance(item.status, CaseStatus) else item.status,
                "designer": item.designer or "",
                "create_date": item.create_date or "",
                "update_date": item.update_date or "",
                "remark": item.remark or "",
                # 可选扩展列：serialize_cases 仅在 include_spec=True 时输出。
                "scenario_id": item.scenario_id or "",
                "scenario_version": item.scenario_version or "",
                "spec_review_status": item.spec_review_status or "",
                "case_spec": item.steps,
            })

        # flow 用例未导出 flow JSON 时给出降级警告（用响应头传递数量，避免中文头非法）。
        from app.services.testcase_io import flow_downgrade_warnings

        downgraded = flow_downgrade_warnings(cases, include_flow=include_spec)
        extra_headers = {"X-Flow-Downgrade-Count": str(len(downgraded))} if downgraded else {}
        if downgraded:
            logger.warning("导出降级警告: %s", "; ".join(downgraded[:5]))

        if export_format == "json":
            payload = json.dumps(
                serialize_cases(cases, include_spec=include_spec),
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            return StreamingResponse(
                io.BytesIO(payload),
                media_type="application/json",
                headers={
                    "Content-Disposition": "attachment; filename=IPPBX_testcase_export.json",
                    **extra_headers,
                },
            )

        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
            tmp_path = tmp.name

        export_excel(cases, tmp_path, include_spec=include_spec)

        with open(tmp_path, 'rb') as f:
            content = f.read()

        os.unlink(tmp_path)
        return _xlsx_response(content, "IPPBX_testcase_export.xlsx", extra_headers)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to export test cases")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/validate", response_model=ApiResponse[StepPreviewData | CaseValidateFileData])
async def validate_cases_endpoint(
    request: Request,
    file: Optional[UploadFile] = File(None),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """校验测试用例文件；或对请求体里的 test_steps 做步骤预检（advisory）。

    两种模式：
    - multipart 上传文件（.json/.xlsx）：原有字段校验，行为不变；
    - JSON 请求体 {"test_steps", "caller_number", "callee_number", "parameters"}：
      返回步骤预检结果（data.mode = "step_preview"），只提示不阻断。
    """
    try:
        from app.services.testcase_io import import_excel
        from app.services.testcase_io import validate_cases_detailed as io_validate

        # ---- JSON 请求体模式：步骤预检（不读文件） ----
        if file is None:
            content_type = (request.headers.get("content-type") or "").lower()
            if "application/json" not in content_type:
                raise HTTPException(
                    status_code=400,
                    detail="需上传 .json/.xlsx 文件，或以 JSON 请求体提供 test_steps",
                )
            raw = await request.body()
            try:
                body = json.loads(raw) if raw.strip() else {}
            except (ValueError, UnicodeDecodeError):
                raise HTTPException(status_code=400, detail="JSON 请求体解析失败")
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="JSON 请求体必须是对象")

            from app.engine.step_preview import preview_steps

            preview = preview_steps(
                str(body.get("test_steps") or ""),
                caller_number=body.get("caller_number"),
                callee_number=body.get("callee_number"),
                parameters=body.get("parameters"),
            )
            warn_count = preview["summary"].get("warn", 0)
            info_count = preview["summary"].get("info", 0)
            return ApiResponse(
                success=True,
                message=(
                    f"步骤预检完成: {len(preview['steps'])} 步, "
                    f"{warn_count} warn, {info_count} info"
                ),
                data={"mode": "step_preview", **preview},
            )

        # ---- 文件上传模式：原有字段校验，行为不变 ----
        content = await file.read()

        # SEC-011 修复：检查上传文件大小，超限返回 413
        if len(content) > MAX_UPLOAD_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"File too large: {len(content)} bytes (max {MAX_UPLOAD_SIZE} bytes)",
            )

        if file.filename.endswith('.json'):
            data = json.loads(content)
            cases = data if isinstance(data, list) else [data]
        elif file.filename.endswith('.xlsx'):
            with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            try:
                cases = import_excel(tmp_path)
            finally:
                os.unlink(tmp_path)
        else:
            raise HTTPException(status_code=400, detail="支持 .json 或 .xlsx 格式")

        errors = io_validate(cases)

        return ApiResponse(
            success=len(errors) == 0,
            message=f"校验{'通过' if not errors else f'失败: {len(errors)} 个错误'}",
            data={
                "valid_count": len(cases) - len(errors),
                "invalid_count": len(errors),
                "errors": _format_validation_errors(errors)
            }
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to validate")
        raise HTTPException(status_code=500, detail="internal error")
