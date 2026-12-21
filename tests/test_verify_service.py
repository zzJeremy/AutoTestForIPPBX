"""
验证服务和验证器单元测试
"""

import pytest

from app.services.verifiers.alarm import AlarmVerifier
from app.services.verifiers.cdr import CdrVerifier
from app.services.verifiers.rtp import RtpVerifier
from app.services.verifiers.sip_signal import SipSignalVerifier
from app.services.verifiers.ssh import SshVerifier
from app.services.verifiers.web import WebVerifier
from app.services.verify_service import VerifyService

# ---- SipSignalVerifier ----


class TestSipSignalVerifier:
    """SIP 信令验证器测试"""

    @pytest.mark.asyncio
    async def test_valid_call_sequence(self):
        """完整呼叫序列应通过"""
        verifier = SipSignalVerifier()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "100"},
                {"method": "180"},
                {"method": "200"},
                {"method": "ACK"},
                {"method": "BYE"},
            ],
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_minimum_sequence(self):
        """最小序列应通过"""
        verifier = SipSignalVerifier()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "200"},
                {"method": "ACK"},
                {"method": "BYE"},
            ],
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_missing_bye(self):
        """缺少 BYE 但 INVITE+200 已见且无负向 CDR 证据：按抓包漏采降级通过。"""
        verifier = SipSignalVerifier()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "200"},
                {"method": "ACK"},
            ],
        }
        result = await verifier.verify(context, policy="strict")
        assert result.passed is True
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_no_traces(self):
        """无呼叫动作且无信令数据：neutral skip，不是失败证据"""
        verifier = SipSignalVerifier()
        result = await verifier.verify({})
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_raw_traces_parsing(self):
        """原始文本解析"""
        verifier = SipSignalVerifier()
        context = {
            "raw_traces": "INVITE sip:633001@198.51.100.1 SIP/2.0\nSIP/2.0 200 OK\nACK sip:633001 SIP/2.0\nBYE sip:633001 SIP/2.0",
        }
        result = await verifier.verify(context)
        assert result.passed is True


# ---- CdrVerifier ----


class TestCdrVerifier:
    """CDR 话单验证器测试"""

    @pytest.mark.asyncio
    async def test_valid_cdr(self):
        """有效 CDR 应通过"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 10,
                "end_reason": "NORMAL",
            },
            "caller_number": "633001",
            "callee_number": "633002",
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_caller_mismatch(self):
        """主叫不匹配应失败"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633003",
                "callee": "633002",
                "duration": 10,
                "end_reason": "NORMAL",
            },
            "caller_number": "633001",
        }
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_zero_duration(self):
        """零时长应失败"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 0,
                "end_reason": "NORMAL",
            },
        }
        result = await verifier.verify(context, policy="strict")
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_no_cdr_data(self):
        """无呼叫动作且无 CDR 数据：neutral skip"""
        verifier = CdrVerifier()
        result = await verifier.verify({})
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"


# ---- RtpVerifier ----


class TestRtpVerifier:
    """RTP 验证器测试"""

    @pytest.mark.asyncio
    async def test_valid_rtp(self):
        """有效 RTP 统计应通过"""
        verifier = RtpVerifier()
        context = {
            "rtp_stats": {
                "packets_sent": 100,
                "packets_received": 98,
                "packets_lost": 2,
            }
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_no_packets(self):
        """无 RTP 包应失败"""
        verifier = RtpVerifier()
        context = {"rtp_stats": {"packets_sent": 0, "packets_received": 0}}
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_high_loss_rate(self):
        """高丢包率应失败"""
        verifier = RtpVerifier()
        context = {
            "rtp_stats": {
                "packets_sent": 100,
                "packets_received": 50,
                "packets_lost": 50,
            }
        }
        result = await verifier.verify(context)
        assert result.passed is False


# ---- SshVerifier ----


class TestSshVerifier:
    """SSH 验证器测试"""

    @pytest.mark.asyncio
    async def test_matching_pattern(self):
        """匹配模式应通过"""
        verifier = SshVerifier()
        context = {
            "ssh_output": "Alarm: LOS detected on E1 port 1",
            "expected_patterns": [r"LOS.*detected"],
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_no_match(self):
        """不匹配应失败"""
        verifier = SshVerifier()
        context = {
            "ssh_output": "No alarms found",
            "expected_patterns": [r"LOS.*detected"],
        }
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_no_output(self):
        """无 SSH 动作且无输出：neutral skip"""
        verifier = SshVerifier()
        result = await verifier.verify({})
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_verify_points_parsing(self):
        """从 verify_points 提取模式"""
        verifier = SshVerifier()
        context = {
            "ssh_output": "显示 告警列表\nLOS alarm active",
            "verify_points": "检查显示 告警列表",
        }
        result = await verifier.verify(context)
        assert result.passed is True


# ---- WebVerifier ----


class TestWebVerifier:
    """Web 验证器测试"""

    @pytest.mark.asyncio
    async def test_valid_page(self):
        """有效页面应通过"""
        verifier = WebVerifier()
        context = {"http_status": 200, "page_title": "IPPBX管理", "session_valid": True}
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_http_error(self):
        """HTTP 错误应失败"""
        verifier = WebVerifier()
        context = {"http_status": 500}
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_missing_dom_element(self):
        """缺少 DOM 元素应失败"""
        verifier = WebVerifier()
        context = {
            "http_status": 200,
            "dom_elements": [{"selector": "#login-form", "found": False}],
        }
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_keyword_list_marker_stripping(self):
        """从 verify_points 中正确剥离列表编号"""
        verifier = WebVerifier()
        # 带编号的行："1. 告警列表中的内容完整" -> 提取 "告警列表中的内容完整" 或去编号后整行
        ctx = {
            "http_status": 200,
            "page_title": "号码配置",
            "page_text": "号码 633001 已启用",
            "verify_points": "1. 告警列表中的内容完整\n2. 网管页面配置/状态回读与下发一致，保存应用成功",
        }
        result = await verifier.verify(ctx)
        # generic fragments 被过滤掉，仅剩 "告警列表中的内容完整" 可能留存，若作为关键词应与 page_text 子串匹配
        assert result.passed or "页面未包含期望内容" not in (result.message or ""), \
            f"Expected not '页面未包含期望内容' but got {result.message}"

    @pytest.mark.asyncio
    async def test_keyword_generic_fragments_filtered(self):
        """通用占位表述如 '与模拟场景一致' 应被过滤，不应误判为页面缺失"""
        verifier = WebVerifier()
        ctx = {
            "http_status": 200,
            "page_title": "号码配置",
            "page_text": "号码 633001 已启用",
            "verify_points": "3. 告警/日志生成、存储、显示与模拟场景一致\n4. 验证告警列表中的内容完整",
        }
        result = await verifier.verify(ctx)
        # generic phrases 被过滤后，expected_keywords 为空 → 触发 missing_page_text=False → 直接 pass
        assert result.passed is True, f"Expected passed=True but got {result.message}"

    @pytest.mark.asyncio
    async def test_keyword_still_valid_for_real_text(self):
        """真实页面出现的关键词仍可被校验"""
        verifier = WebVerifier()
        ctx = {
            "http_status": 200,
            "page_title": "号码配置",
            "page_text": "号码 633001 已启用，配置已保存",
            "verify_points": "1. 显示号码 633001",
        }
        result = await verifier.verify(ctx)
        # "号码 633001" 在 page_text 中 → 通过
        assert result.passed is True, f"Expected passed=True but got {result.message}: {result.details}"

    @pytest.mark.asyncio
    async def test_prose_quantifier_list_assertion_not_literal(self):
        """“显示/包含所有已配置…”是验收口径，不应按页面字面文案误判失败。"""
        verifier = WebVerifier()
        ctx = {
            "http_status": 200,
            "page_title": "时钟源配置",
            "page_text": "时钟源列表\n板位 时钟类型\n1 本地时钟",
            "verify_points": "1. 页面配置列表可正常显示所有已配时钟信息\n2. 网管页面配置/状态回读与下发一致，保存应用成功",
        }
        result = await verifier.verify(ctx)
        assert result.passed is True, result.message

    @pytest.mark.asyncio
    async def test_expired_session(self):
        """Session 过期应失败"""
        verifier = WebVerifier()
        context = {"http_status": 200, "session_valid": False}
        result = await verifier.verify(context)
        assert result.passed is False


# ---- AlarmVerifier ----


class TestAlarmVerifier:
    """告警验证器测试"""

    @pytest.mark.asyncio
    async def test_alarm_found(self):
        """找到告警应通过"""
        verifier = AlarmVerifier()
        context = {
            "alarms": [
                {
                    "type": "LOS",
                    "message": "E1 LOS alarm",
                    "level": "critical",
                    "active": True,
                }
            ],
            "expected_alarm_type": "LOS",
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_alarm_cleared(self):
        """告警清除应通过"""
        verifier = AlarmVerifier()
        context = {
            "alarms": [{"type": "LOS", "active": False}],
            "alarm_cleared": True,
        }
        result = await verifier.verify(context)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_alarm_not_cleared(self):
        """告警未清除应失败"""
        verifier = AlarmVerifier()
        context = {
            "alarms": [{"type": "LOS", "active": True}],
            "alarm_cleared": True,
        }
        result = await verifier.verify(context)
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_wrong_alarm_type(self):
        """错误告警类型应失败"""
        verifier = AlarmVerifier()
        context = {
            "alarms": [{"type": "RAI", "message": "RAI alarm"}],
            "expected_alarm_type": "LOS",
        }
        result = await verifier.verify(context, policy="strict")
        assert result.passed is False


# ---- VerifyService ----


class TestVerifyService:
    """验证服务测试"""

    @pytest.mark.asyncio
    async def test_single_method(self):
        """单个验证方法"""
        service = VerifyService()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "200"},
                {"method": "ACK"},
                {"method": "BYE"},
            ],
        }
        results = await service.verify("SIP信令", context)
        assert len(results) == 1
        assert results[0].passed is True

    @pytest.mark.asyncio
    async def test_multiple_methods(self):
        """多个验证方法"""
        service = VerifyService()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "200"},
                {"method": "ACK"},
                {"method": "BYE"},
            ],
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 10,
                "end_reason": "NORMAL",
            },
        }
        results = await service.verify("SIP信令,CDR话单", context)
        assert len(results) == 2
        assert all(r.passed for r in results)

    @pytest.mark.asyncio
    async def test_unknown_method(self):
        """未知验证方法应返回失败"""
        service = VerifyService()
        results = await service.verify("未知方法", {})
        assert len(results) == 1
        assert results[0].passed is False

    @pytest.mark.asyncio
    async def test_list_input(self):
        """列表输入"""
        service = VerifyService()
        context = {"rtp_stats": {"packets_sent": 100, "packets_received": 98}}
        results = await service.verify(["RTP媒体"], context)
        assert len(results) == 1
        assert results[0].passed is True

    @pytest.mark.asyncio
    async def test_empty_method(self):
        """空验证方法"""
        service = VerifyService()
        results = await service.verify("", {})
        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_all_methods_list(self):
        """列出所有验证方法"""
        service = VerifyService()
        methods = service.all_methods()
        assert "SIP信令" in methods
        assert "CDR话单" in methods
        assert "RTP媒体" in methods
