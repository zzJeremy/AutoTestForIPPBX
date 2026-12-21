"""
验证服务
按 verify_method 分发到对应校验器
"""

import logging
from typing import Any

from app.services.verifiers.alarm import AlarmVerifier
from app.services.verifiers.analog_line import AnalogLineVerifier
from app.services.verifiers.base import BaseVerifier, VerifyResult
from app.services.verifiers.cdr import CdrVerifier
from app.services.verifiers.device_config import DeviceConfigVerifier
from app.services.verifiers.phone_status import PhoneStatusVerifier
from app.services.verifiers.rtp import RtpVerifier
from app.services.verifiers.sip_signal import SipSignalVerifier
from app.services.verifiers.ssh import SshVerifier
from app.services.verifiers.pbx_log import UgLogVerifier
from app.services.verifiers.web import WebVerifier
from app.services.verify_methods import split_verify_methods

logger = logging.getLogger(__name__)

# verify_method 到验证器的映射
VERIFIER_MAP: dict[str, BaseVerifier] = {
    "SIP信令": SipSignalVerifier(),
    "PBX日志": UgLogVerifier(),
    "CDR话单": CdrVerifier(),
    "RTP媒体": RtpVerifier(),
    "SSH命令": SshVerifier(),
    "Web网管": WebVerifier(),
    "告警日志": AlarmVerifier(),
    "话机状态": PhoneStatusVerifier(),
    # 设备配置生效判据（网管修改后：号码生效 / num_business 业务生效）
    "设备配置": DeviceConfigVerifier(),
    # FXS/FXO 环回（模拟线路）状态序列 + 音频 + CDR
    "模拟线路": AnalogLineVerifier(),
    "analog_line": AnalogLineVerifier(),
    "device_config": DeviceConfigVerifier(),
    # 兼容英文
    "sip_signal": SipSignalVerifier(),
    "pbx_log": UgLogVerifier(),
    "cdr": CdrVerifier(),
    "rtp": RtpVerifier(),
    "ssh": SshVerifier(),
    "web": WebVerifier(),
    "alarm": AlarmVerifier(),
    "phone_status": PhoneStatusVerifier(),
    # 兼容中文
    "自动验证": SipSignalVerifier(),
    "自动": SipSignalVerifier(),
    # 跳过验证
    "无": None,
    "none": None,
    "skip": None,
}


class VerifyService:
    """验证服务 — 按 verify_method 分发到对应校验器"""

    def __init__(self):
        self.verifiers = VERIFIER_MAP

    async def verify(
        self,
        verify_method: str | list[str],
        context: dict[str, Any],
        policy: str = "strict",
    ) -> list[VerifyResult]:
        """
        执行验证

        Args:
            verify_method: 验证方法，支持:
                - 逗号分隔字符串: "SIP信令,CDR话单"
                - 列表: ["SIP信令", "CDR话单"]
            context: 验证上下文，传递给各验证器
            policy: 验证策略，"strict" 或 "lenient"

        Returns:
            所有验证器的结果列表
        """
        methods = self._parse_methods(verify_method)
        results = []

        for method in methods:
            verifier = self.verifiers.get(method)
            if verifier is None:
                # 检查是否是跳过验证的方法
                if method.lower() in ("无", "none", "skip", ""):
                    logger.info(f"跳过验证: {method}")
                    results.append(VerifyResult(
                        passed=True,
                        verifier=method,
                        message="跳过验证",
                    ))
                    continue
                logger.warning(f"未知的验证方法: {method}")
                results.append(VerifyResult(
                    passed=False,
                    verifier=method,
                    message=f"未知的验证方法: {method}",
                ))
                continue

            try:
                result = await verifier.verify(context, policy=policy)
                results.append(result)
                logger.info(f"验证 {method}: {'通过' if result.passed else '失败'} - {result.message}")
            except Exception as e:
                logger.error(f"验证 {method} 异常: {e}")
                results.append(VerifyResult(
                    passed=False,
                    verifier=method,
                    message=f"验证异常: {e}",
                ))

        return results

    async def verify_single(
        self,
        method: str,
        context: dict[str, Any],
    ) -> VerifyResult:
        """执行单个验证"""
        verifier = self.verifiers.get(method)
        if not verifier:
            return VerifyResult(
                passed=False,
                verifier=method,
                message=f"未知的验证方法: {method}",
            )
        return await verifier.verify(context)

    def _parse_methods(self, verify_method: str | list[str] | None) -> list[str]:
        """解析验证方法（M6：与导入校验一致，支持 , ; 、 / 分隔）"""
        return split_verify_methods(verify_method)

    def all_methods(self) -> list[str]:
        """返回所有支持的验证方法"""
        return list(set(self.verifiers.keys()))
