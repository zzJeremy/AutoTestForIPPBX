"""固定场景矩阵 API：目录、单例映射、批量覆盖。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.schemas import (
    ApiResponse,
    ScenarioCoverageData,
    ScenarioCoverageWithMappingsData,
    ScenarioMapData,
    ScenarioMatrixData,
)
from app.scenario_matrix import MATRIX, build_coverage, map_case

router = APIRouter(prefix="/api/scenario", tags=["scenario"])


class MapCaseRequest(BaseModel):
    case: dict[str, Any] = Field(..., description="单条用例字段")


class CoverageRequest(BaseModel):
    cases: list[dict[str, Any]] = Field(..., min_length=1, max_length=5000)
    include_mappings: bool = False


@router.get("/matrix", response_model=ApiResponse[ScenarioMatrixData])
async def get_matrix():
    MATRIX.load()
    return ApiResponse(
        success=True,
        data={
            "matrix": MATRIX.to_dict(),
            "summary": MATRIX.summary(),
            "digest": MATRIX.digest(),
        },
    )


@router.post("/map", response_model=ApiResponse[ScenarioMapData])
async def map_case_endpoint(request: MapCaseRequest):
    return ApiResponse(success=True, data=map_case(request.case))


@router.post("/coverage", response_model=ApiResponse[ScenarioCoverageWithMappingsData | ScenarioCoverageData])
async def coverage_endpoint(request: CoverageRequest):
    report = build_coverage(request.cases)
    if not request.include_mappings:
        report.pop("mappings", None)
    return ApiResponse(success=True, data=report)
