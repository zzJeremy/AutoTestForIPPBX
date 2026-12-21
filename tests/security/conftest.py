"""
N018 安全回归测试公共配置
"""

import sys
from pathlib import Path

import pytest

# 确保项目根目录在 PYTHONPATH 中
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))


def pytest_collection_modifyitems(config, items):
    """自动为 security 目录下所有测试添加 security 标记"""
    for item in items:
        if "security" in str(item.fspath):
            item.add_marker(pytest.mark.security)
