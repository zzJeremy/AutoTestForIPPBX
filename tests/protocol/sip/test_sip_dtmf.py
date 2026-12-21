"""
SipDtmf 模块单元测试

覆盖三种模式发送、digits 合法性校验、mock 模式记录。
依据: ADR-003 M5, T-M5-6
"""


import pytest

from app.protocol.sip.sip_dtmf import (
    DtmfMode,
    SipDtmf,
    build_feature_code,
    send_cancel_all_supplementary,
    send_change_password,
)


# --- Mock ---
class MockEndpoint:
    def __init__(self):
        self.mock_mode = True

    async def run_in_pjsip_thread(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


class MockCall:
    def __init__(self):
        self.call_id = "test-call-001"
        self.pjsip_call = None


# --- Fixtures ---
@pytest.fixture
def endpoint():
    return MockEndpoint()


@pytest.fixture
def call():
    return MockCall()


@pytest.fixture
def dtmf(endpoint, call):
    return SipDtmf(call=call, endpoint=endpoint, mode=DtmfMode.RFC2833, ua_id="ua-1")


# --- Tests ---


class TestDtmfMode:
    """DtmfMode 枚举测试"""

    def test_all_modes(self):
        assert DtmfMode.RFC2833.value == "rfc2833"
        assert DtmfMode.SIP_INFO.value == "sip_info"
        assert DtmfMode.INBAND.value == "inband"

    def test_mode_is_string(self):
        assert isinstance(DtmfMode.RFC2833, str)


class TestValidateDigits:
    """digits 合法性校验测试"""

    def test_valid_digits(self):
        SipDtmf.validate_digits("0123456789*#ABCD")
        SipDtmf.validate_digits("123")
        SipDtmf.validate_digits("*57*1001")
        SipDtmf.validate_digits("#57#")

    def test_empty_digits_ok(self):
        SipDtmf.validate_digits("")  # 不抛异常

    def test_invalid_digit_lowercase(self):
        # 小写 a-d 也合法
        SipDtmf.validate_digits("abcd")

    def test_invalid_digit_xyz(self):
        with pytest.raises(ValueError, match="Invalid DTMF characters"):
            SipDtmf.validate_digits("XYZ")

    def test_invalid_digit_special(self):
        with pytest.raises(ValueError, match="Invalid DTMF characters"):
            SipDtmf.validate_digits("123!")

    def test_invalid_digit_space(self):
        with pytest.raises(ValueError, match="Invalid DTMF characters"):
            SipDtmf.validate_digits("1 2 3")


class TestSipDtmfInit:
    """SipDtmf 初始化测试"""

    def test_default_mode(self, endpoint, call):
        dtmf = SipDtmf(call=call, endpoint=endpoint)
        assert dtmf.mode == DtmfMode.RFC2833

    def test_custom_mode(self, endpoint, call):
        dtmf = SipDtmf(call=call, endpoint=endpoint, mode=DtmfMode.SIP_INFO)
        assert dtmf.mode == DtmfMode.SIP_INFO

    def test_mode_readonly(self, dtmf):
        """mode 属性是只读的"""
        with pytest.raises(AttributeError):
            dtmf.mode = DtmfMode.SIP_INFO

    def test_initial_sent_digits_empty(self, dtmf):
        assert dtmf.sent_digits == []


class TestSendMock:
    """Mock 模式发送测试"""

    async def test_send_single_digit(self, dtmf):
        await dtmf.send("1")
        assert dtmf.sent_digits == ["1"]

    async def test_send_multiple_digits_separate_calls(self, dtmf):
        await dtmf.send("1")
        await dtmf.send("2")
        await dtmf.send("3")
        assert dtmf.sent_digits == ["1", "2", "3"]

    async def test_send_digit_string(self, dtmf):
        """发送多位 DTMF 字符串"""
        await dtmf.send("1234")
        assert dtmf.sent_digits == ["1234"]

    async def test_send_with_duration(self, dtmf):
        await dtmf.send("5", duration_ms=300)
        assert dtmf.sent_digits == ["5"]

    async def test_send_empty_noop(self, dtmf):
        """空字符串不发送"""
        await dtmf.send("")
        assert dtmf.sent_digits == []

    async def test_send_triggers_callback(self, dtmf):
        events = []
        dtmf.on_dtmf_sent(lambda d: events.append(d))

        await dtmf.send("9")
        assert len(events) == 1
        assert events[0]["digits"] == "9"
        assert events[0]["mode"] == "rfc2833"
        assert events[0]["ua_id"] == "ua-1"

    async def test_send_star_pound(self, dtmf):
        """发送 * 和 # 字符"""
        await dtmf.send("*57*1001")
        assert dtmf.sent_digits == ["*57*1001"]

    async def test_send_with_sip_info_mode(self, endpoint, call):
        dtmf = SipDtmf(call=call, endpoint=endpoint, mode=DtmfMode.SIP_INFO)
        await dtmf.send("1")
        assert dtmf.sent_digits == ["1"]


class TestSendInvalid:
    """非法输入测试"""

    async def test_invalid_digits_raises(self, dtmf):
        with pytest.raises(ValueError, match="Invalid DTMF characters"):
            await dtmf.send("XYZ")

    async def test_invalid_does_not_record(self, dtmf):
        with pytest.raises(ValueError):
            await dtmf.send("12X3")
        assert dtmf.sent_digits == []


class TestCallbacks:
    """回调系统测试"""

    async def test_multiple_callbacks(self, dtmf):
        events_a = []
        events_b = []
        dtmf.on_dtmf_sent(lambda d: events_a.append(d))
        dtmf.on_dtmf_sent(lambda d: events_b.append(d))

        await dtmf.send("1")
        assert len(events_a) == 1
        assert len(events_b) == 1

    async def test_callback_exception_does_not_break(self, dtmf):
        def bad_cb(data):
            raise RuntimeError("boom")

        dtmf.on_dtmf_sent(bad_cb)
        # 不应抛异常
        await dtmf.send("1")
        assert dtmf.sent_digits == ["1"]


class TestInbandMode:
    """INBAND 模式测试"""

    async def test_inband_mock_mode_records(self, endpoint, call):
        """Mock 模式下 INBAND 也能正常记录"""
        dtmf = SipDtmf(call=call, endpoint=endpoint, mode=DtmfMode.INBAND)
        await dtmf.send("1")
        assert dtmf.sent_digits == ["1"]

    async def test_inband_real_mode_no_pjsua2_degrades_gracefully(self):
        """真实模式下 INBAND 无 pjsua2 时优雅降级（不抛 RuntimeError）

        BUG-A4 修复：INBAND 模式不再抛 RuntimeError，改为 logger.warning + 返回。
        """

        class RealEndpoint:
            mock_mode = False

        call = MockCall()
        dtmf = SipDtmf(call=call, endpoint=RealEndpoint(), mode=DtmfMode.INBAND)
        # 不应抛异常：无 pjsua2 时 logger.warning 并返回
        await dtmf.send("1")


class TestRequirementFeatureCodes:
    """F210/F211/F217/F218/F221/F222 需求功能码映射。"""

    @pytest.mark.parametrize(
        ("name", "kwargs", "expected"),
        [
            ("alarm_set", {"hhmm": "0830"}, "*55*0830#"),
            ("alarm_set_periodic", {"hhmm": "0830", "dd": "01"}, "*55*0830*01#"),
            ("alarm_cancel", {}, "#55#"),
            ("callback_on_busy", {}, "*59#"),
            ("callback_on_busy_cancel", {}, "#59#"),
            ("pickup_specific", {"dn": "634998"}, "*11*634998#"),
            ("pickup_group", {}, "*11#"),
            ("cancel_all_supplementary", {"ssss": "1234"}, "#22*1234#"),
            (
                "change_password",
                {"old_pwd": "0000", "new_pwd1": "1234", "new_pwd2": "1234"},
                "*77*0000*1234*1234#",
            ),
        ],
    )
    def test_requirement_mapping(self, name, kwargs, expected):
        code = build_feature_code(name, **kwargs)
        assert code == expected
        SipDtmf.validate_digits(code)

    @pytest.mark.parametrize("hhmm", ["0000", "0800", "2359"])
    def test_alarm_time_valid_boundaries(self, hhmm):
        assert build_feature_code("alarm_set", hhmm=hhmm) == f"*55*{hhmm}#"

    @pytest.mark.parametrize(
        "hhmm",
        ["", None, 830, "730", "07300", "2400", "2360", "9999", "08a0", "１２３４"],
    )
    def test_alarm_time_invalid_boundaries(self, hhmm):
        with pytest.raises(ValueError):
            build_feature_code("alarm_set", hhmm=hhmm)

    @pytest.mark.parametrize("dd", ["00", "01", "31", "99"])
    def test_periodic_alarm_dd_valid_boundaries_are_preserved(self, dd):
        code = build_feature_code("alarm_set_periodic", hhmm="2359", dd=dd)
        assert code == f"*55*2359*{dd}#"

    @pytest.mark.parametrize(
        "dd",
        ["", None, 0, 100, "0", "1", "100", "-1", "1.0", "１２"],
    )
    def test_periodic_alarm_dd_must_be_two_ascii_digits(self, dd):
        with pytest.raises(ValueError):
            build_feature_code("alarm_set_periodic", hhmm="0830", dd=dd)

    @pytest.mark.parametrize("dn", ["", None, "abc", "12 3"])
    def test_pickup_specific_requires_non_empty_valid_dn(self, dn):
        with pytest.raises(ValueError):
            build_feature_code("pickup_specific", dn=dn)

    @pytest.mark.parametrize("ssss", ["0000", "0001", "9999"])
    def test_cancel_all_password_valid_boundaries(self, ssss):
        assert (
            build_feature_code("cancel_all_supplementary", ssss=ssss)
            == f"#22*{ssss}#"
        )

    @pytest.mark.parametrize(
        "ssss", ["", None, 1234, "123", "12345", "12a4", "１２３４"]
    )
    def test_cancel_all_password_invalid_boundaries(self, ssss):
        with pytest.raises(ValueError):
            build_feature_code("cancel_all_supplementary", ssss=ssss)

    @pytest.mark.parametrize("field", ["old_pwd", "new_pwd1", "new_pwd2"])
    @pytest.mark.parametrize(
        "value", ["", None, 1234, "123", "12345", "12a4", "１２３４"]
    )
    def test_change_password_each_field_requires_four_ascii_digits(self, field, value):
        kwargs = {"old_pwd": "0000", "new_pwd1": "1234", "new_pwd2": "1234"}
        kwargs[field] = value
        with pytest.raises(ValueError):
            build_feature_code("change_password", **kwargs)

    def test_change_password_rejects_mismatched_confirmation(self):
        with pytest.raises(ValueError):
            build_feature_code(
                "change_password", old_pwd="0000", new_pwd1="1234", new_pwd2="5678"
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("args", "expected"),
        [((), "#22*0000#"), (("1234",), "#22*1234#")],
    )
    async def test_send_cancel_all_records_actual_dtmf(self, dtmf, args, expected):
        result = await send_cancel_all_supplementary("ua-1", *args, dtmf=dtmf)
        assert result == {"ua_id": "ua-1", "code": expected, "status": "sent"}
        assert dtmf.sent_digits == [expected]

    @pytest.mark.asyncio
    async def test_send_change_password_records_actual_dtmf(self, dtmf):
        result = await send_change_password(
            "ua-1", "0000", "1234", "1234", dtmf=dtmf
        )
        assert result == {
            "ua_id": "ua-1",
            "code": "*77*0000*1234*1234#",
            "status": "sent",
        }
        assert dtmf.sent_digits == ["*77*0000*1234*1234#"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("old_pwd", "new_pwd1", "new_pwd2"),
        [
            ("123", "1234", "1234"),
            ("0000", "12a4", "12a4"),
            ("0000", "1234", "5678"),
            ("", "1234", "1234"),
        ],
    )
    async def test_invalid_password_does_not_send_dtmf(
        self, dtmf, old_pwd, new_pwd1, new_pwd2
    ):
        with pytest.raises(ValueError):
            await send_change_password(
                "ua-1", old_pwd, new_pwd1, new_pwd2, dtmf=dtmf
            )
        assert dtmf.sent_digits == []

    def test_unknown_feature_code_is_rejected(self):
        with pytest.raises(KeyError, match="Unknown feature code"):
            build_feature_code("not_a_feature")
