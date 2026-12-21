"""
Case API Router 统一导入

将拆分后的子路由组合为统一的 /api/case 路由组
"""

from fastapi import APIRouter

from app.api.routers.case_authoring import router as case_authoring_router
from app.api.routers.case_crud import router as case_crud_router
from app.api.routers.case_dropdowns import router as case_dropdowns_router
from app.api.routers.case_flow import router as case_flow_router
from app.api.routers.case_import_export import router as case_import_export_router
from app.api.routers.case_spec import router as case_spec_router

router = APIRouter(prefix="/api/case", tags=["case"])
router.include_router(case_crud_router)
router.include_router(case_import_export_router)
router.include_router(case_dropdowns_router)
router.include_router(case_spec_router)
router.include_router(case_flow_router)
router.include_router(case_authoring_router)