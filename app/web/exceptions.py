"""
PBX 网管自动化异常体系

M4：PBXWebError 归入领域异常体系（app.core.errors.WebAutomationError），
原有类名、构造参数、错误消息均不变，`except PBXWebError` 的写法照常工作。
"""

from app.core.errors import (
    OperationTimeoutError,
    VerificationFailedError,
    WebAutomationError,
)


class PBXWebError(WebAutomationError):
    """PBX 网管自动化基础异常"""

    code = "pbx_web_error"


class ApplyVerificationError(PBXWebError, VerificationFailedError):
    """应用动作失败或未通过生效验证（fail-closed，禁止静默通过）"""

    http_status = VerificationFailedError.http_status
    result_status = VerificationFailedError.result_status
    code = "apply_verification_failed"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "verification_failed",
        details: dict | None = None,
    ):
        self.reason = reason
        self.verified = False
        super().__init__(message, details=details)


class ApplyTimeoutError(ApplyVerificationError, OperationTimeoutError):
    """应用成功提示或生效验证等待超时（结果状态为 timeout，绝不视为已验证）"""

    http_status = OperationTimeoutError.http_status
    result_status = OperationTimeoutError.result_status
    code = "apply_timeout"


class ElementNotFoundError(PBXWebError):
    """元素未找到"""

    code = "element_not_found"

    def __init__(self, selector: str, context: str = ""):
        self.selector = selector
        self.context = context
        super().__init__(f"Element not found: {selector} ({context})")


class SessionExpiredError(PBXWebError):
    """会话失效（被重定向到登录页），也用于登录失败"""

    code = "session_expired"


class RebootTimeoutError(PBXWebError, OperationTimeoutError):
    """重启等待超时（同时是 OperationTimeoutError，结果状态记为 timeout）"""

    http_status = OperationTimeoutError.http_status
    result_status = OperationTimeoutError.result_status
    code = "reboot_timeout"
    public_message = OperationTimeoutError.public_message

    def __init__(self, max_wait: int):
        self.max_wait = max_wait
        super().__init__(f"Device did not come back within {max_wait}s")


class StandbyBlockError(PBXWebError):
    """备用单板登录，写操作被拒绝"""

    http_status = 409
    code = "standby_board"


class LayUIRenderError(PBXWebError):
    """LayUI 组件未渲染完成"""

    code = "layui_render_error"
