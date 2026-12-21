"""
pytest 配置
"""

import sys
from pathlib import Path

# 确保项目根目录在 PYTHONPATH 中
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
