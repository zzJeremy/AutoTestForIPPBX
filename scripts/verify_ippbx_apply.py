#!/usr/bin/env python3
"""对真机 Web 网管「应用 / 一键应用」做三层自动校验。

三层判据（`app/web/apply_verifier.ConfigApplier`）：
  1. 操作日志 log_operation_YYYYMMDD 中「<动作> 成功」且落在时间窗内；
  2. 业务表按真实主键回读（expect_record 字段逐项比对）；
  3. fs_cli 状态（一键应用额外检查 5 个 Sofia profile 全 RUNNING）。

用法（凭据默认取 app.config，可被 IPPBX_DEVICE_SSH_* / IPPBX_DEVICE_DB_* 环境变量覆盖）：
  python scripts/verify_ippbx_apply.py --notify notifyUpdateTimer \
      --expect '{"id":1,"type":1,"value":10}' --when 08:28:12
  python scripts/verify_ippbx_apply.py --onekey --when 08:28:27

退出码：0=verified，1=未通过，2=参数/输入错误。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.capabilities.ssh_plugin import SshPlugin  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.web.apply_verifier import DEVICE_TZ, ConfigApplier  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=None, help="设备 IP（默认 settings.ippbx_mysql_host）")
    parser.add_argument("--ssh-user", default=None, help="设备 SSH 账号（默认 settings.device_ssh_user）")
    parser.add_argument("--ssh-password", default=None, help="设备 SSH 口令（默认 settings.device_ssh_password）")
    parser.add_argument("--db-user", default=None, help="MySQL 账号（默认 settings.device_db_user）")
    parser.add_argument("--db-password", default=None, help="MySQL 口令（默认 settings.device_db_password）")
    parser.add_argument("--notify", default=None, help="notify_* API 名，如 notifyUpdateTimer")
    parser.add_argument("--expect", default=None, help="期望业务记录 JSON，如 '{\"id\":1,\"type\":1,\"value\":10}'")
    parser.add_argument("--onekey", action="store_true", help="校验一键应用（notifyAll）")
    parser.add_argument("--when", default=None, help="设备时间 HH:MM:SS（默认当前设备时区时间）")
    parser.add_argument("--timeout", type=int, default=30, help="轮询等待秒数")
    args = parser.parse_args(argv)
    if not args.onekey and not args.notify:
        parser.error("--notify 或 --onekey 必须指定一个")
    if args.expect:
        try:
            json.loads(args.expect)
        except json.JSONDecodeError as exc:
            parser.error(f"--expect 不是合法 JSON: {exc}")
    if args.when:
        try:
            datetime.strptime(args.when, "%H:%M:%S")
        except ValueError:
            parser.error("--when 格式应为 HH:MM:SS")
    return args


def _occurred_at(when: str | None) -> datetime:
    if not when:
        return datetime.now(DEVICE_TZ)
    return datetime.strptime(when, "%H:%M:%S").replace(
        year=datetime.now(DEVICE_TZ).year,
        month=datetime.now(DEVICE_TZ).month,
        day=datetime.now(DEVICE_TZ).day,
        tzinfo=DEVICE_TZ,
    )


async def run(args: argparse.Namespace) -> dict:
    settings = get_settings()
    ssh = SshPlugin()
    await ssh.setup()
    applier = ConfigApplier(
        ssh_host=args.host or settings.ippbx_mysql_host,
        ssh_user=args.ssh_user or settings.device_ssh_user,
        ssh_password=args.ssh_password or settings.device_ssh_password,
        db_user=args.db_user or settings.device_db_user,
        db_password=args.db_password or settings.device_db_password,
        ssh_plugin=ssh,
    )
    try:
        occurred = _occurred_at(args.when)
        if args.onekey:
            return await applier.verify_one_key_apply(
                occurred_at=occurred, timeout=args.timeout
            )
        return await applier.verify_apply(
            args.notify,
            expect_record=json.loads(args.expect) if args.expect else None,
            occurred_at=occurred,
            timeout=args.timeout,
        )
    finally:
        await ssh.teardown()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = asyncio.run(run(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
