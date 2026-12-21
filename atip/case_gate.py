"""用例判断门禁（case judgment gate）—— `atip gate case`。

判据来源（docs/pbx 资料）：
  - 《PBX 测试方案 V1.5》§1.5 测试说明：预期结果应是测试过程中的「是」的内容，
    需要观察/记录的在测试记录中记录结果；
  - 《产品技术规范及验收准则 V1.0》§3.4 / §4.3.5：可量化合格判据；
  - 用例模板 app/services/testcase_io.py（34 字段，verify_method 允许值）。

边界：只查**判断面完整性**（预期/验证点/验证方式/结构/代称/判据是否存在），
不查判定是否正确、不替代真机执行；方向正确性仍归人工裁决（workbench §4.7）。

退出语义：fail finding → verdict fail（退出 1）；warn 只报告不阻断。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# 与 testcase_io.VERIFY_METHODS 保持一致；tests/test_atip_case_gate.py 有 parity 断言
VERIFY_METHODS = {
    "SIP信令", "CDR话单", "SSH命令", "Web网管", "RTP媒体", "话机状态",
    "告警日志", "设备配置", "PBX日志", "模拟线路",
}

PLACEHOLDER_EXPECTED = {
    "", "无", "正常", "通过", "见测试过程记录", "符合", "符合设计要求",
    "N/A", "TBD", "待定", "是", "符合设计",
}
ALIAS_RE = re.compile(
    r"^(P[1-6](['’]\d?)?|I[12]|S[12]|F[13]|WINSIP|SIPP|GLMAP|AG/IAD|(用户|中继)呼叫器)$",
    re.I,
)
PBX_ID_RE = re.compile(r"^PBX-\d+(\.\d+)*-\d+$")
CONNECT_RE = re.compile(r"接续场景|P1|P2|P3|P4|P5|P6|I1|I2|S1|S2|F1|F3")
ANCHOR_RE = re.compile(
    r"INVITE|200OK|200 OK|ACK|BYE|CDR|RTP|EndReason|num_business|告警|日志|网管|"
    r"状态|响应|MOS|时延|路|次|%|ms|秒|\bh\b|小时|配置生效|寄存器|编码|登记",
    re.I,
)
THRESHOLD_RE = re.compile(r"\d+\s*(ms|s\b|h\b|小时|%|路|次|万|方|个|条|小时|倍)")
SIP_HINT_RE = re.compile(r"SIP|INVITE|200|ACK|BYE|响应|振铃|注册")
CDR_HINT_RE = re.compile(r"CDR|话单|EndReason|通话时长")
DEV_HINT_RE = re.compile(r"num_business|号码生效|配置生效|数据库|DB|网管|配置")
PBX_LOG_HINT_RE = re.compile(r"PBX日志|设备日志|单板|SIP|PRI|SS7|ISUP|TUP|UUID|CIC|cause|call_free")


def load_cases(path: Path) -> list[dict]:
    """支持 JSON 用例库与标准 Excel（testcase_io.import_excel）。"""
    if not path.exists():
        raise ValueError(f"用例文件不存在：{path}")
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from app.services import testcase_io

        cases = testcase_io.import_excel(str(path))
    else:
        cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases or not all(isinstance(c, dict) for c in cases):
        raise ValueError("用例文件须为非空 dict 列表（JSON）或标准 Excel 用例表")
    return cases


def _finding(rule: str, case_id: str, message: str, severity: str = "fail") -> dict:
    return {"rule": rule, "case_id": case_id, "message": message, "severity": severity}


def _is_pbx(case: dict) -> bool:
    return str(case.get("case_id", "")).startswith("TC-PBX") or str(case.get("req_test_id", "")).startswith("PBX-")


def check_case(case: dict) -> list[dict]:
    """返回该用例的判断面问题列表（fail/warn）。"""
    out: list[dict] = []
    cid = str(case.get("case_id") or "?")
    expected = str(case.get("expected_result") or "").strip()
    points = str(case.get("verify_points") or "").strip()
    method = str(case.get("verify_method") or "").strip()

    # F01 预期结果：非空、非占位、至少两个可判定项（8 字以上）
    if expected in PLACEHOLDER_EXPECTED or len(expected) < 8:
        out.append(_finding("F01", cid, f"预期结果缺失/占位/过短：{expected[:40]!r}（《测试方案》§1.5 要求『是』的内容）"))

    # F02 验证点：非空且不是纯占位
    if len(points) < 8 or points in PLACEHOLDER_EXPECTED:
        out.append(_finding("F02", cid, "验证点缺失/过短：无法作为自动化判定依据"))

    # F03 验证方式：非空且取值合法
    methods = [m.strip() for m in re.split(r"[,;、/，；]", method) if m.strip()]
    if not methods:
        out.append(_finding("F03", cid, "验证方式缺失"))
    else:
        bad = [m for m in methods if m not in VERIFY_METHODS]
        if bad:
            out.append(_finding("F03", cid, f"验证方式取值非法：{bad}（允许 {sorted(VERIFY_METHODS)}）"))

    pbx = _is_pbx(case)
    if pbx:
        rid = str(case.get("req_test_id") or "")
        # F04 测试结构 ID（Word 标题层级 → PBX-x.y.z-nn）
        if not PBX_ID_RE.match(rid):
            out.append(_finding("F04", cid, f"req_test_id 不符合测试结构编号 PBX-<章节>-<序号>：{rid!r}"))

        caller = str(case.get("caller_number") or "").strip()
        callee = str(case.get("callee_number") or "").strip()
        if caller:
            # F05 终端代称（§1.4.2）：PBX 用例不得直接用裸号码
            bad_terms = [t for t in (caller, callee) if t and not ALIAS_RE.match(t)]
            if bad_terms:
                out.append(_finding("F05", cid, f"主/被叫未使用方案终端代称：{bad_terms}（应如 P1/P2/I1/S1/P5）"))
            # F06 接续场景（§1.4.3）
            if "测试终端代称" not in str(case.get("precondition") or ""):
                out.append(_finding("F06", cid, "前置条件缺终端代称定义（§1.4.2）"))
            if "接续场景" not in str(case.get("test_steps") or ""):
                out.append(_finding("F06", cid, "测试步骤缺接续场景（§1.4.3）"))

        # F07 系统指标用例必须带验收判据（《验收准则》§3.4 / 方案中的时长档位）
        if re.match(r"^PBX-2\.3\.3", rid):
            judgment = expected + points
            if "验收准则" not in judgment and not THRESHOLD_RE.search(judgment):
                out.append(_finding("F07", cid, f"系统指标用例无可量化判据（验收准则/阈值）：{rid}"))

    # W01 验证点应至少含一个机器锚点
    if points and not ANCHOR_RE.search(points):
        out.append(_finding("W01", cid, "验证点无机器可判锚点（信令/CDR/RTP/DB/网管/阈值等），只报不阻断", "warn"))

    # W02 验证方式与验证点语义一致性（假通过风险）
    for hint_rule, token, hint in (
        ("W02", "SIP信令", SIP_HINT_RE),
        ("W02", "CDR话单", CDR_HINT_RE),
        ("W02", "设备配置", DEV_HINT_RE),
        ("W02", "PBX日志", PBX_LOG_HINT_RE),
    ):
        if token in methods and not hint.search(points + expected):
            out.append(_finding(hint_rule, cid, f"验证方式含「{token}」但验证点/预期无对应证据描述", "warn"))

    return out


def check_cases(cases: list[dict]) -> list[dict]:
    """全库检查（含 case_id 重复 F08）。"""
    out: list[dict] = []
    seen: dict[str, int] = {}
    for case in cases:
        cid = str(case.get("case_id") or "")
        if cid:
            if cid in seen:
                out.append(_finding("F08", cid, f"case_id 重复（首次出现在第 {seen[cid]} 条）"))
            else:
                seen[cid] = len(seen) + 1
        out.extend(check_case(case))
    return out


def summarize(cases: list[dict], findings: list[dict]) -> dict:
    fails = [f for f in findings if f["severity"] == "fail"]
    warns = [f for f in findings if f["severity"] == "warn"]
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f["rule"]] = by_rule.get(f["rule"], 0) + 1
    return {
        "total_cases": len(cases),
        "fail": len(fails),
        "warn": len(warns),
        "fail_cases": len({f["case_id"] for f in fails}),
        "by_rule": by_rule,
    }
