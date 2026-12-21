#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""剔除平台无测试能力的 PBX 用例（物理硬件/仪器/人工主观/静态文档/未实现）。

排除清单来自 testcase_template/build_pbx_cases.py 的 CAPABILITY_EXCLUDED（单一真相源）。
FXS / 数字中继相关用例保留。删除前：导出被删用例 JSON 备份 + 检查 test_results / test_plan_cases 引用。
默认 dry-run；--apply 才从运行库删除。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from _scriptlib import read_env_file  # noqa: E402

GEN = ROOT / "testcase_template/build_pbx_cases.py"
BACKUP = ROOT / "data/backups/case-library-20261127/removed_cases_20261127.json"
ENV_FILE = Path("/etc/sysconfig/ippbx-test")


def excluded_ids() -> set[str]:
    txt = GEN.read_text(encoding="utf-8")
    block = re.search(r"CAPABILITY_EXCLUDED = \{(.*?)\n\}", txt, re.S)
    if not block:
        raise RuntimeError("未找到 CAPABILITY_EXCLUDED")
    return set(re.findall(r'"(TC-PBX[A-Z]+-\d{3})"', block.group(1)))


def env():
    return read_env_file(ENV_FILE)


async def main(apply: bool) -> int:
    import asyncpg

    ids = excluded_ids()
    cfg = env()
    url = cfg["IPPBX_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    try:
        rows = await conn.fetch(
            "select id, case_id, case_name, status from test_cases where case_id = any($1::text[]) order by case_id",
            list(ids),
        )
        db_ids = [r["id"] for r in rows]
        refs_r = await conn.fetchval(
            "select count(*) from test_results where test_case_id = any($1::int[])", db_ids
        ) if db_ids else 0
        refs_p = await conn.fetchval(
            "select count(*) from test_plan_cases where test_case_id = any($1::int[])", db_ids
        ) if db_ids else 0
        print(f"待剔除 {len(rows)} 条（清单 {len(ids)}）；test_results 引用 {refs_r}；test_plan_cases 引用 {refs_p}")
        if not apply:
            print("[DRY-RUN] 未写库；加 --apply 执行")
            return 0
        if refs_r or refs_p:
            print("[FAIL] 存在历史引用，拒绝删除（先清理引用）")
            return 1
        BACKUP.parent.mkdir(parents=True, exist_ok=True)
        BACKUP.write_text(
            json.dumps([{k: str(v) for k, v in dict(r).items()} for r in rows], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        async with conn.transaction():
            await conn.execute("delete from test_cases where id = any($1::int[])", db_ids)
        left = await conn.fetchval("select count(*) from test_cases where status<>'DEPRECATED'")
        print(f"[OK] 已剔除 {len(rows)} 条；备份 {BACKUP.name}；当前可见用例 {left} 条")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    raise SystemExit(asyncio.run(main(ap.parse_args().apply)))
