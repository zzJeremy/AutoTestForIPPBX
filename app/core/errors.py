"""
领域异常体系（M4）

所有业务异常的共同基类与分类。每个异常类声明三件事：
- http_status    ：在 API 边界映射成的 HTTP 状态码
- result_status  ：在执行边界映射成的测试结果状态（与 app.models.test_result.ResultStatus 的值一致）
- public_message ：5xx 时返回给客户端的通用提示（避免把内部细节暴露出去）

本模块不导入任何 app.* 模块，任何层都可以依赖它（见 tests/architecture/test_layering.py）。

使用方式：
- 底层抛出具体异常，例如 `raise DeviceUnreachableError(f"SSH {host} 超时")`
- API 层由 app.api.exceptions 统一转换为 JSON 响应
- 执行器用 result_status_for(exc) 决定用例结果状态（M8 接入）
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

# 与 app.models.test_result.ResultStatus 的取值保持一致（此处用字符串，避免 core 依赖 models）
RESULT_PASSED = "passed"
RESULT_FAILED = "failed"
RESULT_ERROR = "error"
RESULT_SKIPPED = "skipped"
RESULT_INCONCLUSIVE = "inconclusive"
RESULT_TIMEOUT = "timeout"


class AppError(Exception):
    """所有业务异常的基类"""

    http_status: int = 500
    result_status: str = RESULT_ERROR
    code: str = "internal_error"
    public_message: str = "internal error"

    def __init__(self, *args: Any, details: Optional[dict] = None):
        super().__init__(*args)
        self.details: dict = details or {}

    @property
    def message(self) -> str:
        return str(self) or self.public_message

    def to_dict(self) -> dict:
        """对外响应体中的错误描述。5xx 不暴露内部消息。"""
        return {
            "code": self.code,
            "message": self.message if self.http_status < 500 else self.public_message,
        }


# ---------------------------------------------------------------------------
# 请求 / 输入类（4xx，用例结果记为 error：用例或请求本身有问题，不是被测设备的问题）
# ---------------------------------------------------------------------------

class InvalidInputError(AppError):
    """参数或用例数据不合法"""

    http_status = 400
    code = "invalid_input"


class NotFoundError(AppError):
    """资源不存在"""

    http_status = 404
    code = "not_found"


class ConflictError(AppError):
    """资源状态冲突（如重复的用例编号、运行中的批次不能删除）"""

    http_status = 409
    code = "conflict"


class ResourceBusyError(ConflictError):
    """资源被其他未过期的执行租用（并发租约冲突）。

    用例结果记为 skipped：资源冲突不是被测设备失败，也不应被误判为通过。
    """

    result_status = RESULT_SKIPPED
    code = "resource_busy"


# ---------------------------------------------------------------------------
# 配置 / 依赖类
# ---------------------------------------------------------------------------

class ConfigurationError(AppError):
    """平台配置错误（缺少密钥、白名单为空等）"""

    code = "configuration_error"
    public_message = "服务配置错误"


class DependencyUnavailableError(AppError):
    """平台依赖的服务不可用（SipManager、Redis 等）。

    用例结果记为 skipped：这是测试平台自身的问题，不能算被测设备失败，
    也不能算通过（参见 executor 中 OCR Blocker #1 的处理）。
    """

    http_status = 503
    result_status = RESULT_SKIPPED
    code = "dependency_unavailable"
    public_message = "依赖服务不可用"


# ---------------------------------------------------------------------------
# 外部系统类（被测设备、SIP、Web 网管）
# ---------------------------------------------------------------------------

class ExternalServiceError(AppError):
    """与外部系统交互失败"""

    http_status = 502
    code = "external_service_error"
    public_message = "外部系统调用失败"


class DeviceUnreachableError(ExternalServiceError):
    """被测设备不可达（网络不通、SSH/HTTP 连接失败）"""

    http_status = 503
    code = "device_unreachable"
    public_message = "设备不可达"


class SipError(ExternalServiceError):
    """SIP 信令交互失败"""

    code = "sip_error"
    public_message = "SIP 交互失败"


class WebAutomationError(ExternalServiceError):
    """Web 网管自动化失败（app.web.exceptions.PBXWebError 的基类）"""

    code = "web_automation_error"
    public_message = "网管页面操作失败"


class OperationTimeoutError(AppError):
    """操作超时"""

    http_status = 504
    result_status = RESULT_TIMEOUT
    code = "timeout"
    public_message = "操作超时"


# ---------------------------------------------------------------------------
# 验证类
# ---------------------------------------------------------------------------

class VerificationFailedError(AppError):
    """验证点不满足（被测设备行为与预期不符）——用例结果记为 failed"""

    http_status = 422
    result_status = RESULT_FAILED
    code = "verification_failed"


# ---------------------------------------------------------------------------
# 映射函数
# ---------------------------------------------------------------------------

def result_status_for(exc: BaseException) -> str:
    """异常 → 用例结果状态"""
    if isinstance(exc, AppError):
        return exc.result_status
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return RESULT_TIMEOUT
    if isinstance(exc, AssertionError):
        return RESULT_FAILED
    return RESULT_ERROR


def http_status_for(exc: BaseException) -> int:
    """异常 → HTTP 状态码"""
    if isinstance(exc, AppError):
        return exc.http_status
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return 504
    return 500
