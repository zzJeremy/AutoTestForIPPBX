"""0B.4 选择器配置完整性校验测试。"""

import copy

import pytest

from app.web.page_base import PBXPageBase
from app.web.selectors import (
    SelectorConfigError,
    load_selectors,
    validate_selectors,
)
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


def _valid_selectors():
    return copy.deepcopy(load_selectors())


def test_shipped_selectors_are_valid():
    data = load_selectors()
    assert data["common"]["layer_msg_success"] != data["common"]["layer_msg_error"]


def test_missing_common_selector_fails():
    data = _valid_selectors()
    del data["common"]["layer_msg_error"]

    with pytest.raises(SelectorConfigError, match="common.layer_msg_error"):
        validate_selectors(data)


def test_missing_page_group_fails():
    data = _valid_selectors()
    del data["route_config"]

    with pytest.raises(SelectorConfigError, match="page group: route_config"):
        validate_selectors(data)


def test_missing_page_key_fails():
    data = _valid_selectors()
    del data["user_config"]["number_config"]

    with pytest.raises(SelectorConfigError, match="user_config.number_config"):
        validate_selectors(data)


def test_missing_page_url_fails():
    data = _valid_selectors()
    del data["logging"]["alarm_log"]["url"]

    with pytest.raises(SelectorConfigError, match="logging.alarm_log.url"):
        validate_selectors(data)


def test_broad_success_selector_is_rejected():
    data = _valid_selectors()
    data["common"]["layer_msg_success"] = ".layui-layer-msg"

    with pytest.raises(SelectorConfigError, match="broad .layui-layer-msg"):
        validate_selectors(data)


def test_success_and_error_selectors_must_differ():
    data = _valid_selectors()
    data["common"]["layer_msg_error"] = data["common"]["layer_msg_success"]

    with pytest.raises(SelectorConfigError, match="must differ"):
        validate_selectors(data)


def test_page_creation_rejects_full_config_with_missing_key():
    data = _valid_selectors()
    del data["common"]["layer_msg_error"]

    class _Page(PBXPageBase):
        PAGE_NAME = "测试页"

        def _load_page_selectors(self):
            return {}

    session = PBXSession(
        device_id="dev1", base_url="http://198.51.100.45", username="u", password="p"
    )

    with pytest.raises(SelectorConfigError, match="common.layer_msg_error"):
        _Page(session, data)
