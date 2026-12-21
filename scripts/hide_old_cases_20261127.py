#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把今天之前的用例标记为「已废弃」从用例管理模块隐藏（不删除，保留历史引用）。

前置：data/backups/case-library-20261127/MANIFEST.md 的备份已完成。
默认 dry-run；--apply 才写库。可用 --restore 恢复（按备份 JSON 的 case_id 与 status 回滚）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from _scriptlib import load_env as _load_env  # noqa: E402
from _scriptlib import read_env_file  # noqa: E402

BACKUP = ROOT / "data/backups/case-library-20261127/test_cases_before.json"
NEW_PREFIX = "TC-PBX"  # 实际 ID 形如 TC-PBXMGT-001 / TC-PBXAUX-001（无第二个连字符）
ENV_FILE = Path("/etc/sysconfig/ippbx-test")


def load_env():
    _load_env(ENV_FILE)


async def main(action: str) -> int:
    load_env()
    import asyncpg

    env = read_env_file(ENV_FILE)
    url = env["IPPBX_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    try:
        if action == "restore":
            before = {r["case_id"]: r["status"] for r in json.loads(BACKUP.read_text(encoding="utf-8"))}
            rows = await conn.fetch("select id, case_id from test_cases")
            n = 0
            for r in rows:
                want = before.get(r["case_id"])
                if want:
                    await conn.execute(
                        "update test_cases set status=$1, updated_at=now() where id=$2", want, r["id"]
                    )
                    n += 1
            print(f"[RESTORE] 已按备份恢复 {n} 条用例状态（需重启 API 或新会话生效）")
            return 0

        old = await conn.fetch(
            "select id, case_id, status from test_cases where case_id not like $1 order by id",
            NEW_PREFIX + "%",
        )
        new = await conn.fetchval(
            "select count(*) from test_cases where case_id like $1", NEW_PREFIX + "%"
        )
        print(f"旧用例 {len(old)} 条待隐藏；新 PBX 用例 {new} 条保持已激活")
        if action != "apply":
            print("[DRY-RUN] 未写库；加 --apply 执行")
            return 0
        if not BACKUP.exists():
            print(f"[FAIL] 备份不存在：{BACKUP}，拒绝写库")
            return 1
        async with conn.transaction():
            await conn.execute(
                "update test_cases set status='DEPRECATED', updated_at=now() where case_id not like $1",
                NEW_PREFIX + "%",
            )
        remain = await conn.fetchval(
            "select count(*) from test_cases where status<>'DEPRECATED'"
        )
        print(f"[OK] 已隐藏 {len(old)} 条；当前可见（非废弃）用例 {remain} 条")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真实写库")
    ap.add_argument("--restore", action="store_true", help="按备份 JSON 恢复状态")
    args = ap.parse_args()
    action = "restore" if args.restore else ("apply" if args.apply else "dry-run")
    raise SystemExit(asyncio.run(main(action)))
