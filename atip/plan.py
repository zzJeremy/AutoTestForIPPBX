"""Loop 门禁：任务卡（YAML）完整性校验（workbench 设计 §4.7）。

边界声明：gate 查完整性，不查正确性；方向判断归 I2 人工裁决。
查重只做 ID 级匹配（v1 不建语义能力）。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LAYERS = {"L0", "L1", "L2", "L3", "L4", "L5"}
EXPECTS = {"pass", "fail", "blocked", "skip"}
ID_RE = re.compile(r"^(?:[A-Z]+-)+\d+$")
OPEN_STATUSES = {"待修复", "挂起", "开放", "实施中", "阻塞"}


def load_card(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("任务卡必须是 YAML mapping")
    return data


def validate_card(card: dict) -> list[str]:
    """缺字段/格式错 → invalid-input（退出 3），不是 fail。"""
    errors: list[str] = []
    if not card.get("id"):
        errors.append("缺 id")
    req = card.get("requirement")
    if not isinstance(req, list) or not req:
        errors.append("requirement 必须是非空列表（至少一个 F/N/CL 或等价编号）")
    if card.get("layer") not in LAYERS:
        errors.append(f"layer 必须是 {sorted(LAYERS)}")
    scope = card.get("scope")
    if not isinstance(scope, list) or not scope:
        errors.append("scope 必须是非空列表（受影响模块，供圈定回归面）")
    verify = card.get("verify")
    if not isinstance(verify, list) or not verify:
        errors.append("verify 必须是非空列表（atip 命令序列）")
    else:
        for i, step in enumerate(verify):
            if not isinstance(step, dict) or not step.get("cmd"):
                errors.append(f"verify[{i}] 缺 cmd")
            elif step.get("expect") not in EXPECTS:
                errors.append(f"verify[{i}].expect 必须是 {sorted(EXPECTS)}")
    evidence = card.get("evidence")
    if not isinstance(evidence, dict) or not evidence.get("session_doc"):
        errors.append("evidence.session_doc 必填（证据承诺）")
    devices = card.get("live_devices", [])
    if not isinstance(devices, list):
        errors.append("live_devices 必须是列表")
    return errors


def open_bug_ids(root: Path = ROOT) -> set[str]:
    """bug_tracker 中未关闭（待修复/挂起）的 ID。"""
    ids: set[str] = set()
    tracker = root / "docs" / "bug_tracker.md"
    if not tracker.exists():
        return ids
    for line in tracker.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip().replace("*", "") for c in line.split("|")[1:-1]]
        if len(cells) < 3:
            continue
        # 兼容两种表头：旧表「状态 | 严重性 | ID ...」与新表「ID | 严重性 | ... | 状态」
        if not any(cell.startswith(tuple(OPEN_STATUSES)) for cell in cells):
            continue
        for cell in cells:
            if ID_RE.match(cell):
                ids.add(cell)
                break
    return ids


def check_plan(card: dict, root: Path = ROOT) -> tuple[list[str], list[str]]:
    """返回 (blocked_findings, fail_findings)。lease 缺失 → blocked（环境/前置不满足）。"""
    from . import lease

    blocked: list[str] = []
    for device in card.get("live_devices", []):
        active = [i for i in lease.status() if i["device"] == device and not i["expired"]]
        if not active:
            blocked.append(f"任务卡声明真机 {device} 但无活跃预约：atip lease {device} acquire（I3）")
    return blocked, []


def check_prompt(card: dict, root: Path = ROOT) -> tuple[list[str], list[str]]:
    """二级 loop：plan 检查 + ID 级查重（不与未关闭 bug 重复、任务卡 ID 不撞车）。"""
    blocked, fails = check_plan(card, root)
    card_id = card.get("id", "")
    if card_id and (root / "docs" / "tasks" / f"{card_id}.yaml").exists():
        fails.append(f"任务卡 ID 撞车：docs/tasks/{card_id}.yaml 已存在（查重纪律）")
    refs = (card.get("refs") or {}).get("bugs") or []
    open_ids = open_bug_ids(root)
    for bug in refs:
        if bug in open_ids:
            fails.append(f"refs.bugs {bug} 是未关闭条目：重复立项需 I2 人工裁决，不得自动进入执行")
    return blocked, fails
