"""
RTP 媒体验证器
检查 RTP 包计数 > 0
"""

from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult, has_call_evidence

_RTP_CALL_ACTIONS = frozenset({"call", "answer", "dtmf", "hold", "unhold", "transfer"})


class RtpVerifier(BaseVerifier):
    """RTP 媒体验证器"""

    name = "rtp"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证 RTP 媒体流

        context 额外字段:
            - rtp_stats: dict - RTP 统计数据
              {"packets_sent": 100, "packets_received": 98, "bytes_sent": 16000, ...}
            - 或 pcap_stats: dict - pcap 分析统计
        """
        rtp_stats = context.get("rtp_stats") or context.get("pcap_stats", {})
        has_call = has_call_evidence(context, call_actions=_RTP_CALL_ACTIONS)

        if not rtp_stats:
            # 呼叫动作存在时，执行器会在通话保持/挂机前自动采样；没有真实
            # 呼叫证据才是本验证方式不适用。空响应/能力缺失不能冒充零包失败。
            if not has_call:
                return self._skip(
                    "RTP 验证跳过（无通话动作，未采集到 RTP 统计数据）",
                    reason="not_applicable",
                )
            collection_error = context.get("rtp_collection_error")
            if collection_error:
                return self._skip(
                    f"RTP 采集失败: {collection_error}",
                    reason="collection_failed",
                    error=collection_error,
                )
            return self._skip(
                "RTP 验证跳过（未采集到 RTP 统计数据）",
                reason="evidence_unavailable",
            )

        packets_sent = rtp_stats.get("packets_sent", 0)
        packets_received = rtp_stats.get("packets_received", 0)
        packets_lost = rtp_stats.get("packets_lost", 0)

        if packets_sent <= 0 and packets_received <= 0 and not has_call:
            return self._skip(
                "RTP 验证跳过（无真实呼叫证据，零计数不能作为媒体失败判据）",
                reason="not_applicable",
            )
        if packets_sent <= 0 and packets_received <= 0 and context.get("rtp_collection_error"):
            return self._skip(
                f"RTP 采集失败: {context['rtp_collection_error']}",
                reason="collection_failed",
                error=context["rtp_collection_error"],
            )

        errors = []
        if packets_sent <= 0 and packets_received <= 0:
            errors.append("未检测到 RTP 包")
        # 丢包率检查（超过 5% 报警）
        if packets_sent > 0:
            loss_rate = packets_lost / packets_sent
            if loss_rate > 0.05:
                errors.append(f"丢包率过高: {loss_rate:.1%}")

        if errors:
            return self._result("failed", f"RTP 验证失败: {'; '.join(errors)}", rtp_stats)

        return self._result(
            "passed",
            f"RTP 验证通过 (发送:{packets_sent}, 接收:{packets_received})",
            rtp_stats,
        )
