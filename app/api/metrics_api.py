"""Prometheus 指标导出端点（R-07）。

鉴权策略（与 ``/health`` 同级的安全边界）：
- 指标标签只包含 HTTP 方法、路由模板、状态码与耗时等非敏感信息，不含凭据、
  用户输入或查询串；且标签基数受控，因此默认 ``IPPBX_METRICS_PUBLIC=true``
  允许 Prometheus 无 token 抓取（与 ``/health`` 一样位于 ``/api/*`` 之外）。
- 如需收紧，可配置 ``IPPBX_METRICS_PUBLIC=false``：鉴权启用时要求携带有效
  admin JWT（401/403），鉴权关闭时（本地/单测）保持可访问。
- ``IPPBX_METRICS_ENABLED=false`` 时端点返回 404，且请求中间件停止记录指标。
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import Response

from app.config import get_settings
from app.core.metrics import (
    DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
    get_metrics,
    load_snapshots,
    render_merged,
    resolve_snapshot_dir,
)
from app.security import auth as auth_module

logger = logging.getLogger(__name__)

router = APIRouter(tags=["metrics"])

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _require_metrics_access(request: Request) -> None:
    """鉴权启用且非公开模式时，要求 admin token。"""
    if not auth_module.is_auth_enabled():
        return

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
            headers=_UNAUTHORIZED_HEADERS,
        )

    token = auth_header[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Empty token",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        claims = auth_module.decode_token(token)
    except auth_module.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalid or expired",
            headers=_UNAUTHORIZED_HEADERS,
        ) from None
    except auth_module.AuthError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication failed",
            headers=_UNAUTHORIZED_HEADERS,
        ) from None

    if not isinstance(claims, dict) or claims.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required",
        )


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request) -> Response:
    """以 Prometheus 文本格式导出进程内指标。"""
    settings = get_settings()
    if not getattr(settings, "metrics_enabled", True):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    if not getattr(settings, "metrics_public", True):
        _require_metrics_access(request)

    collector = get_metrics()
    app_name = getattr(settings, "app_name", "")
    app_version = getattr(settings, "app_version", "")
    snapshot_dir = resolve_snapshot_dir(getattr(settings, "metrics_snapshot_dir", ""))
    if snapshot_dir:
        try:
            snapshots = load_snapshots(
                snapshot_dir, max_age_seconds=DEFAULT_SNAPSHOT_MAX_AGE_SECONDS
            )
            payload = render_merged(
                collector,
                snapshots,
                app_name=app_name,
                app_version=app_version,
                local_pid=os.getpid(),
                local_service="api",
                max_age_seconds=DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
            )
        except Exception:
            logger.debug("metrics: snapshot merge failed; falling back to local", exc_info=True)
            payload = collector.render(app_name=app_name, app_version=app_version)
    else:
        payload = collector.render(app_name=app_name, app_version=app_version)
    return Response(content=payload, media_type=PROMETHEUS_CONTENT_TYPE)


__all__ = ["PROMETHEUS_CONTENT_TYPE", "prometheus_metrics", "router"]
