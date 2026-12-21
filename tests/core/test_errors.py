"""领域异常体系单元测试（M4）

覆盖 app.core.errors 与接入点：
- 各异常类的 http_status / result_status / code
- result_status_for / http_status_for 对内置异常的映射
- 5xx 不泄露内部消息
- app.web.exceptions 归入体系后，类名、构造参数、错误消息不变
- app.api.exceptions 的 AppError 处理器输出
"""

import asyncio
import json

import pytest

from app.core import errors as E

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "cls, http, result",
    [
        (E.AppError, 500, "error"),
        (E.InvalidInputError, 400, "error"),
        (E.NotFoundError, 404, "error"),
        (E.ConflictError, 409, "error"),
        (E.ResourceBusyError, 409, "skipped"),
        (E.ConfigurationError, 500, "error"),
        (E.DependencyUnavailableError, 503, "skipped"),
        (E.ExternalServiceError, 502, "error"),
        (E.DeviceUnreachableError, 503, "error"),
        (E.SipError, 502, "error"),
        (E.WebAutomationError, 502, "error"),
        (E.OperationTimeoutError, 504, "timeout"),
        (E.VerificationFailedError, 422, "failed"),
    ],
)
def test_error_class_mapping(cls, http, result):
    exc = cls("boom")
    assert issubclass(cls, E.AppError)
    assert E.http_status_for(exc) == http
    assert E.result_status_for(exc) == result


def test_result_values_match_result_status_enum():
    from app.models.test_result import ResultStatus

    values = {
        E.RESULT_PASSED,
        E.RESULT_FAILED,
        E.RESULT_ERROR,
        E.RESULT_SKIPPED,
        E.RESULT_INCONCLUSIVE,
        E.RESULT_TIMEOUT,
    }
    assert values == {s.value for s in ResultStatus}


@pytest.mark.parametrize(
    "exc, http, result",
    [
        (asyncio.TimeoutError(), 504, "timeout"),
        (TimeoutError(), 504, "timeout"),
        (AssertionError("x"), 500, "failed"),
        (ValueError("x"), 500, "error"),
        (RuntimeError("x"), 500, "error"),
    ],
)
def test_builtin_exception_mapping(exc, http, result):
    assert E.http_status_for(exc) == http
    assert E.result_status_for(exc) == result


def test_message_and_details():
    exc = E.NotFoundError("用例 7 不存在", details={"id": 7})
    assert str(exc) == "用例 7 不存在"
    assert exc.message == "用例 7 不存在"
    assert exc.details == {"id": 7}
    assert E.AppError().details == {}


def test_empty_message_falls_back_to_public_message():
    assert E.DeviceUnreachableError().message == "设备不可达"


def test_to_dict_hides_internal_message_for_5xx():
    assert E.DeviceUnreachableError("ssh root@198.51.100.45 密码错误").to_dict() == {
        "code": "device_unreachable",
        "message": "设备不可达",
    }
    assert E.InvalidInputError("缺少 callee").to_dict() == {"code": "invalid_input", "message": "缺少 callee"}


def test_core_errors_has_no_app_imports():
    import ast
    from pathlib import Path

    src = Path(E.__file__).read_text(encoding="utf-8")
    bad = [
        n.lineno
        for n in ast.walk(ast.parse(src))
        if (isinstance(n, ast.ImportFrom) and (n.module or "").startswith("app"))
        or (isinstance(n, ast.Import) and any(a.name.startswith("app") for a in n.names))
    ]
    assert not bad


# ---------------------------------------------------------------------------
# app.web.exceptions 兼容性
# ---------------------------------------------------------------------------

def test_web_exceptions_keep_api_and_join_hierarchy():
    from app.web import exceptions as W

    e = W.ElementNotFoundError("#btn", "保存按钮")
    assert str(e) == "Element not found: #btn (保存按钮)"
    assert (e.selector, e.context) == ("#btn", "保存按钮")
    assert isinstance(e, W.PBXWebError)
    assert isinstance(e, E.WebAutomationError)
    assert E.result_status_for(e) == "error"

    r = W.RebootTimeoutError(180)
    assert str(r) == "Device did not come back within 180s"
    assert r.max_wait == 180
    assert isinstance(r, W.PBXWebError) and isinstance(r, E.OperationTimeoutError)
    assert E.result_status_for(r) == "timeout"
    assert E.http_status_for(r) == 504

    assert str(W.SessionExpiredError("Login failed: x")) == "Login failed: x"
    assert E.http_status_for(W.StandbyBlockError("standby")) == 409
    assert isinstance(W.LayUIRenderError("x"), W.PBXWebError)


def test_catching_ugweberror_still_works():
    from app.web import exceptions as W

    with pytest.raises(W.PBXWebError):
        raise W.LayUIRenderError("table not rendered")


# ---------------------------------------------------------------------------
# API 处理器
# ---------------------------------------------------------------------------

class _Req:
    def __init__(self, headers=None):
        self.headers = headers or {}


async def test_api_handler_4xx_returns_message():
    from app.api.exceptions import _app_error_handler

    resp = await _app_error_handler(_Req(), E.NotFoundError("用例不存在"))

    assert resp.status_code == 404
    assert json.loads(resp.body) == {"code": 404, "message": "用例不存在", "data": None, "error": "not_found"}


async def test_api_handler_5xx_hides_details_and_returns_request_id():
    from app.api.exceptions import _app_error_handler

    resp = await _app_error_handler(
        _Req({"X-Request-ID": "req-1"}), E.DeviceUnreachableError("password=secret")
    )
    body = json.loads(resp.body)

    assert resp.status_code == 503
    assert body["message"] == "设备不可达"
    assert "secret" not in resp.body.decode()
    assert body["request_id"] == "req-1"
    assert body["error"] == "device_unreachable"


def test_api_handler_is_registered():
    from fastapi import FastAPI

    from app.api.exceptions import _app_error_handler, register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    assert app.exception_handlers[E.AppError] is _app_error_handler
