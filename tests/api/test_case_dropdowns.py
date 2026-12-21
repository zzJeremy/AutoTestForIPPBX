"""`/api/case/dropdowns` 契约测试（F-01）。

验证方式组必须由后端唯一事实源下发，避免前端静态 8 项与后端 10 项漂移。
"""

import pytest

from app.api.routers.case_dropdowns import get_dropdowns
from app.services.verify_methods import VERIFY_METHODS

pytestmark = pytest.mark.unit

EXPECTED_VERIFY_METHODS = {
    "SIP信令",
    "CDR话单",
    "SSH命令",
    "Web网管",
    "RTP媒体",
    "话机状态",
    "告警日志",
    "设备配置",
    "PBX日志",
    "模拟线路",
}


async def test_dropdowns_exposes_verify_method_group():
    response = await get_dropdowns()
    groups = {group["key"]: group for group in response.data["groups"]}

    assert "verify_method" in groups
    group = groups["verify_method"]
    assert group["label"] == "验证方式"
    assert len(group["options"]) == 10
    assert set(group["options"]) == EXPECTED_VERIFY_METHODS
    # 评审报告点名的两项必须在列
    assert "PBX日志" in group["options"]
    assert "模拟线路" in group["options"]


async def test_dropdowns_verify_method_matches_backend_whitelist():
    response = await get_dropdowns()
    groups = {group["key"]: group for group in response.data["groups"]}
    options = groups["verify_method"]["options"]

    assert set(options) == set(VERIFY_METHODS)
    # 全部后端白名单项都必须出现（不能少发）
    assert set(VERIFY_METHODS) <= set(options)
    # 顺序稳定（sorted），便于前端直接消费
    assert options == sorted(VERIFY_METHODS)
