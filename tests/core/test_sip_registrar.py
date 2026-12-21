"""first_registrar 跨层纯函数回归测试。"""

import pytest

from app.core.sip_registrar import first_registrar

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ""),
        ("   ", ""),
        (", ,", ""),
        ("198.51.100.1", "198.51.100.1"),
        (" 198.51.100.1:5060 ", "198.51.100.1:5060"),
        ("198.51.100.1,198.51.100.6", "198.51.100.1"),
        (" , 198.51.100.6,198.51.100.1", "198.51.100.6"),
    ],
)
def test_first_registrar(value, expected):
    assert first_registrar(value) == expected
