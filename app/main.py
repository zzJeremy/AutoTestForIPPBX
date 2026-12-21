"""
IPPBX 自动化测试平台 v2.0
FastAPI 应用入口
"""

import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.auth_api import router as auth_router
from app.api.device_api import router as device_router
from app.api.evidence_api import router as evidence_router
from app.api.exceptions import http_error_response, register_exception_handlers
from app.api.log_api import router as log_router
from app.api.metrics_api import router as metrics_router
from app.api.notification_api import router as notification_router
from app.api.plan_api import router as plan_router
from app.api.report_api import router as report_router
from app.api.routers import router as case_router
from app.api.scenario_matrix_api import router as scenario_matrix_router
from app.api.settings_api import router as settings_router
from app.api.signaling_api import router as signaling_router
from app.api.test_api import router as test_router
from app.api.pbx_log_api import router as pbx_log_router
from app.api.ws_api import router as ws_router
from app.config import get_settings
from app.core import metrics as metrics_module

# 数据库 engine / session 工厂已迁至 app.db.session（消除 api → main 循环依赖）。
# 此处重新导出，保持 `from app.main import get_db_session` 等旧用法可用。
from app.db.session import (  # noqa: F401
    close_database,
    get_async_session_factory,
    get_db_session,
    init_database,
)

settings = get_settings()

LOG_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3


def _configure_file_logging(data_dir: str | Path) -> RotatingFileHandler:
    """添加固定路径的轮转文件 handler，保留 root 上已有的 journald/stderr handler。"""
    log_path = (Path(data_dir) / "logs" / "app.log").resolve()
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        if (
            getattr(handler, "_ippbx_rotating_app_log", False)
            and Path(handler.baseFilename).resolve() == log_path
        ):
            return handler

    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_path,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler._ippbx_rotating_app_log = True
    root_logger.addHandler(handler)
    return handler


def configure_logging(app_settings) -> None:
    """同时配置控制台/journald 输出与 data/logs/app.log 轮转文件。"""
    logging.basicConfig(
        level=logging.DEBUG if app_settings.debug else logging.INFO,
        format=LOG_FORMAT,
    )
    _configure_file_logging(app_settings.data_dir)


configure_logging(settings)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    logger.info(f"Starting {settings.app_name} v{settings.app_version}")

    # 鉴权配置 fail-closed 校验：必须在数据库/插件初始化之前完成
    from app.security.auth import validate_auth_config
    validate_auth_config()

    # 固定场景矩阵是代码资产，启动即校验，避免带病运行。
    from app.scenario_matrix import MATRIX
    MATRIX.load()

    # 初始化数据库连接池
    await init_database()

    # 初始化事件总线（如果 Redis 可用）
    try:
        from app.events.event_bus import get_event_bus
        event_bus = get_event_bus()
        await event_bus.connect()
        logger.info("RedisEventBus initialized")
    except Exception as e:
        logger.warning(f"Redis not available, event bus disabled: {e}")
        event_bus = None

    # 初始化插件注册表
    try:
        from app.engine.plugin_registry import get_plugin_registry
        registry = get_plugin_registry()
        await registry.setup_all()
        logger.info(f"Plugin registry initialized: {registry.list_plugins()}")
    except Exception as e:
        logger.warning(f"Plugin registry initialization failed: {e}")

    # 启动 WebSocket → Redis 桥接（如果 Redis 可用）
    try:
        from app.api.ws_api import start_redis_bridge
        start_redis_bridge()
    except Exception as e:
        logger.warning(f"Redis bridge not available: {e}")

    # R-08: 可选 OIDC 用户缓存 pub/sub 失效订阅（仅 pubsub/both 模式且
    # Redis 可用时启动；默认 epoch 模式/未配置时安全 no-op，不启线程）
    try:
        from app.security.oidc import (
            oidc_cache_pubsub_enabled,
            start_oidc_cache_invalidator,
        )
        if oidc_cache_pubsub_enabled(settings) and start_oidc_cache_invalidator(settings):
            logger.info("OIDC user cache invalidator started")
    except Exception as e:
        logger.warning("OIDC cache invalidator not available (%s)", type(e).__name__)

    yield

    # 关闭时清理
    logger.info("Shutting down...")
    try:
        from app.security.oidc import stop_oidc_cache_invalidator
        stop_oidc_cache_invalidator()
    except Exception:
        pass
    try:
        from app.api.ws_api import stop_redis_bridge
        stop_redis_bridge()
    except Exception:
        pass
    if event_bus:
        await event_bus.disconnect()
    await close_database()


# 创建 FastAPI 应用
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="IPPBX 自动化测试平台 API",
    lifespan=lifespan,
)


# 注册统一异常处理器
register_exception_handlers(app)


# 向后兼容：提供旧的全局异常处理器名称
async def global_exception_handler(request, exc):
    """向后兼容：旧版全局异常处理器入口，转发到统一异常处理器。"""
    from app.api.exceptions import _generic_exception_handler
    return await _generic_exception_handler(request, exc)


# SEC-006 修复：CORS 配置 — 默认空字符串表示不启用 CORS
# 生产环境必须通过 IPPBX_CORS_ORIGINS 显式配置允许的源
cors_origins_raw = settings.cors_origins.strip() if settings.cors_origins else ""
if cors_origins_raw and cors_origins_raw != "*":
    origins = [o.strip() for o in cors_origins_raw.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        logger.info(f"CORS enabled for origins: {origins}")
elif cors_origins_raw == "*":
    # 显式配置 "*" 时仍允许（开发环境），但记录警告
    logger.warning(
        "CORS allow_origins='*' is insecure in production. "
        "Set IPPBX_CORS_ORIGINS to specific origins."
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
# 空字符串 → 不添加 CORSMiddleware


async def _load_oidc_local_user(subject: str):
    """查询 OIDC 主体对应的本地 users 行（仅 username/disabled）；不存在返回 None。"""
    from sqlalchemy import select

    from app.models.user import User

    factory = get_async_session_factory()
    async with factory() as session:
        row = (
            await session.execute(
                select(User.disabled).where(User.username == subject)
            )
        ).first()
    if row is None:
        return None
    return {"exists": True, "disabled": bool(row[0])}


# SEC-002 修复：API 鉴权中间件 — 所有 /api/* 路由强制 JWT 鉴权（除白名单外）
class AuthMiddleware(BaseHTTPMiddleware):
    """JWT 鉴权中间件。

    - 鉴权未启用时直接放行
    - 白名单路径直接放行（/health、/api/auth/login、/docs、/redoc、/openapi.json 等）
    - 非 /api/* 路径放行（静态资源、SPA 入口等）
    - /api/* 路径要求 Authorization: Bearer <token>
    """

    async def dispatch(self, request: Request, call_next):
        # 若鉴权未启用，直接放行
        from app.security.auth import is_auth_enabled
        if not is_auth_enabled():
            return await call_next(request)

        path = request.url.path
        # 白名单路径
        public_paths = [p.strip() for p in settings.auth_public_paths.split(",") if p.strip()]
        if path in public_paths or path.startswith("/docs") or path.startswith("/redoc"):
            return await call_next(request)

        # 非 /api/* 路径放行（静态资源、SPA 入口、/ws/* 由 WebSocket 端点单独鉴权）
        if not path.startswith("/api/"):
            return await call_next(request)

        # 检查 Authorization header
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return http_error_response(
                401,
                "Missing or invalid Authorization header",
                headers={"WWW-Authenticate": "Bearer"},
            )

        token = auth_header[7:].strip()
        if not token:
            return http_error_response(
                401,
                "Empty token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # 校验 JWT
        from app.security.auth import AuthError, InvalidTokenError, decode_token
        try:
            claims = decode_token(token)
            # R-08: OIDC 主体 ↔ 本地用户禁用联动（本地 HS256 token 由 helper 跳过）。
            from app.security.oidc import check_oidc_user_active

            if not await check_oidc_user_active(
                claims, lookup_user=_load_oidc_local_user
            ):
                logger.warning(
                    "Auth rejected for %s: OIDC local user inactive or missing", path
                )
                return http_error_response(
                    401,
                    "User account is inactive",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            # 注入到 request state 供下游使用
            request.state.user = claims
        except InvalidTokenError as e:
            logger.warning(f"Auth failed for {path}: {e}")
            return http_error_response(
                401,
                "Token invalid or expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        except AuthError as e:
            # 鉴权配置错误（如 jwt_secret 未配置）— 不暴露内部细节
            logger.error(f"Auth configuration error for {path}: {e}")
            return http_error_response(503, "Authentication service unavailable")
        except Exception:
            # 其他未知异常 — 不暴露内部细节，统一 401 防止信息泄露
            logger.exception(f"Unexpected auth error for {path}")
            return http_error_response(
                401,
                "Authentication failed",
                headers={"WWW-Authenticate": "Bearer"},
            )

        return await call_next(request)


app.add_middleware(AuthMiddleware)

# R-07：HTTP 指标中间件（最后添加 = 最外层，覆盖鉴权拒绝/异常响应）
app.add_middleware(
    metrics_module.MetricsMiddleware,
    is_enabled=lambda: bool(get_settings().metrics_enabled),
)


# 注册 API 路由
app.include_router(auth_router)
app.include_router(test_router)
app.include_router(case_router)
app.include_router(plan_router)
app.include_router(scenario_matrix_router)
app.include_router(device_router)
app.include_router(report_router)
app.include_router(evidence_router)
app.include_router(ws_router)
app.include_router(settings_router)
app.include_router(notification_router)
app.include_router(signaling_router)
app.include_router(log_router)
app.include_router(pbx_log_router)
app.include_router(metrics_router)


# AuthMiddleware 不产生 FastAPI 依赖，需显式补充 OpenAPI Bearer scheme，
# Swagger UI 才能显示 Authorize 并发送 Authorization: Bearer <token>。
_base_openapi = app.openapi


def _openapi_with_bearer_security() -> dict:
    schema = _base_openapi()
    schema.setdefault("components", {})["securitySchemes"] = {
        "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    }
    return schema


app.openapi = _openapi_with_bearer_security


@app.get("/health")
async def health_check():
    """健康检查"""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


# 挂载前端静态文件
WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
WEB_ROOT = WEB_DIST.resolve()
FRONTEND_INDEX = WEB_ROOT / "index.html"

_ASSETS_DIR = WEB_DIST / "assets"
if _ASSETS_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="assets")

API_DOC_PATHS = {"docs", "redoc", "openapi.json"}


def _frontend_index_response() -> FileResponse:
    """返回 SPA 入口；前端尚未构建时明确 404。"""
    if not FRONTEND_INDEX.is_file():
        raise HTTPException(status_code=404, detail="Frontend not built")
    return FileResponse(FRONTEND_INDEX)


@app.get("/")
async def root():
    """根路径 - 返回前端页面"""
    return _frontend_index_response()


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    """SPA fallback；API 路径和越界路径必须返回 404，不能回落到 index.html。"""
    if full_path in API_DOC_PATHS or full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    if "\\" in full_path or "\x00" in full_path:
        raise HTTPException(status_code=404, detail="Not found")

    try:
        requested = (WEB_ROOT / full_path).resolve()
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="Not found") from None

    if not requested.is_relative_to(WEB_ROOT):
        raise HTTPException(status_code=404, detail="Not found")

    if requested.is_file():
        return FileResponse(requested)
    return _frontend_index_response()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
