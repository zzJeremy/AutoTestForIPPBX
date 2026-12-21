#!/usr/bin/env python3
"""生成 IPPBX 测试场景矩阵文档与详细拆分 Excel。

数据源（均为仓库内权威文件）：
- app/scenario_matrix/matrix.yaml                 固定场景坐标（路径×流程×观察点+信令+路由）
- testcase_template/cases_PBX.json                  PBX 用例库（官方覆盖口径）
- testcase_template/cases_scenario_matrix_atomic.json 原子补缺用例
- testcase_template/cases_sip_protocol_interop.json   SIP 协议/网间互通用例
- testcase_template/cases_WEB.json                 Web 网管用例
- testcase_template/cases_GROUP_*.json             分组用例
- app/scenario_templates/*.yaml                    场景模板
- docs/testing/sessions/*.md                       真机执行证据（人工登记在本脚本 LIVE_* 表）

用法：
    ./venv/bin/python scripts/generate_scenario_matrix_report.py
    ./venv/bin/python scripts/generate_scenario_matrix_report.py \
        --markdown docs/design/test-scenario-matrix-20261130.md \
        --excel testcase_template/test_scenario_matrix_20261130.xlsx
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

sys.path.insert(0, str(ROOT))
from app.scenario_matrix import MATRIX, map_case  # noqa: E402

MATRIX_YAML = ROOT / "app" / "scenario_matrix" / "matrix.yaml"
TEMPLATE_DIR = ROOT / "app" / "scenario_templates"
DEFAULT_MARKDOWN = ROOT / "docs" / "design" / "test-scenario-matrix-20261130.md"
DEFAULT_EXCEL = ROOT / "testcase_template" / "test_scenario_matrix_20261130.xlsx"

CASE_LIBRARIES = [
    ("PBX", "testcase_template/cases_PBX.json"),
    ("原子补缺", "testcase_template/cases_scenario_matrix_atomic.json"),
    ("SIP协议互通", "testcase_template/cases_sip_protocol_interop.json"),
    ("场景试点", "testcase_template/cases_scenario_pilot.json"),
    ("GROUP_A", "testcase_template/cases_GROUP_A.json"),
    ("GROUP_B", "testcase_template/cases_GROUP_B.json"),
    ("GROUP_C", "testcase_template/cases_GROUP_C.json"),
    ("GROUP_D", "testcase_template/cases_GROUP_D.json"),
    ("GROUP_E", "testcase_template/cases_GROUP_E.json"),
    ("WEB", "testcase_template/cases_WEB.json"),
]

OFFICIAL_LIBRARIES = ["PBX", "原子补缺"]

FLOW_NAMES = {
    "normal.caller_hangup": "正常-主叫挂机",
    "normal.callee_hangup": "正常-被叫挂机",
    "abnormal.caller_cancel_ringing": "异常-振铃中主叫取消",
    "abnormal.caller_abort_dialing": "异常-拨号中主叫中止",
    "abnormal.callee_unallocated": "异常-被叫空号",
    "abnormal.callee_busy": "异常-被叫忙",
    "abnormal.callee_no_answer": "异常-被叫无应答",
    "abnormal.callee_reject": "异常-被叫拒接",
    "abnormal.callee_dnd": "异常-被叫免打扰",
    "abnormal.callee_unregistered": "异常-被叫未注册",
    "abnormal.callee_absent": "异常-被叫缺席",
    "abnormal.callee_blocked": "异常-被叫封锁",
    "abnormal.call_restricted": "异常-呼叫受限",
}

FLOW_STEPS = {
    "normal.caller_hangup": (
        "1. 按路径完成主叫/被叫接入与注册；\n"
        "2. 主叫摘机（或 SIPp 发起 INVITE）并拨被叫号码；\n"
        "3. 被叫振铃，主叫听回铃音；\n"
        "4. 被叫应答，建立双向媒体；\n"
        "5. 保持通话 N 秒；\n"
        "6. 主叫挂机；\n"
        "7. 核对双方释放、资源回收与 CDR。"
    ),
    "normal.callee_hangup": (
        "1. 按路径完成主叫/被叫接入与注册；\n"
        "2. 主叫拨号，被叫振铃并应答；\n"
        "3. 建立双向媒体并保持 N 秒；\n"
        "4. 被叫挂机；\n"
        "5. 核对主叫听忙音/释放、资源回收与 CDR。"
    ),
    "abnormal.caller_cancel_ringing": (
        "1. 主叫拨号，被叫进入振铃；\n"
        "2. 振铃阶段主叫挂机（SIP 为 CANCEL）；\n"
        "3. 核对被叫停止振铃、CANCEL/487 或 PSTN 释放流程；\n"
        "4. 核对无残留会话/电路、用户状态恢复。"
    ),
    "abnormal.caller_abort_dialing": (
        "1. 主叫摘机后只拨部分号码或久不拨号；\n"
        "2. 等待位间超时或主叫挂机；\n"
        "3. 核对停止接续、信号音/提示音；\n"
        "4. 核对用户状态与资源恢复。"
    ),
    "abnormal.callee_unallocated": (
        "1. 主叫拨未分配/空号；\n"
        "2. 核对失败原因值/提示音；\n"
        "3. 核对主叫释放、无占用中继或时隙；\n"
        "4. 核对 CDR 失败原因与条数。"
    ),
    "abnormal.callee_busy": (
        "1. 先构造被叫忙（保持一路通话或占用端口）；\n"
        "2. 主叫拨被叫号码；\n"
        "3. 核对 486/忙原因、主叫听忙音；\n"
        "4. 核对电路/会话释放与 CDR。"
    ),
    "abnormal.callee_no_answer": (
        "1. 主叫拨号，被叫振铃但不应答；\n"
        "2. 等待无应答定时器（默认约 60s）超时；\n"
        "3. 核对呼叫释放、主叫提示音；\n"
        "4. 核对 CDR 标记未接听/超时。"
    ),
    "abnormal.callee_reject": (
        "1. 主叫拨号，被叫振铃；\n"
        "2. 被叫主动拒接（480/603 或对应 PSTN 原因）；\n"
        "3. 核对失败原因值与主叫提示音；\n"
        "4. 核对双方状态与资源恢复。"
    ),
    "abnormal.callee_dnd": (
        "1. 被叫登记免打扰；\n"
        "2. 主叫拨被叫号码；\n"
        "3. 核对 DND 拒绝/前转策略与原因值；\n"
        "4. 核对提示音、释放与 CDR。"
    ),
    "abnormal.callee_unregistered": (
        "1. 被叫终端注销/注册失效；\n"
        "2. 主叫拨被叫号码；\n"
        "3. 核对不可达原因、无假接通；\n"
        "4. 核对释放与 CDR。"
    ),
    "abnormal.callee_absent": (
        "1. 被叫登记缺席服务；\n"
        "2. 主叫拨被叫号码；\n"
        "3. 核对缺席业务策略、提示音/原因值；\n"
        "4. 核对释放与 CDR。"
    ),
    "abnormal.callee_blocked": (
        "1. 封锁被叫用户/端口；\n"
        "2. 主叫拨被叫号码；\n"
        "3. 核对不可达原因、告警；\n"
        "4. 开放被叫后再次呼叫，核对成功接续。"
    ),
    "abnormal.call_restricted": (
        "1. 配置主叫呼出权限/路由权限不足；\n"
        "2. 主叫拨受限号码；\n"
        "3. 核对权限拒绝原因与提示音；\n"
        "4. 核对不占用中继/时隙，CDR 记录失败原因。"
    ),
}

SIGNALING_NAMES = {
    "sig.digital.outbound": "数字信令出局",
    "sig.digital.inbound": "数字信令入局",
    "sig.transit.sip_to_digital": "SIP 入局→数字出局（汇接）",
    "sig.transit.digital_to_sip": "数字入局→SIP 出局（汇接）",
    "sig.double_grab.bidirectional": "双向电路同抢",
    "sig.release.caller_control": "主叫控制释放",
    "sig.release.callee_control": "被叫控制释放",
    "sig.release.mutual": "互不控制释放",
    "sig.link.changeover": "链路倒换（COO/COA）",
}

ROUTING_NAMES = {
    "route.prefix.select": "字冠选路/局向",
    "route.number.delete_prefix": "删除前缀",
    "route.number.delete_suffix": "删除后缀",
    "route.number.add_prefix": "添加前缀",
    "route.number.add_suffix": "添加后缀",
    "route.number.match_priority": "规则优先级/最长匹配",
    "route.overflow": "溢出/迂回路由",
    "route.load_share": "负荷分担/轮选",
    "route.permission": "呼叫权限",
}

# 真机执行状态：只登记有明确会话证据的单元格，其余一律按“未执行”处理。
LIVE_CELLS: dict[tuple[str, str], tuple[str, str]] = {
    ("local.ip_ip", "normal.caller_hangup"): (
        "已真机通过",
        "TC-CALL-001/005/007/008/011 10/10（2026-11-27，连续 3 轮）；TC-SCN-001/002/003 4/4（2026-11-30）",
    ),
    ("local.ip_ip", "normal.callee_hangup"): (
        "已真机通过",
        "TC-CALL-006 被叫先挂机 10/10（2026-11-27）",
    ),
    ("local.ip_ip", "abnormal.callee_unallocated"): (
        "已真机通过",
        "TC-CALL-003 空号，CDR NOT_FOUND（2026-11-27）",
    ),
    ("local.ip_ip", "abnormal.caller_cancel_ringing"): (
        "部分通过",
        "TC-SIP-009 SIP CANCEL 真机通过（2026-11-30）；TC-CALL-015 实际为主叫 CANCEL 487，非被叫拒接",
    ),
    ("local.ip_ip", "abnormal.callee_no_answer"): (
        "未执行",
        "TC-CALL-002 用例名/步骤语义漂移，未纳入 10 例基线",
    ),
    ("local.ip_ip", "abnormal.callee_busy"): (
        "未执行",
        "TC-CALL-004 语义漂移；TC-SIP-010 486 未真机执行",
    ),
    ("local.ip_ip", "abnormal.callee_reject"): (
        "能力缺口",
        "平台无被叫主动拒接动作，TC-CALL-015 实测为主叫 CANCEL(487)",
    ),
    ("local.fxs_ip", "normal.caller_hangup"): (
        "已真机通过",
        "TC-CALL-013 FXS 主叫 IP 用户 10/10（2026-11-27）",
    ),
    ("local.ip_fxs", "normal.caller_hangup"): (
        "已真机通过",
        "TC-CALL-014 IP 主叫 FXS 用户 10/10（2026-11-27）",
    ),
    ("local.fxs_fxs.same_board", "normal.caller_hangup"): (
        "部分通过",
        "TC-CALL-012 FXS 互拨 10/10；用例未区分板内/板间",
    ),
    ("local.fxs_fxs.cross_board", "normal.caller_hangup"): (
        "部分通过",
        "TC-CALL-012 FXS 互拨 10/10；用例未区分板内/板间",
    ),
    ("trunk.digital_ip.inbound", "normal.caller_hangup"): (
        "部分通过",
        "TC-PBXTRK-101 数字入局，PEERGW 6801200→ISUP 32+489999，主叫挂机；被叫挂机/保持未验",
    ),
}

LIVE_SIGNALING: dict[str, tuple[str, str]] = {
    "sig.digital.inbound": (
        "部分通过",
        "TC-PBXTRK-101 数字入局（2026-11-29，tag=digital_inbound_20261129_135555）；被叫挂机/保持未验",
    ),
    "sig.double_grab.bidirectional": (
        "已真机通过",
        "TC-PBXTRK-102（2026-11-30，tag=double_grab_occupied252_ring_20261130_010043）：117/120 占用，7 次真实同抢均重选成功，无双重占用",
    ),
    "sig.release.caller_control": (
        "未执行",
        "中国一号信令释放方式用例已设计（TC-PBXTRK-015），未真机执行",
    ),
    "sig.release.callee_control": (
        "未执行",
        "TC-PBXTRK-016 已设计，未真机执行",
    ),
    "sig.release.mutual": (
        "未执行",
        "TC-PBXTRK-017 已设计，未真机执行",
    ),
    "sig.link.changeover": (
        "未执行",
        "TC-PBXTRK-007/008 已设计，未真机执行",
    ),
}

LIVE_SIP = {
    "TC-SIP-001": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-002": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-003": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-004": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-005": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-006": ("已真机通过", "模板修正为 INVITE/200/ACK/BYE 后 4/4（execution 292）"),
    "TC-SIP-007": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-008": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-009": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-010": ("未执行", "486 忙未纳入本轮 12 条"),
    "TC-SIP-011": ("未执行", "404 未纳入本轮 12 条"),
    "TC-SIP-012": ("未执行", "480/408 未纳入本轮 12 条"),
    "TC-SIP-013": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-014": ("未执行", "PAI/Privacy 未纳入本轮 12 条"),
    "TC-SIP-015": ("未执行", "Route/rport 未纳入本轮 12 条"),
    "TC-SIP-016": ("已真机通过", "SDP/PCMA 1/1（execution 293）"),
    "TC-SIP-017": ("已真机通过", "2026-11-30 execution 291/292"),
    "TC-SIP-018": ("未执行", "异常响应抽样未纳入本轮 12 条"),
}

LIVE_SESSIONS = [
    {
        "date": "2026-11-27",
        "scope": "单设备基本呼叫 10 例",
        "cases": "TC-CALL-001/003/005/006/007/008/011/012/013/014",
        "result": "连续 3 轮 10/10（EXEC-219/220/221）",
        "evidence": "docs/testing/sessions/2026-11-27-0045-opencode-single-device-basic-call-10.md",
        "not_verified": "TC-CALL-002/004 数据漂移；TC-CALL-015 被叫拒接能力缺失",
    },
    {
        "date": "2026-11-29",
        "scope": "数字信令入局（ISUP）",
        "cases": "TC-PBXTRK-101",
        "result": "PASS（partial_live_pass）",
        "evidence": "tag=digital_inbound_20261129_135555；docs/testing/sessions/2026-11-29-opencode-scenario-matrix-live.md",
        "not_verified": "被叫挂机单独流程、通话保持",
    },
    {
        "date": "2026-11-30",
        "scope": "SS7 双向电路同抢",
        "cases": "TC-PBXTRK-102",
        "result": "PASS_7_COLLISIONS_HANDLED",
        "evidence": "tag=double_grab_occupied252_ring_20261130_010043；同会话文档",
        "not_verified": "无（当前配置方向隔离 + 7 次同抢处理均验证）",
    },
    {
        "date": "2026-11-30",
        "scope": "AssertionEngine 12 条 SIP/case-spec 回归",
        "cases": "TC-SIP-001~009/013/016/017 及 TC-SCN-001~003",
        "result": "首跑 11/12（TC-SIP-006 180 误判）；修正后 4/4",
        "evidence": "docs/testing/sessions/2026-11-30-assertion-engine-live.md",
        "not_verified": "TC-SIP-010/011/012/014/015/018；TC-SCN-001 optional CDR 缺失",
    },
    {
        "date": "2026-11-30",
        "scope": "SDP/PCMA 事务级断言",
        "cases": "TC-SIP-016",
        "result": "1/1 PASSED（execution 293）",
        "evidence": "同上",
        "not_verified": "无",
    },
    {
        "date": "2026-11-30",
        "scope": "CDR 话单断言",
        "cases": "TC-SCN-001/002",
        "result": "2/2 PASSED，各匹配 1 条独立话单",
        "evidence": "docs/testing/sessions/2026-11-30-tc-scn-001-cdr-triage.md",
        "not_verified": "无",
    },
    {
        "date": "2026-11-30",
        "scope": "RTP 双向/丢包断言",
        "cases": "临时用例 TC-RTP-953607877206",
        "result": "PASSED（33 发/23 收，丢包 0）",
        "evidence": "docs/testing/sessions/2026-11-30-rtp-assertion-live.md",
        "not_verified": "jitter、SSRC、逐 UA 明细、pcap 交叉验证",
    },
    {
        "date": "2026-11-29",
        "scope": "60 路双向 CIC 并发隔离",
        "cases": "TC-PBXTRK-102 探针",
        "result": "60/60 占用，出局全偶、入局全奇，同 CIC=0",
        "evidence": "docs/testing/sessions/2026-11-29-opencode-scenario-matrix-live.md",
        "not_verified": "分配方式 0/1/2 均保持方向隔离；PEERGW SSH/DB 不可达",
    },
]

KNOWN_ISSUES = [
    ("用例数据", "TC-CALL-002/004", "用例名与 test_steps 语义错位（久叫无应答/遇忙实际为普通互拨）", "未纳入基本呼叫基线，待修数据"),
    ("能力缺口", "TC-CALL-015", "平台无“被叫主动拒接”动作，实测为主叫 CANCEL(487)", "需产品/插件补 reject 能力"),
    ("用例数据", "TC-PBXMGT-009/010/012/014/022/023/025/027", "CSU/TEU 单板用例需要物理端口/话机/示波器，structured steps 为空且标记 BLOCKED", "保持 blocked，不导入执行"),
    ("环境", "TC-INT-012", "TGW 198.51.100.41 call_gateway 133 used=0 且缺路由/认证", "需先在 TGW 侧补配置再执行"),
    ("执行覆盖", "TC-SIP-010/011/012/014/015/018", "未纳入 2026-11-30 12 条真机回归", "建议下一轮补齐 6 条异常/头域用例"),
    ("执行覆盖", "TC-PBXTRK-101", "被叫挂机、通话保持未验证", "补一条被叫挂机原子流程"),
    ("执行覆盖", "FXS 板内/板间", "TC-CALL-012 未区分板内/板间", "需按物理板位拆分两条"),
    ("覆盖口径", "92/211 名义覆盖", "关键词命中即计数，90 个单元格只能靠需拆分的大用例命中；官方 169 条中单坐标用例仅 2 条，且 TC-PBXCALL-001 是注册容量用例、TC-PBXAUX-042 是媒体并发用例被“封锁”关键词误命中，均非严格呼叫流程用例", "先拆分 TC-PBXCALL-011/012/013 等大用例，再按原子用例重算覆盖率；同时修正关键词误命中（设备管理/容量类用例不应映射到呼叫流程）"),
    ("覆盖缺口", "8 条路径零映射", "local.fxs_ip、local.ip_fxs、trunk.digital_fxs.inbound、trunk.fxs_fxo.outbound、trunk.fxo_fxs.inbound、trunk.ip_digital.outbound、trunk.sip_fxs.inbound、trunk.sip_ip.inbound 在官方 169 条中无任何映射", "确认这些路径是否在本次验收范围；在范围内则补原子用例，不在则显式标注“不适用”"),
    ("覆盖缺口", "FXS-FXS 板内/板间", "名义 12/12，但原子映射为 0，全部来自 TC-PBXCALL-011 等捆绑用例；且用例未注明板内/板间", "先补板内/板间两条原子用例，再覆盖正常与异常流程"),
    ("覆盖缺口", "119 个呼叫单元格", "官方用例未映射（详见 Excel 05/15 页）", "按优先级补原子用例，不要用大用例冒充覆盖"),
    ("真机状态", "全部路由场景", "路由/号码变换目前以配置读取和用例设计为主，未做端到端真机验收", "需按 route.* 逐项构造呼叫并核对线上信令与 CDR"),
    ("真机状态", "补充业务 17 条", "除场景模板试点外未批量真机执行", "先跑无条件前转模板，再扩展到遇忙/无应答"),
]


def load_json(rel: str) -> list[dict[str, Any]]:
    path = ROOT / rel
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def load_matrix() -> dict[str, Any]:
    MATRIX.load(force=True)
    return MATRIX.data


def items(matrix: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """matrix.yaml 的 endpoint_types/observations 以 id 为键，统一展开成带 id 的列表。"""
    value = matrix.get(key) or []
    if isinstance(value, dict):
        return [dict(item, id=item_id) for item_id, item in value.items() if isinstance(item, dict)]
    return list(value)


def item_map(items_list: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in items_list}


def _observations_text(values: list[str] | None) -> str:
    return "、".join(values or [])


def _signaling_expected(item: dict[str, Any]) -> str:
    expected = item.get("expected")
    if expected:
        return str(expected)
    messages = item.get("expected_messages") or []
    return "信令序列：" + " → ".join(str(value) for value in messages) if messages else ""


def _endpoint_label(matrix: dict[str, Any], endpoint_id: str) -> str:
    for item in items(matrix, "endpoint_types"):
        if item["id"] == endpoint_id:
            return item["label"]
    return endpoint_id


def _direction_label(value: str) -> str:
    return {
        "local": "本局",
        "outbound": "出局",
        "inbound": "入局",
        "transit": "汇接",
        "bidirectional": "双向",
    }.get(value, value)


def _path_label(matrix: dict[str, Any], path: dict[str, Any]) -> str:
    return (
        f"{_endpoint_label(matrix, path['caller'])} → "
        f"{_endpoint_label(matrix, path['callee'])}（{_direction_label(path['direction'])}）"
    )


def _flow_applies(path: dict[str, Any], flow: dict[str, Any]) -> bool:
    allowed = flow.get("applies_to_callee") or []
    return not allowed or path["callee"] in allowed


def _filter_observations(path: dict[str, Any], values: list[str]) -> list[str]:
    endpoints = {path.get("caller"), path.get("callee")}
    filtered: list[str] = []
    for value in values:
        if value == "release_circuit" and not endpoints & {"digital_trunk", "fxo_trunk"}:
            continue
        if value == "release_sip" and not endpoints & {"ip", "sip_trunk", "ims_trunk"}:
            continue
        if value == "user_state" and not endpoints & {"fxs", "ip"}:
            continue
        filtered.append(value)
    return filtered


def call_cells(matrix: dict[str, Any]) -> list[dict[str, Any]]:
    paths = items(matrix, "call_paths")
    flows = items(matrix, "call_flows")
    cells: list[dict[str, Any]] = []
    for path in paths:
        for flow in flows:
            if not _flow_applies(path, flow):
                continue
            required = _filter_observations(
                path,
                list(dict.fromkeys((path.get("required_observations") or []) + (flow.get("required_observations") or []))),
            )
            recommended = _filter_observations(
                path,
                list(
                    dict.fromkeys(
                        (path.get("recommended_observations") or []) + (flow.get("recommended_observations") or [])
                    )
                ),
            )
            cells.append(
                {
                    "path": path,
                    "flow": flow,
                    "required_observations": required,
                    "recommended_observations": recommended,
                }
            )
    return cells


def map_case_simple(matrix: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """直接复用 app.scenario_matrix.mapper.map_case，保证口径与官方覆盖报告一致。"""
    mapping = map_case(case)
    return {
        "family": mapping["family"],
        "paths": mapping["paths"],
        "flows": mapping["flows"],
        "cells": mapping["cells"],
        "signaling": mapping["signaling"],
        "routing": mapping["routing"],
        "needs_review": mapping["needs_review"],
        "needs_split": mapping["needs_split"],
        "reasons": mapping["reasons"],
    }


def _template_suggestion(path_id: str) -> tuple[str, str]:
    if path_id == "local.ip_ip":
        return "call.ip_to_ip（已存在）", "自动化（SIP UA）"
    if path_id in {"trunk.fxs_sip.outbound", "trunk.ip_sip.outbound"}:
        return "trunk.sip_outbound（已存在）", "自动化（SIPp + 对端）"
    if path_id in {"local.fxs_ip", "local.ip_fxs"}:
        return "待建 call.fxs_to_ip / call.ip_to_fxs", "半自动（FXS 话机 + SIP UA）"
    if path_id in {"local.fxs_fxs.same_board", "local.fxs_fxs.cross_board"}:
        return "待建 call.fxs_to_fxs", "人工/话机（需物理端口）"
    if path_id.startswith("trunk.digital"):
        return "待建 trunk.digital_inbound/outbound", "半自动（E1 对端 + SIP UA）"
    if path_id.startswith("trunk.ip_digital"):
        return "待建 trunk.digital_outbound", "自动化（SIPp + E1 对端）"
    if path_id.startswith("trunk.fxs_digital"):
        return "待建 trunk.digital_outbound", "半自动（FXS + E1 对端）"
    if path_id in {"trunk.fxs_fxo.outbound", "trunk.fxo_fxs.inbound"}:
        return "无（FXO 环路中继）", "人工（FXO 硬件）"
    if path_id.startswith("transit."):
        return "待建 transit.sip_digital / transit.digital_sip", "半自动（SIPp + E1 对端）"
    return "待建专用模板", "人工/半自动"


def _priority_suggestion(path_id: str, flow_id: str) -> str:
    if flow_id.startswith("normal."):
        return "P0" if path_id in {"local.ip_ip", "local.fxs_fxs.same_board", "local.fxs_fxs.cross_board"} or "digital" in path_id else "P1"
    if flow_id in {
        "abnormal.callee_busy",
        "abnormal.callee_unallocated",
        "abnormal.callee_no_answer",
        "abnormal.caller_cancel_ringing",
    }:
        return "P0" if "digital" in path_id or path_id in {"local.ip_ip", "local.fxs_fxs.same_board"} else "P1"
    return "P1"


def _execution_status(path_id: str, flow_id: str, designed: bool) -> tuple[str, str]:
    live = LIVE_CELLS.get((path_id, flow_id))
    if live is not None:
        return live
    if not designed:
        return "未覆盖", ""
    return "未执行（仅设计覆盖）", ""


def collect_official_mappings(matrix: dict[str, Any]) -> tuple[dict[tuple[str, str], list[str]], dict[str, list[str]], dict[str, list[str]]]:
    cell_cases: dict[tuple[str, str], list[str]] = defaultdict(list)
    signaling_cases: dict[str, list[str]] = defaultdict(list)
    routing_cases: dict[str, list[str]] = defaultdict(list)
    for label, rel in CASE_LIBRARIES:
        if label not in OFFICIAL_LIBRARIES:
            continue
        for case in load_json(rel):
            mapping = map_case_simple(matrix, case)
            for cell in mapping["cells"]:
                cell_cases[(cell["path_id"], cell["flow_id"])].append(case["case_id"])
            for item in mapping["signaling"]:
                signaling_cases[item].append(case["case_id"])
            for item in mapping["routing"]:
                routing_cases[item].append(case["case_id"])
    return cell_cases, signaling_cases, routing_cases


def coverage_breakdown(matrix: dict[str, Any]) -> dict[str, Any]:
    """区分“原子用例真实映射”和“大用例关键词捆绑映射”。

    官方 169 条中大量用例（如 TC-PBXCALL-011）在步骤里同时写了正常/异常多种流程，
    map_case 会把它们一次性映射到十几个单元格。这种名义覆盖不能当作验收覆盖。
    """
    atomic_cells: set[tuple[str, str]] = set()
    bundle_cells: set[tuple[str, str]] = set()
    atomic_cases: list[str] = []
    bundled_cases: list[str] = []
    for label, rel in CASE_LIBRARIES:
        if label not in OFFICIAL_LIBRARIES:
            continue
        for case in load_json(rel):
            mapping = map_case_simple(matrix, case)
            keys = {(cell["path_id"], cell["flow_id"]) for cell in mapping["cells"]}
            if not keys:
                continue
            if mapping["needs_split"]:
                bundle_cells |= keys
                bundled_cases.append(case["case_id"])
            else:
                atomic_cells |= keys
                atomic_cases.append(case["case_id"])
    all_paths = {path["id"] for path in items(matrix, "call_paths")}
    covered_paths = {path_id for path_id, _ in atomic_cells | bundle_cells}
    return {
        "nominal_cells": len(atomic_cells | bundle_cells),
        "atomic_cells": len(atomic_cells),
        "bundle_only_cells": len(bundle_cells - atomic_cells),
        "atomic_cases": atomic_cases,
        "bundled_call_cases": bundled_cases,
        "zero_paths": sorted(all_paths - covered_paths),
        "atomic_keys": atomic_cells,
        "bundle_keys": bundle_cells,
    }


def build_markdown(matrix: dict[str, Any], markdown_path: Path) -> None:
    cells = call_cells(matrix)
    flow_order = [item["id"] for item in items(matrix, "call_flows")]
    cell_cases, signaling_cases, routing_cases = collect_official_mappings(matrix)
    breakdown = coverage_breakdown(matrix)

    designed_keys = set(cell_cases)
    all_cell_keys = {(cell["path"]["id"], cell["flow"]["id"]) for cell in cells}
    live_pass = {(p, f) for (p, f) in all_cell_keys if LIVE_CELLS.get((p, f), ("", ""))[0] == "已真机通过"}
    live_partial = {(p, f) for (p, f) in all_cell_keys if LIVE_CELLS.get((p, f), ("", ""))[0] == "部分通过"}
    missing = {(c["path"]["id"], c["flow"]["id"]) for c in cells} - designed_keys

    total = len(cells)
    designed = len(designed_keys)
    lines: list[str] = []
    lines.append("# IPPBX 测试场景矩阵（v1.0）")
    lines.append("")
    lines.append(f"> 生成日期：{date.today().isoformat()}  ")
    lines.append("> 数据源：`app/scenario_matrix/matrix.yaml`（v1）、`testcase_template/cases_PBX.json`、`cases_scenario_matrix_atomic.json`、`cases_sip_protocol_interop.json`、`cases_WEB.json`  ")
    lines.append("> 配套明细：`testcase_template/test_scenario_matrix_20261130.xlsx`（17 个工作表，含 211 个原子单元格逐行拆分 + 169 条用例逐坐标拆分）  ")
    lines.append("> 状态：**待审核**")
    lines.append("")
    lines.append("## 0. 审核说明")
    lines.append("")
    lines.append("这份文档把过去几天梳理的场景收敛成一张可核对的矩阵，Excel 是逐条拆分版。审核时建议按以下顺序：")
    lines.append("")
    lines.append("1. **路径是否有遗漏**：6 类端点（FXS/IP/E1数字/SIP中继/FXO/IMS）两两组合是否覆盖实际组网；当前 17 条路径。")
    lines.append("2. **流程是否有遗漏**：13 个正常/异常流程是否覆盖验收要求；尤其关注未注册、缺席、封锁、呼叫受限。")
    lines.append("3. **观察点是否足够**：11 个观察点是否覆盖信令、媒体、释放、用户状态、话单、告警。")
    lines.append("4. **缺口是否在范围内**：119 个未设计单元格是“暂不需要”还是“漏了”；Excel `05_呼叫矩阵211` 与 `15_待确认清单` 可直接筛选。")
    lines.append("5. **拆分是否正确**：120 条用例被识别为多路径/多流程（需拆分，其中 55 条为呼叫类），是否应按 Excel 的建议拆成原子用例。")
    lines.append("6. **真机状态是否如实**：只有有会话证据的单元格才标“已真机通过/部分通过”，其余一律“未执行”，不把设计覆盖当执行通过。")
    lines.append("")
    lines.append("## 1. 场景模型与坐标")
    lines.append("")
    lines.append("```text")
    lines.append("场景族（call / signaling / routing / protocol / supplementary / web / capacity）")
    lines.append("  └─ 呼叫路径（谁通过什么接口呼叫谁，17 条）")
    lines.append("       └─ 呼叫流程（正常/异常、谁挂机、为什么失败，13 个）")
    lines.append("            └─ 观察点/判据（振铃、显号、媒体、保持、释放、用户状态、CDR、信令、告警，11 个）")
    lines.append("                 └─ 执行模板 / 原子用例（call.ip_to_ip、sip.*、trunk.sip_outbound、sup.call_forward 等）")
    lines.append("```")
    lines.append("")
    lines.append("矩阵坐标：`path_id × flow_id`；一条大用例命中多个坐标时必须拆分，禁止压成一次执行。")
    lines.append("")
    lines.append("## 2. 总览")
    lines.append("")
    lines.append("| 维度 | 数量 | 说明 |")
    lines.append("|---|---:|---|")
    lines.append(f"| 端点类型 | {len(items(matrix, "endpoint_types"))} | FXS / IP / E1数字 / SIP中继 / FXO / IMS |")
    lines.append(f"| 呼叫路径 | {len(matrix['call_paths'])} | 本局 5、数字中继 6、SIP 中继 4、FXO 2、汇接 2（路径有交叉计数） |")
    lines.append(f"| 呼叫流程 | {len(items(matrix, "call_flows"))} | 正常 2、异常 11 |")
    lines.append(f"| 观察点 | {len(items(matrix, "observations"))} | 信令/媒体/保持/释放/用户状态/CDR/告警 |")
    lines.append(f"| 呼叫单元格 | **{total}** | 17×13 按被叫类型过滤后 |")
    lines.append(f"| 信令场景 | {len(items(matrix, "signaling_scenarios"))} | 出入局、汇接、同抢、释放方式、链路倒换 |")
    lines.append(f"| 路由场景 | {len(items(matrix, "routing_scenarios"))} | 选路、号码变换、优先级、溢出、负荷分担、权限 |")
    lines.append("| 官方覆盖用例 | 169 | `cases_PBX.json` 167 + 原子补缺 2 |")
    lines.append(f"| 名义映射单元格 | {breakdown['nominal_cells']} | 关键词命中即算，含大用例捆绑映射 |")
    lines.append(f"| 原子映射单元格 | {breakdown['atomic_cells']} | 仅计只命中 1 个坐标的用例 |")
    lines.append(f"| 零映射路径 | {len(breakdown['zero_paths'])} | {('、'.join(breakdown['zero_paths'])) or '无'} |")
    lines.append("")
    lines.append("**覆盖结论（务必区分两个口径）**：")
    lines.append("")
    lines.append(f"- **名义覆盖**：**{designed}/{total}（{designed / total:.1%}）**，缺口 **{len(missing)}**。这个数字包含大量“一条大用例命中十几个坐标”的捆绑映射，只能作为设计线索，不能作为验收覆盖。")
    lines.append(f"- **原子覆盖**：**{breakdown['atomic_cells']}/{total}（{breakdown['atomic_cells'] / total:.1%}）**。仅 {('、'.join(breakdown['atomic_cases'])) or '无'} 是单坐标用例；另有 **{breakdown['bundle_only_cells']}** 个单元格只能靠需拆分的捆绑用例命中。")
    lines.append(f"- 信令场景：**{len(signaling_cases)}/9**；路由场景：**{len(routing_cases)}/9**。")
    lines.append(f"- 真机口径：211 格中已通过 **{len(live_pass)}** 格、部分通过 **{len(live_partial)}** 格；其余无通过证据。")
    lines.append("")
    lines.append("> 注意：名义覆盖 ≠ 原子覆盖 ≠ 真机通过。官方库命中的 2 条单坐标用例也不是严格呼叫流程用例：TC-PBXCALL-001 实为注册容量用例，TC-PBXAUX-042 是媒体并发用例（“封锁”指 E1 话路封锁，被关键词误命中）。严格意义的原子呼叫流程覆盖接近 0，而不是 43.6%。")
    lines.append("")
    lines.append("## 3. 呼叫场景矩阵")
    lines.append("")
    lines.append("### 3.1 呼叫路径（17）")
    lines.append("")
    lines.append("| # | 路径 ID | 主叫 | 被叫 | 方向 | 协议 | 必需观察点 | 推荐 | 来源 |")
    lines.append("|---:|---|---|---|---|---|---|---|---|")
    for index, path in enumerate(matrix["call_paths"], 1):
        lines.append(
            f"| {index} | `{path['id']}` | {_endpoint_label(matrix, path['caller'])} | "
            f"{_endpoint_label(matrix, path['callee'])} | {_direction_label(path['direction'])} | "
            f"{'、'.join(path.get('protocols') or [])} | {_observations_text(path.get('required_observations'))} | "
            f"{_observations_text(path.get('recommended_observations'))} | {'、'.join(path.get('source') or [])} |"
        )
    lines.append("")
    lines.append("### 3.2 呼叫流程（13）")
    lines.append("")
    lines.append("| # | 流程 ID | 名称 | 结果 | 终止方 | 适用被叫 | 期望 | 必需观察点 |")
    lines.append("|---:|---|---|---|---|---|---|---|")
    for index, flow in enumerate(items(matrix, "call_flows"), 1):
        lines.append(
            f"| {index} | `{flow['id']}` | {FLOW_NAMES.get(flow['id'], flow['id'])} | {flow['outcome']} | "
            f"{flow.get('terminate_by', '-')} | {('、'.join(_endpoint_label(matrix, value) for value in flow.get('applies_to_callee') or [])) or '全部'} | "
            f"{flow['expected']} | {_observations_text(flow.get('required_observations'))} |"
        )
    lines.append("")
    lines.append("### 3.3 观察点（11）")
    lines.append("")
    lines.append("| 观察点 | 名称 | 判定内容 | 证据 |")
    lines.append("|---|---|---|---|")
    for item in items(matrix, "observations"):
        lines.append(
            f"| `{item['id']}` | {item['label']} | {item['description']} | {_observations_text(item.get('evidence'))} |"
        )
    lines.append("")
    lines.append("### 3.4 覆盖网格（17 路径 × 13 流程）")
    lines.append("")
    lines.append("图例：✅ 已真机通过；🟡 部分通过；⬜ 仅设计覆盖（官方 169 条用例映射）；❌ 无设计且无执行证据；— 该流程不适用于此路径。真机证据可来自非官方用例库（如 GROUP_A 的 TC-CALL 系列），因此会出现“真机通过但官方库未设计”的单元格。")
    lines.append("")
    header = "| 路径 \\ 流程 | " + " | ".join(
        f"F{index:02d}" for index in range(1, len(flow_order) + 1)
    ) + " | 名义/总数 | 真机通过 |"
    lines.append(header)
    lines.append("|---|" + "---|" * len(flow_order) + "---:|---:|")
    for path in matrix["call_paths"]:
        row = [f"`{path['id']}`"]
        row_designed = 0
        row_live = 0
        for flow_id in flow_order:
            key = (path["id"], flow_id)
            if key not in {(c["path"]["id"], c["flow"]["id"]) for c in cells}:
                row.append("—")
                continue
            if key not in missing:
                row_designed += 1
            status = LIVE_CELLS.get(key, ("", ""))[0]
            if status == "已真机通过":
                row.append("✅")
                row_live += 1
            elif status == "部分通过":
                row.append("🟡")
            elif key in missing:
                row.append("❌")
            else:
                row.append("⬜")
        row.append(f"{row_designed}/{sum(1 for c in cells if c['path']['id'] == path['id'])}")
        row.append(str(row_live))
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    lines.append("流程编号：")
    lines.append("")
    for index, flow_id in enumerate(flow_order, 1):
        lines.append(f"- F{index:02d} = `{flow_id}`（{FLOW_NAMES.get(flow_id, flow_id)}）")
    lines.append("")
    lines.append("### 3.5 覆盖缺口汇总")
    lines.append("")
    lines.append("| 路径 | 流程总数 | 名义映射 | 原子映射 | 仅捆绑 | 未映射 | 未映射流程 |")
    lines.append("|---|---:|---:|---:|---:|---:|---|")
    for path in matrix["call_paths"]:
        applicable = [c for c in cells if c["path"]["id"] == path["id"]]
        missing_flows = [c["flow"]["id"] for c in applicable if (path["id"], c["flow"]["id"]) in missing]
        atomic_count = sum(1 for key in breakdown["atomic_keys"] if key[0] == path["id"])
        nominal_count = len(applicable) - len(missing_flows)
        lines.append(
            f"| `{path['id']}` | {len(applicable)} | {nominal_count} | {atomic_count} | "
            f"{nominal_count - atomic_count} | {len(missing_flows)} | {_observations_text(missing_flows) or '无'} |"
        )
    lines.append("")
    lines.append("未设计单元格的完整列表见 Excel `05_呼叫矩阵211`（筛选“设计覆盖=未覆盖”）与 `15_待确认清单`。")
    lines.append("")
    lines.append("## 4. 信令场景矩阵（9）")
    lines.append("")
    lines.append("| # | 场景 ID | 名称 | 协议 | 方向 | 关键判据 | 必需观察点 | 设计覆盖用例 | 真机状态 |")
    lines.append("|---:|---|---|---|---|---|---|---|---|")
    for index, item in enumerate(items(matrix, "signaling_scenarios"), 1):
        status, note = LIVE_SIGNALING.get(item["id"], ("未执行", ""))
        lines.append(
            f"| {index} | `{item['id']}` | {SIGNALING_NAMES.get(item['id'], item['id'])} | "
            f"{'、'.join(item.get('protocols') or [])} | {_direction_label(item['direction'])} | {_signaling_expected(item)} | "
            f"{_observations_text(item.get('required_observations'))} | "
            f"{_observations_text(signaling_cases.get(item['id'], []))} | {status}{('（' + note + '）') if note else ''} |"
        )
    lines.append("")
    lines.append("## 5. 路由与号码变换矩阵（9）")
    lines.append("")
    lines.append("| # | 场景 ID | 名称 | 操作 | 关键判据 | 必需观察点 | 设计覆盖用例 | 真机状态 |")
    lines.append("|---:|---|---|---|---|---|---|---|")
    for index, item in enumerate(items(matrix, "routing_scenarios"), 1):
        lines.append(
            f"| {index} | `{item['id']}` | {ROUTING_NAMES.get(item['id'], item['id'])} | {item['operation']} | "
            f"{_signaling_expected(item)} | {_observations_text(item.get('required_observations'))} | "
            f"{_observations_text(routing_cases.get(item['id'], []))} | 未执行（配置读取/用例设计为主） |"
        )
    lines.append("")
    lines.append("## 6. SIP 协议与网间互通矩阵（30）")
    lines.append("")
    lines.append("| 类别 | 数量 | 已真机通过 | 未执行 | 说明 |")
    lines.append("|---|---:|---:|---:|---|")
    sip_cases = load_json("testcase_template/cases_sip_protocol_interop.json")
    sip_only = [c for c in sip_cases if c["case_id"].startswith("TC-SIP-")]
    interop = [c for c in sip_cases if c["case_id"].startswith("TC-INT-")]
    sip_pass = [c for c in sip_only if LIVE_SIP.get(c["case_id"], ("", ""))[0] == "已真机通过"]
    sip_pending = [c for c in sip_only if c["case_id"] not in LIVE_SIP or LIVE_SIP[c["case_id"]][0] != "已真机通过"]
    lines.append(f"| SIP 协议一致性 | {len(sip_only)} | {len(sip_pass)} | {len(sip_pending)} | 注册/鉴权/注销/呼叫/PRACK/Session Timer/CANCEL/OPTIONS/SDP/DTMF |")
    lines.append(f"| 网间互通（TGW/Siphon/IMS） | {len(interop)} | 0 | {len(interop)} | 需 TGW/IMS/Siphon 对端配合，含 TC-INT-012 前置未满足 |")
    lines.append("")
    lines.append("SIP 协议用例明细：")
    lines.append("")
    lines.append("| 用例 ID | 名称 | 状态 | 真机状态 | 证据/备注 |")
    lines.append("|---|---|---|---|---|")
    for case in sip_only:
        status, note = LIVE_SIP.get(case["case_id"], ("未执行", ""))
        lines.append(f"| `{case['case_id']}` | {case['case_name']} | {case.get('status', '')} | {status} | {note} |")
    lines.append("")
    lines.append("网间互通用例明细（全部未真机执行）：")
    lines.append("")
    lines.append("| 用例 ID | 名称 | 预期 | 前置/备注 |")
    lines.append("|---|---|---|---|")
    for case in interop:
        lines.append(
            f"| `{case['case_id']}` | {case['case_name']} | {case.get('expected_result', '')} | "
            f"{case.get('precondition') or ''} |"
        )
    lines.append("")
    lines.append("## 7. 补充业务与增值业务矩阵")
    lines.append("")
    lines.append("补充业务 17 条 + 增值业务 8 条。当前只有无条件前转有 `sup.call_forward` 场景模板；其余以人工/半自动为主。")
    lines.append("")
    lines.append("| 用例 ID | 名称 | 场景模板/实施方式 | 真机状态 |")
    lines.append("|---|---|---|---|")
    for label, rel in CASE_LIBRARIES:
        if label not in {"PBX"}:
            continue
        for case in load_json(rel):
            if case.get("module") not in {"补充业务", "增值功能"}:
                continue
            template = "sup.call_forward" if case["case_id"] in {"TC-PBXSUP-006", "TC-PBXSUP-007", "TC-PBXSUP-008"} else "待建/人工"
            lines.append(f"| `{case['case_id']}` | {case['case_name']} | {template} | 未执行（仅设计/试点） |")
    lines.append("")
    lines.append("## 8. Web 网管矩阵")
    lines.append("")
    lines.append("- 用例：`cases_WEB.json` 93 条，覆盖 WF01–WF133 共 82/82 功能需求、50/50 页面。")
    lines.append("- 当前状态：设计覆盖 100%，真机仅验证了“保存即写库 + 应用通知 CSU + 一键应用”机制（.33，2026-11-27），未批量执行 93 条。")
    lines.append("- 阻断项：登录图形验证码（需免验证码测试账号或 OCR）、写操作需 lease + 闲时窗口。")
    lines.append("- 明细见 Excel `10_Web网管`。")
    lines.append("")
    lines.append("## 9. 容量与稳定性矩阵")
    lines.append("")
    lines.append("| 用例 ID | 名称 | 指标/判据 | 当前状态 |")
    lines.append("|---|---|---|---|")
    capacity_ids = {
        "TC-PBXAUX-019",
        "TC-PBXAUX-020",
        "TC-PBXAUX-021",
        "TC-PBXAUX-022",
        "TC-PBXAUX-023",
        "TC-PBXAUX-024",
        "TC-PBXAUX-028",
        "TC-PBXAUX-029",
        "TC-PBXAUX-030",
        "TC-PBXAUX-031",
        "TC-PBXAUX-040",
        "TC-PBXAUX-041",
        "TC-PBXAUX-042",
        "TC-PBXTRK-022",
        "TC-PBXMGT-007",
        "TC-PBXMGT-020",
    }
    for case in load_json("testcase_template/cases_PBX.json"):
        if case["case_id"] in capacity_ids:
            lines.append(f"| `{case['case_id']}` | {case['case_name']} | {case.get('verify_points', '')} | 未执行/部分（见执行证据） |")
    lines.append("")
    lines.append("已有真机容量证据：")
    lines.append("")
    lines.append("- station252 80+80 路纯呼叫：峰值 117/120 电路占用，7 次真实同抢全部重选成功，结束后 120 路空闲。")
    lines.append("- station1 30+30 长通话：60/60 占用，出局全偶数 CIC、入局全奇数 CIC，同 CIC=0。")
    lines.append("- 注意：这是中继电路容量与同抢证据，不等同于 SIP 注册/媒体并发、BHSA/BHCA 指标。")
    lines.append("")
    lines.append("## 10. 执行状态与证据")
    lines.append("")
    lines.append("| 日期 | 范围 | 用例 | 结果 | 证据 | 未验证 |")
    lines.append("|---|---|---|---|---|---|")
    for row in LIVE_SESSIONS:
        lines.append(
            f"| {row['date']} | {row['scope']} | {row['cases']} | {row['result']} | {row['evidence']} | {row['not_verified']} |"
        )
    lines.append("")
    lines.append("## 11. 待审核问题清单")
    lines.append("")
    lines.append("### 11.1 明确缺口/已知问题")
    lines.append("")
    lines.append("| # | 类别 | 对象 | 问题 | 建议 |")
    lines.append("|---:|---|---|---|---|")
    for index, (category, target, issue, action) in enumerate(KNOWN_ISSUES, 1):
        lines.append(f"| {index} | {category} | `{target}` | {issue} | {action} |")
    lines.append("")
    lines.append("### 11.2 需要人工确认的语义问题")
    lines.append("")
    lines.append("1. **FXS-FXS 板内/板间**：PBX 语料有大量 FXS 互拨用例未注明板内/板间，当前映射为两个候选路径并标 `needs_review`；需按物理板位决定是否拆两条。")
    lines.append("2. **同一用例多流程**：如 TC-PBXCALL-011/012/013 同时包含正常挂机、振铃取消、空号、忙、无应答、DND、未注册、缺席、封锁、受限等十余个流程；必须拆成原子用例，不能整条执行后报“通过”。")
    lines.append("3. **观察点能力**：本局 FXS 路径不会要求“电路时隙释放”，纯数字中继路径不会要求“SIP 会话释放”；Excel 已按路径能力过滤，请确认过滤规则是否符合验收口径。")
    lines.append("4. **未注册流程**只适用于 IP/SIP/IMS 被叫；FXS 被叫不应生成该单元格，Excel 中已过滤。")
    lines.append("5. **路由场景真机化**：`route.*` 目前只有设计覆盖，未见端到端“线上信令实际号码 + CDR 落地号码”双证据；建议列为下一轮 P0。")
    lines.append("6. **SIP 异常分支**：TC-SIP-010/011/012/014/015/018 未执行；其中 486/404/480 是异常流程矩阵的关键判据，建议优先补。")
    lines.append("7. **88 条未映射不都是漏测**：其中 设备管理 32、辅助功能 26、基本呼叫 8、中继对接 6、补充业务 3、安全配置 3、系统工具 3、告警验证 3、自动总机 2、增值功能 1、路由呼叫 1。基本呼叫里的 TC-PBXCALL-002/003/005 实际是注册/注销/鉴权/OPTIONS 类协议用例，不属于呼叫路径矩阵；应归入协议矩阵，而不是硬塞进 211 格。请按 Excel `13_用例映射` 的“映射状态”列逐条判定：补坐标、转协议/配置矩阵，或标不适用。")
    lines.append("")
    lines.append("## 12. 文件与复现")
    lines.append("")
    lines.append("```bash")
    lines.append("# 重新生成文档与 Excel")
    lines.append("./venv/bin/python scripts/generate_scenario_matrix_report.py")
    lines.append("")
    lines.append("# 机器矩阵校验与覆盖报告")
    lines.append("./venv/bin/python scripts/scenario_matrix.py validate")
    lines.append("./venv/bin/python scripts/scenario_matrix.py coverage \\")
    lines.append("  --cases testcase_template/cases_PBX.json \\")
    lines.append("  --cases testcase_template/cases_scenario_matrix_atomic.json \\")
    lines.append("  --format markdown")
    lines.append("```")
    lines.append("")
    lines.append("| 文件 | 用途 |")
    lines.append("|---|---|")
    lines.append("| `app/scenario_matrix/matrix.yaml` | 机器可读的固定场景目录（唯一真相源） |")
    lines.append("| `docs/design/scenario-matrix-20261129.md` | 矩阵 V1 设计与验收规则 |")
    lines.append("| `docs/design/scenario-matrix-coverage-pbx-20261129.md` | 官方覆盖报告（169 条口径） |")
    lines.append("| `docs/design/test-scenario-matrix-20261130.md` | 本文档（审核版） |")
    lines.append("| `testcase_template/test_scenario_matrix_20261130.xlsx` | 详细拆分 Excel（17 个工作表） |")
    lines.append("| `testcase_template/cases_scenario_matrix_atomic.json` | 数字入局/同抢原子补缺用例 |")
    lines.append("")

    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    # 表格单元格内的换行会截断 Markdown 表格，统一转成 <br>。
    rendered = ["|".join(part.replace("\n", "<br>") for part in line.split("|")) if line.startswith("|") else line for line in lines]
    markdown_path.write_text("\n".join(rendered), encoding="utf-8")


def _style_header(ws, row: int = 1) -> None:
    fill = PatternFill("solid", fgColor="1F4E78")
    font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF", size=10)
    alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="D9D9D9")
    for cell in ws[row]:
        cell.fill = fill
        cell.font = font
        cell.alignment = alignment
        cell.border = Border(bottom=thin)


def _prepare_sheet(ws, headers: list[str], widths: list[int]) -> None:
    ws.append(headers)
    _style_header(ws)
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 28
    ws.auto_filter.ref = ws.dimensions


def _write_rows(ws, rows: list[list[Any]], status_col: int | None = None) -> None:
    status_fill = {
        "已真机通过": PatternFill("solid", fgColor="C6EFCE"),
        "部分通过": PatternFill("solid", fgColor="FFEB9C"),
        "未执行": PatternFill("solid", fgColor="F2F2F2"),
        "未执行（仅设计覆盖）": PatternFill("solid", fgColor="F2F2F2"),
        "未覆盖": PatternFill("solid", fgColor="FFC7CE"),
        "能力缺口": PatternFill("solid", fgColor="FFC7CE"),
    }
    for row in rows:
        ws.append(row)
        excel_row = ws.max_row
        for cell in ws[excel_row]:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.font = Font(name="Microsoft YaHei", size=9)
        if status_col:
            value = row[status_col - 1]
            if value in status_fill:
                ws.cell(row=excel_row, column=status_col).fill = status_fill[value]


def _status_summary(matrix: dict[str, Any]) -> dict[str, Any]:
    cells = call_cells(matrix)
    cell_cases, signaling_cases, routing_cases = collect_official_mappings(matrix)
    designed = set(cell_cases)
    total = len(cells)
    all_keys = {(cell["path"]["id"], cell["flow"]["id"]) for cell in cells}
    live_pass = sum(1 for key in all_keys if LIVE_CELLS.get(key, ("", ""))[0] == "已真机通过")
    live_partial = sum(1 for key in all_keys if LIVE_CELLS.get(key, ("", ""))[0] == "部分通过")
    live_pending = designed - {
        key
        for key in designed
        if LIVE_CELLS.get(key, ("", ""))[0] in {"已真机通过", "部分通过"}
    }
    breakdown = coverage_breakdown(matrix)
    return {
        "total": total,
        "designed": len(designed),
        "missing": total - len(designed),
        "atomic": breakdown["atomic_cells"],
        "bundle_only": breakdown["bundle_only_cells"],
        "zero_paths": len(breakdown["zero_paths"]),
        "live_pass": live_pass,
        "live_partial": live_partial,
        "live_pending": len(live_pending),
        "signaling": len(signaling_cases),
        "routing": len(routing_cases),
    }


def build_excel(matrix: dict[str, Any], excel_path: Path) -> None:
    cells = call_cells(matrix)
    cell_cases, signaling_cases, routing_cases = collect_official_mappings(matrix)
    designed = set(cell_cases)
    summary = _status_summary(matrix)
    breakdown = coverage_breakdown(matrix)

    wb = Workbook()

    # 00 说明
    ws = wb.active
    ws.title = "00_说明"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 110
    rows = [
        ("文档名称", "IPPBX 测试场景矩阵（详细拆分）"),
        ("版本", "v1.0"),
        ("生成日期", str(date.today())),
        ("数据源", "app/scenario_matrix/matrix.yaml v1；cases_PBX.json；cases_scenario_matrix_atomic.json；cases_sip_protocol_interop.json；cases_WEB.json；cases_GROUP_A~E.json；app/scenario_templates/*.yaml"),
        ("配套文档", "docs/design/test-scenario-matrix-20261130.md"),
        ("覆盖口径", "官方覆盖仅计入 cases_PBX.json（167）+ cases_scenario_matrix_atomic.json（2），共 169 条；其它用例库单独展示，不混入官方覆盖率。"),
        ("真机口径", "只有会话文档/证据 tag 明确记录的结果才标“已真机通过/部分通过”；设计覆盖不等同于执行通过。"),
        ("图例-设计覆盖", "已覆盖=有官方用例映射；未覆盖=暂无用例命中该单元格。"),
        ("图例-真机状态", "已真机通过 / 部分通过 / 未执行（仅设计覆盖） / 能力缺口 / 未覆盖。"),
        ("审核列", "各明细表末尾的“审核结论/审核备注”为空白列，可直接填写：确认 / 修改 / 删除 / 新增。"),
        ("", ""),
        ("工作表", "说明"),
        ("01_总览", "场景数量、覆盖与执行状态统计"),
        ("02_呼叫路径", "17 条呼叫路径及观察点"),
        ("03_呼叫流程", "13 个正常/异常流程及判据"),
        ("04_观察点", "11 个观察点定义与证据"),
        ("05_呼叫矩阵211", "211 个原子单元格逐行拆分：步骤骨架、预期、模板、状态"),
        ("06_信令场景", "9 个信令场景及真机状态"),
        ("07_路由场景", "9 个路由/号码变换场景"),
        ("08_SIP协议互通", "30 条 SIP 协议一致性与网间互通用例"),
        ("09_补充业务增值", "17 条补充业务 + 8 条增值业务"),
        ("10_Web网管", "93 条 Web 网管用例"),
        ("11_容量可靠性", "容量/稳定性相关用例与已有真机证据"),
        ("12_场景模板", "11 个可执行场景模板及判据"),
        ("13_用例映射", "169 条官方覆盖用例的矩阵坐标与拆分建议"),
        ("14_执行证据", "真机会话、结果与未验证项"),
        ("15_待确认清单", "缺口、歧义、阻塞、已知问题"),
        ("16_用例拆分", "169 条官方用例逐条展开到矩阵单元格（一条用例命中多个坐标时拆成多行）"),
    ]
    for key, value in rows:
        ws.append([key, value])
        excel_row = ws.max_row
        ws.cell(row=excel_row, column=1).font = Font(name="Microsoft YaHei", bold=True, size=10)
        ws.cell(row=excel_row, column=2).font = Font(name="Microsoft YaHei", size=10)
        ws.cell(row=excel_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    ws["A1"].font = Font(name="Microsoft YaHei", bold=True, size=16, color="1F4E78")
    ws.merge_cells("A1:B1")

    # 01 总览
    ws = wb.create_sheet("01_总览")
    _prepare_sheet(ws, ["指标", "数值", "说明"], [40, 14, 70])
    overview_rows = [
        ["端点类型", len(items(matrix, "endpoint_types")), "FXS / IP / E1数字 / SIP中继 / FXO / IMS"],
        ["呼叫路径", len(matrix["call_paths"]), "本局 5、数字中继 6、SIP 中继 4、FXO 2、汇接 2（有交叉）"],
        ["呼叫流程", len(items(matrix, "call_flows")), "正常 2、异常 11"],
        ["观察点", len(items(matrix, "observations")), "信令/媒体/保持/释放/用户状态/CDR/告警"],
        ["呼叫单元格", summary["total"], "17×13 按被叫类型过滤"],
        ["名义映射单元格", summary["designed"], f"{summary['designed'] / summary['total']:.1%}；含大用例捆绑映射，仅作设计线索"],
        ["原子映射单元格", summary["atomic"], f"{summary['atomic'] / summary['total']:.1%}；只命中 1 个坐标的用例"],
        ["仅捆绑映射单元格", summary["bundle_only"], "只能靠需拆分的大用例命中"],
        ["零映射路径", summary["zero_paths"], "17 条路径中完全没有官方用例映射的条数"],
        ["未映射单元格", summary["missing"], f"{summary['missing'] / summary['total']:.1%}"],
        ["真机已通过单元格", summary["live_pass"], "仅有明确会话证据的单元格"],
        ["真机部分通过单元格", summary["live_partial"], "如数字入局仅验主叫挂机"],
        ["真机未执行单元格", summary["live_pending"], "设计覆盖但无端到端真机证据"],
        ["信令场景", f"{summary['signaling']}/9", "设计覆盖口径"],
        ["路由场景", f"{summary['routing']}/9", "设计覆盖口径"],
        ["SIP 协议用例", "18", "已真机通过 12 条，未执行 6 条"],
        ["网间互通用例", "12", "全部未真机执行，需 TGW/IMS/Siphon 配合"],
        ["补充业务用例", "17", "仅无条件前转有模板试点"],
        ["增值业务用例", "8", "未批量真机执行"],
        ["Web 网管用例", "93", "设计覆盖 100%，未批量真机执行"],
        ["容量/稳定性用例", "16", "中继容量有部分真机证据，SIP/媒体并发未验"],
    ]
    _write_rows(ws, overview_rows)

    # 02 呼叫路径
    ws = wb.create_sheet("02_呼叫路径")
    _prepare_sheet(
        ws,
        ["#", "路径 ID", "主叫", "被叫", "方向", "范围", "协议", "必需观察点", "推荐观察点", "来源", "设计覆盖用例数", "审核结论", "审核备注"],
        [5, 32, 16, 16, 8, 10, 22, 60, 20, 26, 14, 12, 24],
    )
    for index, path in enumerate(matrix["call_paths"], 1):
        count = sum(len(cell_cases.get((path["id"], flow["id"]), [])) for flow in items(matrix, "call_flows"))
        ws.append(
            [
                index,
                path["id"],
                _endpoint_label(matrix, path["caller"]),
                _endpoint_label(matrix, path["callee"]),
                _direction_label(path["direction"]),
                path.get("scope", ""),
                "、".join(path.get("protocols") or []),
                _observations_text(path.get("required_observations")),
                _observations_text(path.get("recommended_observations")),
                "、".join(path.get("source") or []),
                count,
                "",
                "",
            ]
        )
    _write_rows(ws, [])

    # 03 呼叫流程
    ws = wb.create_sheet("03_呼叫流程")
    _prepare_sheet(
        ws,
        ["#", "流程 ID", "名称", "结果", "终止方", "适用被叫", "关键词", "期望", "必需观察点", "来源", "设计覆盖用例数", "审核结论", "审核备注"],
        [5, 32, 24, 12, 10, 14, 40, 70, 55, 20, 14, 12, 24],
    )
    for index, flow in enumerate(items(matrix, "call_flows"), 1):
        count = sum(
            len(cell_cases.get((path["id"], flow["id"]), []))
            for path in matrix["call_paths"]
            if _flow_applies(path, flow)
        )
        ws.append(
            [
                index,
                flow["id"],
                FLOW_NAMES.get(flow["id"], flow["id"]),
                flow["outcome"],
                flow.get("terminate_by", ""),
                _observations_text(flow.get("applies_to_callee")) or "全部",
                "、".join(flow.get("keywords") or []),
                flow["expected"],
                _observations_text(flow.get("required_observations")),
                "、".join(flow.get("source") or []),
                count,
                "",
                "",
            ]
        )
    _write_rows(ws, [])

    # 04 观察点
    ws = wb.create_sheet("04_观察点")
    _prepare_sheet(ws, ["#", "观察点", "名称", "判定内容", "证据", "审核结论", "审核备注"], [5, 20, 16, 90, 40, 12, 24])
    for index, item in enumerate(items(matrix, "observations"), 1):
        ws.append([index, item["id"], item["label"], item["description"], _observations_text(item.get("evidence")), "", ""])
    _write_rows(ws, [])

    # 05 呼叫矩阵 211
    ws = wb.create_sheet("05_呼叫矩阵211")
    headers = [
        "原子编号",
        "路径 ID",
        "路径名称",
        "主叫接口",
        "被叫接口",
        "方向",
        "流程 ID",
        "流程名称",
        "结果",
        "终止方",
        "必需观察点",
        "推荐观察点",
        "测试步骤骨架",
        "预期结果",
        "建议执行模板",
        "实施方式",
        "优先级",
        "设计覆盖用例",
        "设计覆盖",
        "覆盖类型",
        "真机状态",
        "证据/备注",
        "审核结论",
        "审核备注",
    ]
    _prepare_sheet(
        ws,
        headers,
        [10, 30, 34, 14, 14, 8, 30, 22, 10, 8, 55, 20, 75, 70, 34, 24, 8, 45, 10, 10, 18, 55, 12, 24],
    )
    for index, cell in enumerate(cells, 1):
        path = cell["path"]
        flow = cell["flow"]
        key = (path["id"], flow["id"])
        case_ids = cell_cases.get(key, [])
        is_designed = key in designed
        template, mode = _template_suggestion(path["id"])
        status, note = _execution_status(path["id"], flow["id"], is_designed)
        ws.append(
            [
                f"AT-CALL-{index:03d}",
                path["id"],
                _path_label(matrix, path),
                _endpoint_label(matrix, path["caller"]),
                _endpoint_label(matrix, path["callee"]),
                _direction_label(path["direction"]),
                flow["id"],
                FLOW_NAMES.get(flow["id"], flow["id"]),
                "接通" if flow["outcome"] == "connected" else "未接通",
                flow.get("terminate_by", "-"),
                _observations_text(cell["required_observations"]),
                _observations_text(cell["recommended_observations"]),
                FLOW_STEPS.get(flow["id"], ""),
                flow["expected"],
                template,
                mode,
                _priority_suggestion(path["id"], flow["id"]),
                "、".join(case_ids),
                "已覆盖" if is_designed else "未覆盖",
                "原子" if key in breakdown["atomic_keys"] else ("仅捆绑" if key in breakdown["bundle_keys"] else "无"),
                status,
                note,
                "",
                "",
            ]
        )
    _write_rows(ws, [], status_col=21)

    # 06 信令场景
    ws = wb.create_sheet("06_信令场景")
    _prepare_sheet(
        ws,
        ["#", "场景 ID", "名称", "协议", "方向", "关键判据", "必需观察点", "来源", "设计覆盖用例", "真机状态", "证据/备注", "审核结论", "审核备注"],
        [5, 30, 26, 20, 8, 80, 55, 20, 40, 18, 55, 12, 24],
    )
    for index, item in enumerate(items(matrix, "signaling_scenarios"), 1):
        status, note = LIVE_SIGNALING.get(item["id"], ("未执行", ""))
        ws.append(
            [
                index,
                item["id"],
                SIGNALING_NAMES.get(item["id"], item["id"]),
                "、".join(item.get("protocols") or []),
                _direction_label(item["direction"]),
                _signaling_expected(item),
                _observations_text(item.get("required_observations")),
                "、".join(item.get("source") or []),
                "、".join(signaling_cases.get(item["id"], [])),
                status,
                note,
                "",
                "",
            ]
        )
    _write_rows(ws, [], status_col=10)

    # 07 路由场景
    ws = wb.create_sheet("07_路由场景")
    _prepare_sheet(
        ws,
        ["#", "场景 ID", "名称", "操作", "关键判据", "必需观察点", "来源", "设计覆盖用例", "真机状态", "证据/备注", "审核结论", "审核备注"],
        [5, 30, 24, 16, 80, 40, 20, 45, 18, 40, 12, 24],
    )
    for index, item in enumerate(items(matrix, "routing_scenarios"), 1):
        ws.append(
            [
                index,
                item["id"],
                ROUTING_NAMES.get(item["id"], item["id"]),
                item["operation"],
                _signaling_expected(item),
                _observations_text(item.get("required_observations")),
                "、".join(item.get("source") or []),
                "、".join(routing_cases.get(item["id"], [])),
                "未执行",
                "目前以配置读取与用例设计为主，未做端到端在线信令+CDR 双证据",
                "",
                "",
            ]
        )
    _write_rows(ws, [], status_col=9)

    # 08 SIP 协议互通
    ws = wb.create_sheet("08_SIP协议互通")
    _prepare_sheet(
        ws,
        ["#", "用例 ID", "名称", "类别", "模块", "协议", "优先级", "用例状态", "预期结果", "验证方式", "真机状态", "证据/备注", "审核结论", "审核备注"],
        [5, 14, 38, 16, 12, 8, 8, 10, 70, 20, 16, 55, 12, 24],
    )
    sip_cases = load_json("testcase_template/cases_sip_protocol_interop.json")
    for index, case in enumerate(sip_cases, 1):
        if case["case_id"].startswith("TC-SIP-"):
            category = "SIP 协议一致性"
            status, note = LIVE_SIP.get(case["case_id"], ("未执行", ""))
        else:
            category = "网间互通"
            status, note = "未执行", "需 TGW/IMS/Siphon 对端配合"
        ws.append(
            [
                index,
                case["case_id"],
                case["case_name"],
                category,
                case.get("module", ""),
                case.get("protocol", ""),
                case.get("priority", ""),
                case.get("status", ""),
                case.get("expected_result", ""),
                case.get("verify_method", ""),
                status,
                note,
                "",
                "",
            ]
        )
    _write_rows(ws, [], status_col=11)

    # 09 补充业务增值
    ws = wb.create_sheet("09_补充业务增值")
    _prepare_sheet(
        ws,
        ["#", "用例 ID", "名称", "模块", "优先级", "用例状态", "建议模板/实施方式", "关键验证点", "真机状态", "证据/备注", "审核结论", "审核备注"],
        [5, 14, 34, 12, 8, 10, 30, 75, 16, 30, 12, 24],
    )
    index = 1
    for case in load_json("testcase_template/cases_PBX.json"):
        if case.get("module") not in {"补充业务", "增值功能"}:
            continue
        if case["case_id"] in {"TC-PBXSUP-006", "TC-PBXSUP-007", "TC-PBXSUP-008"}:
            template = "sup.call_forward"
        elif case["case_id"] == "TC-PBXSUP-012":
            template = "待建 sup.three_party"
        elif case["case_id"] == "TC-PBXSUP-016":
            template = "待建 sup.hold"
        else:
            template = "待建/人工"
        ws.append(
            [
                index,
                case["case_id"],
                case["case_name"],
                case.get("module", ""),
                case.get("priority", ""),
                case.get("status", ""),
                template,
                case.get("verify_points", ""),
                "未执行（仅设计/试点）",
                "",
                "",
                "",
            ]
        )
        index += 1
    _write_rows(ws, [], status_col=9)

    # 10 Web 网管
    ws = wb.create_sheet("10_Web网管")
    _prepare_sheet(
        ws,
        ["#", "用例 ID", "名称", "模块", "子功能", "优先级", "用例状态", "验证方式", "关键验证点", "实施方式", "真机状态", "审核结论", "审核备注"],
        [5, 14, 34, 12, 30, 8, 10, 26, 70, 24, 16, 12, 24],
    )
    for index, case in enumerate(load_json("testcase_template/cases_WEB.json"), 1):
        ws.append(
            [
                index,
                case["case_id"],
                case["case_name"],
                case.get("module", ""),
                case.get("sub_function", ""),
                case.get("priority", ""),
                case.get("status", ""),
                case.get("verify_method", ""),
                case.get("verify_points", ""),
                "Web 自动化（需免验证码账号 + lease）",
                "未批量执行",
                "",
                "",
            ]
        )
    _write_rows(ws, [], status_col=11)

    # 11 容量可靠性
    ws = wb.create_sheet("11_容量可靠性")
    _prepare_sheet(
        ws,
        ["#", "用例 ID", "名称", "子功能", "优先级", "关键指标/判据", "已有真机证据", "状态", "审核结论", "审核备注"],
        [5, 14, 32, 28, 8, 70, 45, 12, 12, 24],
    )
    capacity_ids = {
        "TC-PBXAUX-019",
        "TC-PBXAUX-020",
        "TC-PBXAUX-021",
        "TC-PBXAUX-022",
        "TC-PBXAUX-023",
        "TC-PBXAUX-024",
        "TC-PBXAUX-028",
        "TC-PBXAUX-029",
        "TC-PBXAUX-030",
        "TC-PBXAUX-031",
        "TC-PBXAUX-040",
        "TC-PBXAUX-041",
        "TC-PBXAUX-042",
        "TC-PBXTRK-022",
        "TC-PBXMGT-007",
        "TC-PBXMGT-020",
    }
    index = 1
    for case in load_json("testcase_template/cases_PBX.json"):
        if case["case_id"] not in capacity_ids:
            continue
        evidence = ""
        status = "未执行"
        if case["case_id"] in {"TC-PBXTRK-022", "TC-PBXMGT-007", "TC-PBXMGT-020"}:
            evidence = "数字中继 117/120 占用、7 次同抢（2026-11-30）；SIP 并发/单板 96 路未验"
            status = "部分通过"
        ws.append(
            [
                index,
                case["case_id"],
                case["case_name"],
                case.get("sub_function", ""),
                case.get("priority", ""),
                case.get("verify_points", ""),
                evidence,
                status,
                "",
                "",
            ]
        )
        index += 1
    _write_rows(ws, [], status_col=8)

    # 12 场景模板
    ws = wb.create_sheet("12_场景模板")
    _prepare_sheet(
        ws,
        ["#", "模板 ID", "版本", "类别", "显示名", "适用模块", "接口对", "协议", "槽位", "必需判据", "可选判据", "审核结论", "审核备注"],
        [5, 22, 6, 12, 34, 18, 34, 14, 55, 30, 26, 12, 24],
    )
    index = 1
    for template_path in sorted(TEMPLATE_DIR.glob("*.yaml")):
        template = yaml.safe_load(template_path.read_text(encoding="utf-8"))
        applicability = template.get("applicability") or {}
        slots = template.get("slots") or []
        slot_text = "；".join(
            f"{slot.get('name')}({slot.get('kind')}{'*' if slot.get('required') else ''})" for slot in slots
        )
        evidence = template.get("evidence") or {}
        ws.append(
            [
                index,
                template.get("id", ""),
                template.get("version", ""),
                template.get("category", ""),
                template.get("display_name", ""),
                "、".join(applicability.get("modules") or []),
                "；".join(str(pair) for pair in applicability.get("interface_pairs") or []),
                "、".join(applicability.get("protocols") or []),
                slot_text,
                "、".join(evidence.get("required") or []),
                "、".join(evidence.get("optional") or []),
                "",
                "",
            ]
        )
        index += 1
    _write_rows(ws, [])

    # 13 用例映射
    ws = wb.create_sheet("13_用例映射")
    _prepare_sheet(
        ws,
        ["#", "用例库", "用例 ID", "名称", "模块", "优先级", "用例状态", "映射状态", "识别路径", "识别流程", "信令场景", "路由场景", "需拆分", "需复核", "原因", "审核结论", "审核备注"],
        [5, 12, 14, 38, 12, 8, 10, 10, 60, 70, 40, 40, 8, 8, 80, 12, 24],
    )
    index = 1
    for label, rel in CASE_LIBRARIES:
        if label not in OFFICIAL_LIBRARIES:
            continue
        for case in load_json(rel):
            mapping = map_case_simple(matrix, case)
            ws.append(
                [
                    index,
                    label,
                    case["case_id"],
                    case["case_name"],
                    case.get("module", ""),
                    case.get("priority", ""),
                    case.get("status", ""),
                    "已映射" if mapping["family"] != "unknown" else "未映射",
                    "、".join(mapping["paths"]) or "—",
                    "、".join(FLOW_NAMES.get(item, item) for item in mapping["flows"]) or "—",
                    "、".join(mapping["signaling"]) or "—",
                    "、".join(mapping["routing"]) or "—",
                    "是" if mapping["needs_split"] else "否",
                    "是" if mapping["needs_review"] else "否",
                    "；".join(mapping["reasons"]),
                    "",
                    "",
                ]
            )
            index += 1
    _write_rows(ws, [])

    # 14 执行证据
    ws = wb.create_sheet("14_执行证据")
    _prepare_sheet(
        ws,
        ["#", "日期", "范围", "用例", "结果", "证据", "未验证/备注", "审核结论", "审核备注"],
        [5, 12, 32, 42, 42, 70, 55, 12, 24],
    )
    for index, row in enumerate(LIVE_SESSIONS, 1):
        ws.append(
            [
                index,
                row["date"],
                row["scope"],
                row["cases"],
                row["result"],
                row["evidence"],
                row["not_verified"],
                "",
                "",
            ]
        )
    _write_rows(ws, [])

    # 15 待确认清单
    ws = wb.create_sheet("15_待确认清单")
    _prepare_sheet(
        ws,
        ["#", "类别", "对象", "问题/缺口", "建议/影响", "优先级", "审核结论", "审核备注"],
        [5, 14, 52, 90, 60, 8, 12, 24],
    )
    review_rows: list[list[Any]] = []
    for category, target, issue, action in KNOWN_ISSUES:
        review_rows.append([category, target, issue, action, "P0" if "能力" in category or "未执行" in category else "P1"])
    # 未设计单元格
    for cell in cells:
        key = (cell["path"]["id"], cell["flow"]["id"])
        if key in designed:
            continue
        review_rows.append(
            [
                "未设计单元格",
                f"{cell['path']['id']} × {cell['flow']['id']}",
                "该路径×流程暂无官方用例映射",
                "确认是否在验收范围内；若需要则补原子用例",
                "P1" if cell["flow"]["id"].startswith("normal.") else "P2",
            ]
        )
    # 需拆分/复核用例
    for label, rel in CASE_LIBRARIES:
        if label not in OFFICIAL_LIBRARIES:
            continue
        for case in load_json(rel):
            mapping = map_case_simple(matrix, case)
            if not mapping["needs_review"] and not mapping["needs_split"]:
                continue
            review_rows.append(
                [
                    "需拆分/复核",
                    case["case_id"],
                    "；".join(mapping["reasons"]) or "命中多个路径/流程",
                    "按 Excel 05 页拆成原子用例；不要整条执行后报通过",
                    "P0" if mapping["needs_split"] and case.get("status") == "已激活" else "P1",
                ]
            )
    for index, (category, target, issue, action, priority) in enumerate(review_rows, 1):
        ws.append([index, category, target, issue, action, priority, "", ""])
    _write_rows(ws, [])

    # 16 用例拆分：一条用例 × 一个矩阵坐标 = 一行，直接支撑“拆不拆、怎么拆”审核
    ws = wb.create_sheet("16_用例拆分")
    _prepare_sheet(
        ws,
        ["#", "用例库", "用例 ID", "用例名称", "模块", "优先级", "用例状态", "路径 ID", "流程 ID", "原子编号", "流程结果", "拆分标记", "复核原因", "审核结论", "审核备注"],
        [5, 12, 14, 38, 12, 8, 10, 32, 32, 12, 10, 10, 70, 12, 24],
    )
    cell_index = {
        (cell["path"]["id"], cell["flow"]["id"]): f"AT-CALL-{index:03d}"
        for index, cell in enumerate(cells, 1)
    }
    row_index = 1
    for label, rel in CASE_LIBRARIES:
        if label not in OFFICIAL_LIBRARIES:
            continue
        for case in load_json(rel):
            mapping = map_case_simple(matrix, case)
            for cell in mapping["cells"]:
                key = (cell["path_id"], cell["flow_id"])
                ws.append(
                    [
                        row_index,
                        label,
                        case["case_id"],
                        case["case_name"],
                        case.get("module", ""),
                        case.get("priority", ""),
                        case.get("status", ""),
                        cell["path_id"],
                        cell["flow_id"],
                        cell_index.get(key, ""),
                        "接通" if cell.get("flow_id", "").startswith("normal.") else "未接通",
                        "需拆分" if mapping["needs_split"] else "单坐标",
                        "；".join(mapping["reasons"]),
                        "",
                        "",
                    ]
                )
                row_index += 1
    _write_rows(ws, [])

    # 自动筛选覆盖整张表（_prepare_sheet 写入表头时还没有数据行）
    for sheet in wb.worksheets:
        if sheet.max_row > 1:
            sheet.auto_filter.ref = sheet.dimensions

    excel_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(excel_path)


def main() -> int:
    global MATRIX_YAML
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", default=str(MATRIX_YAML), help="matrix.yaml 路径")
    parser.add_argument("--markdown", default=str(DEFAULT_MARKDOWN), help="输出 Markdown 路径")
    parser.add_argument("--excel", default=str(DEFAULT_EXCEL), help="输出 Excel 路径")
    args = parser.parse_args()

    MATRIX_YAML = Path(args.matrix)
    matrix = load_matrix()
    build_markdown(matrix, Path(args.markdown))
    build_excel(matrix, Path(args.excel))
    summary = _status_summary(matrix)
    print(
        json.dumps(
            {
                "markdown": str(args.markdown),
                "excel": str(args.excel),
                "summary": summary,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
