#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 testcase_template/cases_PBX.json（已激活）导入运行库。

走应用 Repository（与 API 导入同一 prepare_case_data 映射），不需要 HTTP 鉴权。
凭据从 /etc/sysconfig/ippbx-test 读取，不回显。默认 dry-run；--apply 才写库。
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

CASE_FILE = ROOT / "testcase_template/cases_PBX.json"
ENV_FILE = Path("/etc/sysconfig/ippbx-test")


def load_env():
    """只载入进程环境，不打印任何值。"""
    _load_env(ENV_FILE)


async def main(apply: bool) -> int:
    import sys

    sys.path.insert(0, str(ROOT))
    load_env()
    from app.db.session import close_database, get_async_session_factory, init_database
    from app.repositories import Repositories
    from app.services.case_service import prepare_case_data
    from app.services.testcase_io import validate_cases

    cases = json.loads(CASE_FILE.read_text(encoding="utf-8"))
    errors = validate_cases(cases)
    if errors:
        print(f"[FAIL] 库文件校验 {len(errors)} 处错误：{errors[:5]}")
        return 1
    print(f"待导入 {len(cases)} 条 | status={set(c['status'] for c in cases)} | 校验 0 错误")

    await init_database()
    factory = get_async_session_factory()
    created = updated = 0
    try:
        async with factory() as session:
            repos = Repositories(session)
            for item in cases:
                data = prepare_case_data(item)
                existing = await repos.test_case.get_by_case_id_str(data.get("case_id", ""))
                if existing:
                    await repos.test_case.update(existing.id, **data)
                    updated += 1
                elif apply:
                    await repos.test_case.create(**data)
                    created += 1
            if apply:
                await session.commit()
            else:
                await session.rollback()
    finally:
        await close_database()
    if apply:
        print(f"[OK] 入库完成：新建 {created}，更新 {updated}")
    else:
        print(f"[DRY-RUN] 未写库：将新建 {len(cases)} 条（已存在则更新）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真实写库（默认 dry-run）")
    raise SystemExit(asyncio.run(main(ap.parse_args().apply)))
