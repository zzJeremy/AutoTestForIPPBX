#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-01-A 24h soak 采样窗口封装（默认 dry-run，租约 fail-closed）。

默认 dry-run；实际执行需显式 `--execute`，且默认要求设备已有活跃预约
（`scripts/atip lease <device> acquire --restore-plan ...`）。采样/汇总/验收
逻辑复用 `scripts/r01_keepalive_check.py`，stdout 输出 JSON 摘要，JSONL 明细
写入 --output（默认 data/soak/，已被 .gitignore 排除）。

退出码：0 pass / 1 fail / 2 blocked（租约/环境） / 3 invalid-input。
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
for _path in (_ROOT, _HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import r01_keepalive_check as keepalive_check  # noqa: E402

SOAK_PARSER_DEFAULTS = {
    "default_mode": "soak",
    "default_duration": 86400.0,
    "default_interval": 300.0,
    "dry_run_default": True,
    "require_lease_default": True,
}


def build_parser():
    return keepalive_check.build_parser(**SOAK_PARSER_DEFAULTS)


def main(argv: list[str] | None = None) -> int:
    return keepalive_check.run_cli(argv, parser_defaults=SOAK_PARSER_DEFAULTS)


if __name__ == "__main__":
    raise SystemExit(main())
