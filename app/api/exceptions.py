"""
统一异常处理器

注册到 FastAPI 应用，将异常转换为统一格式的 JSON 响应：
{"code": int, "message": str, "data": null}
"""

import logging
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import AppError

logger = logging.getLogger(__name__)


def http_error_response(
    status_code: int,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """构造统一错误 envelope，供异常处理器与鉴权中间件共用。"""
    return JSONResponse(
        status_code=status_code,
        content={"code": status_code, "message": message, "data": None},
        headers=headers,
    )


async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """处理 HTTPException — 透传 status_code 与 detail"""
    return http_error_response(
        exc.status_code,
        str(exc.detail) if exc.detail is not None else "error",
        headers=getattr(exc, "headers", None),
    )


async def _request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """处理 RequestValidationError — 返回 422 统一格式"""
    return JSONResponse(
        status_code=422,
        content={
            "code": 422,
            "message": "请求参数校验失败",
            "data": None,
            "errors": exc.errors(),
        },
    )


async def _sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """处理 SQLAlchemyError — 数据库错误返回 500 统一格式"""
    logger.error(f"Database error: {type(exc).__name__}: {exc}")
    return JSONResponse(
        status_code=500,
        content={
            "code": 500,
            "message": "数据库操作失败",
            "data": None,
        },
    )


async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    """处理领域异常（M4）— 按异常类型映射 HTTP 状态码。

    4xx 返回异常消息；5xx 只返回该类型的通用提示（public_message），细节写日志。
    """
    status = exc.http_status
    body = exc.to_dict()
    if status >= 500:
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        logger.error(
            f"{type(exc).__name__} (request_id={request_id}, code={exc.code}): {exc}",
            exc_info=exc,
        )
        extra = {"request_id": request_id}
    else:
        logger.info(f"{type(exc).__name__} (code={exc.code}): {exc}")
        extra = {}
    return JSONResponse(
        status_code=status,
        content={
            "code": status,
            "message": body["message"],
            "data": None,
            "error": body["code"],
            **extra,
        },
    )


async def _generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """处理未捕获异常 — 返回统一格式 500"""
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    logger.exception(f"Unhandled exception (request_id={request_id}): {exc}")
    return JSONResponse(
        status_code=500,
        content={
            "code": 500,
            "message": "internal error",
            "data": None,
            "request_id": request_id,
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """注册统一异常处理器到 FastAPI 应用"""

    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _request_validation_error_handler)
    app.add_exception_handler(SQLAlchemyError, _sqlalchemy_error_handler)
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(Exception, _generic_exception_handler)
