#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补全 cases.json 中被「用例判断门禁」判为不合格的用例判据字段。

只改 expected_result / verify_points，不动步骤、号码、状态等执行相关字段。
依据：docs/pbx《测试方案》§1.5（预期=测试过程中的「是」）+《验收准则》§3.4。
默认 dry-run；--apply 才写回（先备份 cases.json.bak.20261127，已被 .gitignore 排除）。
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "testcase_template/cases.json"
BACKUP = CASES.with_suffix(".json.bak.20261127")  # 匹配 .gitignore 的 *.bak.*

PATCH = {
    "TC-SUP-016": {
        "expected_result": "1. C呼叫A时按缺席服务配置处理（转语音/放提示）；2. A解除缺席服务后呼叫恢复正常振铃接听。",
        "verify_points": "1. SIP信令：缺席服务登记/撤销响应200 OK，呼叫按配置转语音或放提示；2. 话机状态：主叫听到提示音、被叫缺席状态生效；3. 撤销后主叫可正常振铃接听。",
    },
    "TC-VAS-002": {
        "expected_result": "1. B振铃期间A拨指定代接码+B号码成功代接；2. A-B建立通话，无越权代接。",
        "verify_points": "1. SIP信令：代接INVITE/REFER/Replaces成功，响应200 OK→ACK；2. 话机状态：B停止振铃、A-B通话建立；3. 群内外代接权限校验正确。",
    },
    "TC-VAS-003": {
        "expected_result": "1. 呼叫A的来电转至秘书B；2. B可接听并转回A；3. 主叫全程听到正确提示/回铃。",
        "verify_points": "1. SIP信令：来电转秘书流程200 OK且转接后A与B通话建立；2. 话机状态：B振铃可接听、秘书业务标志生效；3. 转回后通话状态一致。",
    },
    "TC-VAS-006": {
        "expected_result": "1. A-B通话中A发起转接至C成功；2. A退出后B-C建立通话；3. CDR记录转接前后两段通话。",
        "verify_points": "1. SIP信令：REFER/Replaces→200 OK→ACK流程完整；2. CDR：转接前A-B与转接后B-C两条话单，号码/时长正确；3. A退出后无残留媒体。",
    },
    "TC-VAS-010": {
        "expected_result": "1. 代接群内成员振铃时其他成员代接成功；2. 群外成员代接被拒绝；3. 代接后话机状态正常。",
        "verify_points": "1. SIP信令：群内代接成功、群外代接返回403/486；2. 话机状态：振铃停止、代接方通话建立；3. 代接群配置生效且无越权。",
    },
    "TC-VAS-012": {
        "expected_result": "1. 启用假期模式后呼叫总机播放假期提示或转值班；2. 关闭后恢复正常工作时间流程。",
        "verify_points": "1. SIP信令：假期提示放音/转值班流程200 OK且媒体建立；2. 话机状态：主叫听到假期提示；3. 假期配置保存/应用后生效。",
    },
    "TC-SUP-112": {
        "expected_result": "A通话中（已被C接通）到达前转定时器时不再触发前转，原通话保持不中断。",
        "verify_points": "1. SIP信令：通话态无二次INVITE/302前转，原通话保持；2. CDR：仅A-C一段通话记录，无前转话单。",
    },
    "TC-SUP-124": {
        "expected_result": "撤销#56#后立即来电，A正常振铃并可接听，前转未生效。",
        "verify_points": "1. SIP信令：来电INVITE→180→200→ACK，无302/前转；2. CDR：无前转话单、A正常接听；3. 撤销标志生效。",
    },
    "TC-SUP-151": {
        "expected_result": "A通话中到闹钟设定时间不触发闹钟，不中断当前通话，通话结束后不补触发。",
        "verify_points": "1. SIP信令：通话期间无闹钟INVITE/提示；2. 话机状态：A保持通话、无闹钟振铃；3. 通话结束后无补触发。",
    },
    "TC-SUP-163": {
        "expected_result": "撤销#50#后立即来电，A正常振铃并可接听，缺席服务未生效。",
        "verify_points": "1. SIP信令：来电INVITE→180→200→ACK，无缺席转语音；2. 话机状态：A振铃接听正常；3. 撤销标志生效。",
    },
    "TC-SUP-192": {
        "expected_result": "撤销禁止呼出服务后立即呼出，呼叫正常建立，呼出权限恢复。",
        "verify_points": "1. SIP信令：呼出INVITE→180→200→ACK成功，无403/禁呼响应；2. CDR：正常通话话单生成；3. 撤销生效标志生效。",
    },
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写回（默认只报告）")
    args = ap.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))
    found = {c["case_id"]: c for c in cases}
    missing = [cid for cid in PATCH if cid not in found]
    if missing:
        print(f"[FAIL] 用例不存在：{missing}")
        return 1
    if not args.apply:
        print(f"[DRY-RUN] 待补全 {len(PATCH)} 条用例的 expected_result/verify_points；加 --apply 写回")
        for cid, patch in PATCH.items():
            print(f"  {cid}: exp={patch['expected_result'][:36]}… | vp={patch['verify_points'][:36]}…")
        return 0

    if not BACKUP.exists():
        shutil.copy2(CASES, BACKUP)
    for cid, patch in PATCH.items():
        found[cid].update(patch)
    import sys

    sys.path.insert(0, str(ROOT))
    from app.services import testcase_io

    errors = testcase_io.validate_cases(cases)
    if errors:
        print(f"[FAIL] 校验 {len(errors)} 处错误，未写回：{errors[:5]}")
        return 1
    CASES.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 已补全 {len(PATCH)} 条，校验 0 错误；备份 {BACKUP.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
