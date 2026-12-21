"""执行器共享状态、常量与插件返回契约（R-03 拆分）。

从 app/engine/executor.py 下沉，供执行器门面与各混入模块共享，避免反向导入。
"""

from dataclasses import dataclass, field
from typing import Optional

from app.engine.ua_lifecycle import SipUaSession

# test_results.step_name 为 VARCHAR(100)；步骤描述可能远长于此，持久化前必须收敛。
_RESULT_STEP_NAME_MAX_LENGTH = 100

# 执行前要求 UA 已注册的动作
_UA_REQUIRED_ACTIONS = ("call", "hangup", "answer", "dtmf", "hold", "unhold", "transfer")
# 成功后更新"最近活跃 UA"的动作
_ACTIVE_UA_ACTIONS = (
    "call", "hangup", "answer", "dtmf", "hold", "unhold",
    "transfer", "send_feature_code", "feature_code",
)
# 需要保留 SipManager 话机状态快照的动作；摘机是内置动作，也必须查询。
_PHONE_STATUS_ACTIONS = frozenset({"call", "off_hook", "answer", "hangup"})
_RTP_SAMPLE_ACTIONS = frozenset({"hold", "unhold"})
_SIP_VERIFY_METHODS = frozenset({"sip信令", "sip_signal", "自动验证", "自动"})

# 插件失败返回契约：部分插件（如 SipTerminal._register）注册失败时返回 dict
# 而不是抛异常。执行器必须显式识别，否则失败会被记成 PASSED。
_PLUGIN_FAILED_STATUSES = frozenset({"failed", "error", "rejected"})
_PLUGIN_UNREGISTERED_STATUSES = frozenset(
    {"unregistered", "not_registered", "not registered", "not-registered"}
)


def _plugin_result_failed(action: str, result) -> bool:
    """判断插件返回的 dict 是否显式表示失败。

    兼容三种失败信号：
    - ``status`` 为 failed/error/rejected（大小写不敏感）；
    - ``register`` 动作明确返回 ``registered is False``；
    - 通用 ``success is False``。

    非 dict（含 None）不在此判定为失败：是否有证据由调用方决定。
    """
    if not isinstance(result, dict):
        return False
    status = result.get("status")
    if isinstance(status, str) and status.strip().lower() in _PLUGIN_FAILED_STATUSES:
        return True
    if action == "register" and result.get("registered") is False:
        return True
    if result.get("success") is False:
        return True
    return False


def _plugin_result_error(action: str, result) -> str:
    """从插件失败返回值中提取可读错误信息。"""
    if isinstance(result, dict):
        for key in ("error", "message", "reason"):
            value = result.get(key)
            if value:
                return str(value)
        status = result.get("status")
        if action == "register" and result.get("registered") is False:
            return f"注册未确认（status={status!r}, registered=False）"
        return f"插件返回失败状态: status={status!r}"
    return f"插件返回非预期结果: {result!r}"


@dataclass
class _StepRunState:
    """_execute_single 一次执行中跨步骤共享的状态（M8）"""

    ua_session: SipUaSession
    step_results: list = field(default_factory=list)
    # 最近一次 call 的被叫号码，供 answer 在 ua_id 为空时回退
    last_call_callee: Optional[str] = None
    # 最近一次任意 SIP 动作的 UA，供 answer/hangup 在无 call 前序时回退
    last_active_ua: Optional[str] = None
    # FUNC-EXEC-002：WebPage launch 结果，供 navigate 获取 page_id
    launch_results: list = field(default_factory=list)
    # structured-v1（改进点2）：执行期运行时变量（result.* 捕获写入，${var} 替换读取）
    variables: dict = field(default_factory=dict)
    # 多设备对呼：本用例的设备配置（用例级绑定解析结果或执行级配置）
    device_config: dict = field(default_factory=dict)
    # 最近一次 PBXWeb 操作目标，供用例收尾再次采集页面证据。
    web_device_id: Optional[str] = None
    web_page_id: Optional[str] = None
    # 真实呼叫参与过的 UA；RTP 不能把注册/挂机动作留下的 last_active_ua 当作媒体活动证据。
    call_uas: set[str] = field(default_factory=set)
    last_call_id: Optional[str] = None
    # 同一 UA 的 RTP 计数是累计值；保留每个 UA 的最大快照，避免后续零值覆盖有效证据。
    rtp_stats_by_ua: dict[str, dict] = field(default_factory=dict)
    # 用例级截止时间（time.monotonic），用于步骤超时不超过 case budget。
    case_deadline: float = 0.0


def _contains_unresolved_var(value) -> bool:
    """检查参数里是否残留未解析的 ${var} 引用（structured-v1 变量未捕获/未定义时告警）。"""
    if isinstance(value, str):
        return "${" in value
    if isinstance(value, dict):
        return any(_contains_unresolved_var(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_unresolved_var(v) for v in value)
    return False

