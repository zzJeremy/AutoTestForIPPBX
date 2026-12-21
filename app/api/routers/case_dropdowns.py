"""
测试用例管理 API — 下拉选项 端点
/api/case
"""

from fastapi import APIRouter

from app.api.schemas import ApiResponse, CaseDropdownsData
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
from app.services.verify_methods import VERIFY_METHODS

router = APIRouter(tags=["case"])


@router.get("/dropdowns", response_model=ApiResponse[CaseDropdownsData])
async def get_dropdowns():
    """获取全部下拉选项（13 组）"""
    groups = [
        {"key": "module", "label": "所属模块", "options": [e.value for e in Module]},
        {"key": "priority", "label": "优先级", "options": [e.value for e in Priority]},
        {"key": "case_type", "label": "用例类型", "options": [e.value for e in CaseType]},
        {"key": "device_model", "label": "设备型号", "options": [e.value for e in DeviceModel]},
        {"key": "board_type", "label": "被测单板", "options": [e.value for e in BoardType]},
        {"key": "interface", "label": "接口类型", "options": [e.value for e in InterfaceType]},
        {"key": "trunk_direction", "label": "中继方向", "options": [e.value for e in TrunkDirection]},
        {"key": "protocol", "label": "协议类型", "options": [e.value for e in ProtocolType]},
        {"key": "access_mode", "label": "接入方式", "options": [e.value for e in AccessMode]},
        {"key": "dtmf_mode", "label": "DTMF模式", "options": [e.value for e in DtmfMode]},
        {"key": "yesno", "label": "是否", "options": [e.value for e in YesNo]},
        # 验证方式：唯一事实源 app.services.verify_methods.VERIFY_METHODS（F-01）
        {"key": "verify_method", "label": "验证方式", "options": sorted(VERIFY_METHODS)},
        # 已废弃用例已从管理列表隐藏（备份保留），不出现在状态下拉中
        {"key": "status", "label": "用例状态", "options": [e.value for e in CaseStatus if e != CaseStatus.DEPRECATED]},
    ]
    return ApiResponse(success=True, data={"groups": groups})


@router.get("/domains", response_model=ApiResponse[list[str]])
async def list_domains():
    """获取所有功能域（兼容旧接口，返回新模块列表）"""
    from app.models.test_case import TestDomain
    return ApiResponse(success=True, data=[e.value for e in TestDomain])


@router.get("/priorities", response_model=ApiResponse[list[str]])
async def list_priorities():
    """获取所有优先级"""
    return ApiResponse(success=True, data=[e.value for e in Priority])
