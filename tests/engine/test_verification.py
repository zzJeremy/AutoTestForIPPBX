"""
验证执行器测试。

测试 VerificationRunner wrapper 委托、convert 事件格式不变、空事件处理。
本阶段保持验证器的宽松/严格语义不变。
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.engine.verification import VerificationRunner
from app.models.test_case import Module, TestCase, YesNo


class MockRegistry:
    """最小 mock 注册表"""

    def __init__(self):
        self._plugins = {}

    def get(self, name):
        return self._plugins.get(name)


@pytest.fixture
def mock_registry():
    return MockRegistry()


@pytest.fixture
def mock_context():
    context = MagicMock()
    context.device_config = {}
    return context


@pytest.fixture
def test_case():
    return TestCase(
        id=1,
        case_id="TC-001",
        case_name="Test Case",
        module=Module.BASIC_CALL,
        test_steps=None,
        caller_number="633001",
        callee_number="633002",
        verify_method=None,
        verify_points=None,
        timeout_sec=30,
        retry_count=1,
        is_concurrent=YesNo.NO,
        need_capture=YesNo.NO,
        steps=None,
        parameters=None,
        domain=None,
    )


def _action(action, status="passed", data=None):
    return {"action": action, "status": status, "data": data or {}, "params": {}}


class TestVerificationRunner:
    """测试 VerificationRunner"""

    @pytest.mark.asyncio
    async def test_verify_no_method_returns_passed(self, mock_registry, mock_context, test_case):
        """无验证方法时返回 passed"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = None
        result = await runner.verify(test_case, mock_context, [])
        assert result["passed"] is True
        assert "跳过验证" in result["message"]

    @pytest.mark.asyncio
    async def test_verify_none_string_returns_passed(self, mock_registry, mock_context, test_case):
        """verify_method='none' 返回 passed"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "none"
        result = await runner.verify(test_case, mock_context, [])
        assert result["passed"] is True

    @pytest.mark.asyncio
    async def test_verify_no_sip_call_strict_skips_when_collection_unavailable(
        self, mock_registry, mock_context, test_case
    ):
        """strict: 有呼叫动作但 SipManager/抓包能力缺失时显式 skipped。"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "SIP信令"
        result = await runner.verify(test_case, mock_context, [_action("call")])
        assert result["passed"] is False
        assert result["status"] == "skipped"
        assert result["details"][0]["reason"] == "collection_failed"

    @staticmethod
    def _steps_for_method(method):
        if method == "RTP媒体":
            return [_action("call"), _action("wait")]
        return {
            "SIP信令": [_action("call")],
            "话机状态": [_action("call")],
            "Web网管": [_action("navigate")],
            "SSH命令": [_action("ssh")],
        }[method]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method, expected_status",
        [
            ("SIP信令", "skipped"),
            ("RTP媒体", "skipped"),
            ("话机状态", "skipped"),
            ("Web网管", "failed"),
            ("SSH命令", "failed"),
        ],
    )
    async def test_missing_required_verification_data_strict_classified_by_capability(
        self, mock_registry, mock_context, test_case, method, expected_status
    ):
        """采集能力缺失 skipped；已有动作但必需页面/命令证据缺失仍 failed。"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = method
        result = await runner.verify(
            test_case, mock_context, self._steps_for_method(method)
        )
        assert result["passed"] is False
        assert result["status"] == expected_status

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method", ["SIP信令", "RTP媒体", "话机状态", "Web网管", "SSH命令"]
    )
    async def test_missing_required_verification_data_lenient_skipped_not_passed(
        self, mock_registry, mock_context, test_case, method
    ):
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = method
        with patch(
            "app.config.get_settings",
            return_value=MagicMock(verify_policy="lenient"),
        ):
            result = await runner.verify(
                test_case, mock_context, self._steps_for_method(method)
            )
        assert result["passed"] is False
        assert result["status"] == "skipped"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method", ["SIP信令", "RTP媒体", "话机状态", "Web网管", "SSH命令"]
    )
    async def test_method_without_action_or_context_is_neutral_skip(
        self, mock_registry, mock_context, test_case, method
    ):
        """只勾选验证方式、没有对应动作/上下文时，不得制造 test_complete 失败。"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = method
        result = await runner.verify(test_case, mock_context, [])

        assert result["passed"] is True
        assert result["status"] == "skipped"
        assert result["neutral"] is True
        assert result["details"][0]["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_transferred_phone_without_rtp_or_web_context_is_not_false_failure(
        self, mock_registry, mock_context, test_case
    ):
        """回归 TC-PBXATND-003：transferred 兼容 connected，无采样/Web 上下文 neutral skip。"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "话机状态,RTP媒体,Web网管,设备配置"
        test_case.verify_points = "验证通话"
        test_case.caller_number = ""
        test_case.callee_number = ""
        steps = [_action(
            "transfer", data={"ua_id": "633001", "status": "transferred"}
        )]

        result = await runner.verify(test_case, mock_context, steps)

        assert result["passed"] is True
        assert result["status"] == "passed"
        assert [item["verifier"] for item in result["details"][1:]] == [
            "RTP媒体", "Web网管", "设备配置",
        ]
        assert all(
            item["reason"] == "not_applicable" for item in result["details"][1:]
        )

    @pytest.mark.asyncio
    async def test_inapplicable_cdr_does_not_query_database(
        self, mock_registry, mock_context, test_case
    ):
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "CDR话单"

        with patch(
            "app.services.cdr_collector.CdrDataCollector.from_settings"
        ) as collector_factory:
            result = await runner.verify(test_case, mock_context, [])

        assert result["passed"] is True
        assert result["status"] == "skipped"
        collector_factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_device_config_without_numbers_or_business_judge_neutral_skip(
        self, mock_registry, mock_context, test_case
    ):
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "设备配置"
        test_case.caller_number = None
        test_case.callee_number = None
        test_case.verify_points = "页面显示正常"

        result = await runner.verify(test_case, mock_context, [])

        assert result["passed"] is True
        assert result["status"] == "skipped"
        assert result["details"][0]["reason"] == "not_applicable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method, collector_path, error",
        [
            ("CDR话单", "app.services.cdr_collector.CdrDataCollector.from_settings", "cdr mysql down"),
            ("告警日志", "app.services.alarm_collector.AlarmCollector.from_settings", "alarm mysql down"),
        ],
    )
    async def test_collection_exception_is_skipped_not_product_failure(
        self, mock_registry, mock_context, test_case, method, collector_path, error
    ):
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = method
        test_case.verify_points = "出现 LOS 告警" if method == "告警日志" else None
        steps = [_action("call")] if method == "CDR话单" else [_action("check_alarm")]
        with patch(collector_path, side_effect=RuntimeError(error)):
            result = await runner.verify(test_case, mock_context, steps)
        assert result["passed"] is False
        assert result["status"] == "skipped"
        assert result["details"][0]["reason"] == "collection_failed"
        assert error in result["message"]

    @pytest.mark.asyncio
    async def test_alarm_expectation_without_alarm_action_is_neutral_and_does_not_query(
        self, mock_registry, mock_context, test_case
    ):
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "告警日志"
        test_case.verify_points = "出现 LOS 告警"
        with patch(
            "app.services.alarm_collector.AlarmCollector.from_settings"
        ) as collector_factory:
            result = await runner.verify(test_case, mock_context, [_action("call")])

        assert result["passed"] is True
        assert result["status"] == "skipped"
        assert result["neutral"] is True
        assert result["details"][0]["reason"] == "not_applicable"
        collector_factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_verify_service_called(self, mock_registry, mock_context, test_case):
        """验证服务被调用并返回结构正确"""
        runner = VerificationRunner(mock_registry)
        test_case.verify_method = "SSH命令"

        with patch("app.services.verify_service.VerifyService") as mock_service_class:
            mock_service = MagicMock()
            mock_result = MagicMock()
            mock_result.passed = True
            mock_result.verifier = "SshVerifier"
            mock_result.message = "OK"
            mock_result.details = {}
            mock_service.verify = AsyncMock(return_value=[mock_result])
            mock_service_class.return_value = mock_service

            result = await runner.verify(test_case, mock_context, [_action("ssh")])

        assert result["passed"] is True
        assert "message" in result
        mock_service.verify.assert_awaited_once()

    def test_convert_empty_events(self, test_case):
        """空事件返回空列表"""
        result = VerificationRunner.convert_signal_events_to_traces([], test_case)
        assert result == []

    def test_convert_calling_event(self, test_case):
        """calling 状态转换为 INVITE outgoing"""
        events = [{"state": "calling", "sip_code": None}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        assert len(result) == 1
        assert result[0]["method"] == "INVITE"
        assert result[0]["direction"] == "outgoing"
        assert result[0]["from"] == "633001"
        assert result[0]["to"] == "633002"

    def test_convert_early_event(self, test_case):
        """early 状态转换为 180"""
        events = [{"state": "early", "sip_code": 180}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        assert len(result) == 1
        assert result[0]["method"] == "180"
        assert result[0]["direction"] == "incoming"

    def test_convert_confirmed_event(self, test_case):
        """confirmed 状态转换为 200 + ACK"""
        events = [{"state": "confirmed", "sip_code": None}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        assert len(result) == 2
        methods = [t["method"] for t in result]
        assert "200" in methods
        assert "ACK" in methods

    def test_convert_disconnected_event(self, test_case):
        """disconnected 状态转换为 BYE"""
        events = [{"state": "disconnected", "sip_code": 200}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        methods = [t["method"] for t in result]
        assert "BYE" in methods

    def test_convert_disconnected_with_failure_code(self, test_case):
        """disconnected 带失败码时额外记录状态码"""
        events = [{"state": "disconnected", "sip_code": 486}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        methods = [t["method"] for t in result]
        assert "BYE" in methods
        assert "486" in methods

    def test_convert_tsx_event(self, test_case):
        """tsx 事务事件转换"""
        events = [{"state": "tsx", "sip_method": "invite", "sip_code": 100, "role": "UAC"}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        assert len(result) == 2
        assert result[0]["method"] == "INVITE"
        assert result[0]["direction"] == "outgoing"
        assert result[1]["method"] == "100"

    def test_convert_incoming_event(self, test_case):
        """incoming 状态转换为 INVITE incoming"""
        events = [{"state": "incoming", "sip_code": None}]
        result = VerificationRunner.convert_signal_events_to_traces(events, test_case)
        assert len(result) == 1
        assert result[0]["method"] == "INVITE"
        assert result[0]["direction"] == "incoming"