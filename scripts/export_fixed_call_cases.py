#!/usr/bin/env python3
"""导出固定呼叫场景用例（正常/异常 × 终端组合 × 本局/出入局/汇接）到 Excel。

数据源：app/scenario_matrix/matrix.yaml（唯一真相源）。
每一行 = 一个原子呼叫单元格（路径 × 流程），共 211 行，可直接评审/拆分/执行。

用法：
    ./venv/bin/python scripts/export_fixed_call_cases.py
    ./venv/bin/python scripts/export_fixed_call_cases.py --out /tmp/fixed_call_cases.xlsx
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_scenario_matrix_report as base  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Font  # noqa: E402

from app.scenario_matrix import MATRIX  # noqa: E402

DEFAULT_EXCEL = ROOT / "testcase_template" / "固定呼叫场景用例_20261130.xlsx"

TRUNKS = {"digital_trunk", "sip_trunk", "fxo_trunk", "ims_trunk"}
TRUNK_NAMES = {
    "digital_trunk": "数字中继",
    "sip_trunk": "SIP中继",
    "fxo_trunk": "FXO中继",
    "ims_trunk": "IMS中继",
}

FLOW_STEPS: dict[str, list[str]] = {
    "normal.caller_hangup": [
        "被叫振铃，主叫听回铃音；被叫应答后双方通话 5 秒",
        "主叫挂机",
        "核对信令释放、媒体停止、用户/中继状态恢复、CDR 生成",
    ],
    "normal.callee_hangup": [
        "被叫振铃并应答，双方通话 5 秒",
        "被叫挂机",
        "核对主叫听忙音/释放、资源恢复、CDR 生成",
    ],
    "abnormal.caller_cancel_ringing": [
        "被叫振铃后，主叫在应答前挂机/取消",
        "核对被叫停止振铃；SIP 为 CANCEL/487，PSTN 为对应释放流程",
        "核对无残留会话/电路，CDR 记录未接通",
    ],
    "abnormal.caller_abort_dialing": [
        "主叫摘机后只拨部分号码或久不拨号",
        "等待位间超时或主叫挂机",
        "核对停止接续、信号音/提示音、用户状态与资源恢复",
    ],
    "abnormal.callee_unallocated": [
        "主叫拨未分配/空号号码",
        "核对失败原因值/提示音",
        "核对主叫释放、未占用中继/时隙、CDR 失败原因",
    ],
    "abnormal.callee_busy": [
        "先构造被叫忙（保持一路通话或占用端口）",
        "主叫拨被叫号码",
        "核对忙音/486 或对应 PSTN 原因，电路/会话释放与 CDR",
    ],
    "abnormal.callee_no_answer": [
        "被叫振铃但不应答",
        "等待无应答定时器（默认约 60 秒）超时",
        "核对呼叫释放、主叫提示音、CDR 标记未接听/超时",
    ],
    "abnormal.callee_reject": [
        "被叫振铃后主动拒接（480/603 或对应 PSTN 原因）",
        "核对失败原因值与主叫提示音",
        "核对双方状态、资源恢复与 CDR",
    ],
    "abnormal.callee_dnd": [
        "被叫登记免打扰",
        "主叫拨被叫号码",
        "核对 DND 拒绝/前转策略、提示音、释放与 CDR",
    ],
    "abnormal.callee_unregistered": [
        "被叫终端注销或注册失效",
        "主叫拨被叫号码",
        "核对不可达原因、无假接通、释放与 CDR",
    ],
    "abnormal.callee_absent": [
        "被叫登记缺席服务",
        "主叫拨被叫号码",
        "核对缺席业务策略、提示音/原因值、释放与 CDR",
    ],
    "abnormal.callee_blocked": [
        "封锁被叫用户/端口",
        "主叫拨被叫号码",
        "核对不可达原因与告警；恢复开放后再次呼叫成功",
    ],
    "abnormal.call_restricted": [
        "配置主叫呼出权限/路由权限不足",
        "主叫拨受限号码",
        "核对权限拒绝原因、提示音、不占用中继/时隙、CDR 失败原因",
    ],
}


def _group(path: dict[str, Any]) -> str:
    if path["direction"] == "local":
        if path["caller"] == "fxs" and path["callee"] == "fxs":
            return "本局FXS互拨（板内）" if path.get("scope") == "same_board" else "本局FXS互拨（板间）"
        return "本局呼叫"
    if path["direction"] == "transit":
        return "汇接"
    trunk = path["callee"] if path["direction"] == "outbound" else path["caller"]
    direction = "出局" if path["direction"] == "outbound" else "入局"
    return f"{TRUNK_NAMES.get(trunk, trunk)}{direction}"


def _path_name(matrix: dict[str, Any], path: dict[str, Any]) -> str:
    caller = base._endpoint_label(matrix, path["caller"])
    callee = base._endpoint_label(matrix, path["callee"])
    suffix = ""
    if path.get("scope") == "same_board":
        suffix = "（板内）"
    elif path.get("scope") == "cross_board":
        suffix = "（板间）"
    direction = {"local": "本局", "outbound": "出局", "inbound": "入局", "transit": "汇接"}.get(
        path["direction"], path["direction"]
    )
    return f"{caller}→{callee}{suffix}（{direction}）"


def _precondition(path: dict[str, Any]) -> str:
    endpoints = {path["caller"], path["callee"]}
    parts: list[str] = []
    if "fxs" in endpoints:
        parts.append("FXS 端口已配置，话机接在指定板位并正常摘挂机")
    if "ip" in endpoints:
        parts.append("IP/SIP 终端已注册到设备，号码已分配且空闲")
    if "digital_trunk" in endpoints:
        parts.append("E1 数字中继已与对端局对接，SS7/PRI/中国一号信令正常，CIC/时隙已配置")
    if "sip_trunk" in endpoints:
        parts.append("SIP 中继已与对端互通，注册/认证/路由正常")
    if "fxo_trunk" in endpoints:
        parts.append("FXO 环路中继已连接对端局，线路可用")
    if "ims_trunk" in endpoints:
        parts.append("IMS 中继已注册，S-CSCF 与路由正常")
    parts.append("被测设备运行正常，CDR/告警可查询")
    return "；".join(parts) + "。"


def _steps(path: dict[str, Any], flow_id: str, applicability: str, note: str) -> str:
    if applicability != "适用":
        return f"{applicability}：{note}。\n如评审确认保留，请先补充该方向可执行的步骤与判据。"
    # 入局/汇接的呼叫由对端发起，不能写成“主叫摘机拨号”。
    if path["direction"] == "inbound":
        first = f"对端局通过 {TRUNK_NAMES.get(path['caller'], path['caller'])} 呼入被叫号码"
    elif path["direction"] == "transit":
        first = (
            f"对端局通过 {TRUNK_NAMES.get(path['caller'], path['caller'])} 呼入，"
            f"设备匹配路由后从 {TRUNK_NAMES.get(path['callee'], path['callee'])} 出局"
        )
    elif path["direction"] == "outbound":
        first = "主叫摘机/发起呼叫，拨出局字冠和被叫号码"
    else:
        first = "主叫摘机/发起呼叫，拨被叫号码"
    body = FLOW_STEPS.get(flow_id, [])
    lines = [f"{index}. {text}；" for index, text in enumerate([first, *body], 1)]
    return "\n".join(lines)


def _expected(path: dict[str, Any], flow: dict[str, Any]) -> str:
    tail = {
        "local": "本局接续与释放正常，CDR 生成。",
        "outbound": "出局信令、号码与中继占用正确，CDR 记录出局中继。",
        "inbound": "入局接续正常，CDR 记录入局中继与主被叫号码。",
        "transit": "两侧中继信令与号码映射正确，CDR 记录呼入/呼出中继。",
    }.get(path["direction"], "")
    return f"{flow['expected']}{tail}"


def _applicability(path: dict[str, Any], flow_id: str) -> tuple[str, str]:
    """标记矩阵里语义上不适用/能力不支持的组合，不直接删除行。"""
    trunk_callee = path["callee"] in TRUNKS
    if flow_id == "abnormal.caller_abort_dialing" and path["direction"] in {"inbound", "transit"}:
        return "不适用", "入局/汇接方向没有本端拨号过程，无法观察位间超时/拨号中止"
    if flow_id in {"abnormal.callee_dnd", "abnormal.callee_absent", "abnormal.callee_blocked"} and trunk_callee:
        return "不适用", "DND/缺席/封锁属于本局用户业务，中继被叫没有这些用户属性"
    if flow_id == "abnormal.callee_reject" and path["callee"] == "fxs":
        return "能力缺口", "FXS 话机无主动拒接动作，平台也无被叫 reject 能力"
    return "适用", ""


def build_workbook(matrix: dict[str, Any], out_path: Path) -> dict[str, Any]:
    cells = base.call_cells(matrix)
    cell_cases, _, _ = base.collect_official_mappings(matrix)
    observations = {item["id"]: item["label"] for item in base.items(matrix, "observations")}

    wb = Workbook()
    ws = wb.active
    ws.title = "固定呼叫用例"
    headers = [
        "用例编号",
        "用例名称",
        "场景分组",
        "呼叫类型",
        "呼叫流程",
        "主叫终端",
        "被叫终端",
        "预期接续",
        "前置条件",
        "测试步骤",
        "预期结果",
        "验证点（观察点）",
        "优先级",
        "实施方式",
        "建议模板",
        "关联现有用例",
        "真机状态",
        "适用性",
        "不适用/备注",
        "审核结论",
        "审核备注",
    ]
    base._prepare_sheet(
        ws,
        headers,
        [12, 46, 20, 10, 26, 18, 18, 10, 58, 82, 70, 55, 8, 24, 34, 40, 20, 10, 52, 12, 24],
    )

    groups: Counter[str] = Counter()
    flow_counts: Counter[str] = Counter()
    applicability_counts: Counter[str] = Counter()
    for index, cell in enumerate(cells, 1):
        path = cell["path"]
        flow = cell["flow"]
        key = (path["id"], flow["id"])
        group = _group(path)
        applicability, applicability_note = _applicability(path, flow["id"])
        groups[group] += 1
        flow_counts[base.FLOW_NAMES.get(flow["id"], flow["id"])] += 1
        applicability_counts[applicability] += 1
        template, mode = base._template_suggestion(path["id"])
        status, status_note = base._execution_status(path["id"], flow["id"], key in cell_cases)
        related = "、".join(cell_cases.get(key, [])) or "—"
        observation_text = "、".join(observations.get(item, item) for item in cell["required_observations"])
        ws.append(
            [
                f"FX-CALL-{index:03d}",
                f"{_path_name(matrix, path)}｜{base.FLOW_NAMES.get(flow['id'], flow['id'])}",
                group,
                "正常呼叫" if flow["id"].startswith("normal.") else "异常呼叫",
                base.FLOW_NAMES.get(flow["id"], flow["id"]),
                base._endpoint_label(matrix, path["caller"]),
                base._endpoint_label(matrix, path["callee"]),
                "接通" if flow["outcome"] == "connected" else "未接通",
                _precondition(path),
                _steps(path, flow["id"], applicability, applicability_note),
                _expected(path, flow),
                observation_text,
                base._priority_suggestion(path["id"], flow["id"]),
                mode,
                template,
                related,
                status + (f"（{status_note}）" if status_note else ""),
                applicability,
                applicability_note,
                "",
                "",
            ]
        )
    base._write_rows(ws, [])

    # 说明与统计
    info = wb.create_sheet("说明")
    info.sheet_view.showGridLines = False
    info.column_dimensions["A"].width = 24
    info.column_dimensions["B"].width = 18
    info.column_dimensions["C"].width = 70
    info.append(["固定呼叫场景用例", "", ""])
    info["A1"].font = Font(name="Microsoft YaHei", bold=True, size=16, color="1F4E78")
    info.merge_cells("A1:C1")
    rows = [
        ("生成日期", str(date.today()), ""),
        ("数据源", "app/scenario_matrix/matrix.yaml", "17 条呼叫路径 × 13 个流程，按被叫类型过滤后 211 个原子单元格"),
        ("口径", "一行一个原子单元格", "正常/异常流程与终端组合、本局/出入局/汇接的组合；不是执行结果"),
        ("真机状态", "仅统计有会话证据的单元格", "已真机通过 / 部分通过 / 未执行（仅设计覆盖） / 未覆盖"),
        ("适用性", "适用 / 不适用 / 能力缺口", "“不适用/能力缺口”不删除行，留给评审决定是否保留"),
        ("场景分组统计", "", ""),
    ]
    for row in rows:
        info.append(row)
    info.append(["场景分组", "用例数", "说明"])
    for group, count in groups.most_common():
        info.append([group, count, ""])
    info.append(["", "", ""])
    info.append(["适用性", "用例数", "说明"])
    for status, count in applicability_counts.most_common():
        info.append([status, count, "不适用/能力缺口仅保留供评审，不进入执行"])
    info.append(["", "", ""])
    info.append(["呼叫流程", "用例数", "说明"])
    for flow_name, count in flow_counts.most_common():
        info.append([flow_name, count, ""])
    for row in info.iter_rows(min_row=1, max_row=info.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.font = Font(name="Microsoft YaHei", size=10, bold=cell.row in {1, 7, 7 + len(groups) + 2})
    for row in info.iter_rows(min_row=8, max_row=7 + len(groups)):
        for cell in row:
            cell.font = Font(name="Microsoft YaHei", size=10)
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return {
        "rows": len(cells),
        "groups": dict(groups),
        "flows": dict(flow_counts),
        "applicability": dict(applicability_counts),
        "path": str(out_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_EXCEL), help="输出 Excel 路径")
    args = parser.parse_args()

    MATRIX.load(force=True)
    result = build_workbook(MATRIX.data, Path(args.out))
    print(f"rows={result['rows']} out={result['path']}")
    for group, count in result["groups"].items():
        print(f"  {group}: {count}")
    print("适用性：")
    for status, count in result["applicability"].items():
        print(f"  {status}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
