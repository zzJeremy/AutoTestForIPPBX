"""文档回写：docs/bug_tracker.md 的 Loop 表、docs/handoff/CURRENT.md 追加块。"""

from __future__ import annotations

import re
from pathlib import Path

from loopctl.core import atomic_write_text, fmt_cst

LOOP_SECTION = "## 7. Loop 实测问题（DSH 外环）"
LOOP_SECTION_INTRO = (
    "> 由 `scripts/loop` 自动维护：DSH 外环实测问题 → opencode 修复 → 门禁/部署 → DSH 复测；"
    "状态只由 loopctl 写（人工可用 `scripts/loop close/retry`）。"
)
BUG_TABLE_HEADER = (
    "| ID | 严重性 | 类别 | 问题与影响 | 位置 | 状态 / 处置 |\n"
    "|----|--------|------|-----------|------|-------------|"
)


def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def update_bug_tracker(
    root: Path,
    loop_id: str,
    *,
    severity: str,
    category: str,
    title: str,
    page: str,
    status_text: str,
    location: str = "—",
) -> None:
    path = root / "docs" / "bug_tracker.md"
    text = path.read_text(encoding="utf-8")
    row = (
        f"| {loop_id} | {_cell(severity)} | {_cell(category)} | "
        f"{_cell(title)}；页面：{_cell(page)} | {_cell(location)} | {_cell(status_text)} |"
    )
    if LOOP_SECTION not in text:
        text = text.rstrip() + (
            f"\n\n---\n\n{LOOP_SECTION}\n\n{LOOP_SECTION_INTRO}\n\n{BUG_TABLE_HEADER}\n{row}\n"
        )
    else:
        lines = text.splitlines()
        sec_idx = next(i for i, ln in enumerate(lines) if ln.strip() == LOOP_SECTION)
        pat = re.compile(r"^\|\s*" + re.escape(loop_id) + r"\s*\|")
        replaced = False
        for i in range(sec_idx + 1, len(lines)):
            if pat.match(lines[i]):
                lines[i] = row
                replaced = True
                break
        if not replaced:
            header_first = BUG_TABLE_HEADER.splitlines()[0].strip()
            header_idx = next(
                (i for i in range(sec_idx + 1, len(lines)) if lines[i].strip() == header_first), None
            )
            if header_idx is None:
                lines.append(row)
            else:
                last_row = header_idx
                i = header_idx + 1
                while i < len(lines):
                    ln = lines[i].strip()
                    if ln.startswith("|"):
                        last_row = i
                    elif ln:
                        break
                    i += 1
                lines.insert(last_row + 1, row)
        text = "\n".join(lines) + "\n"
    head, sep, tail = text.partition(LOOP_SECTION)
    if sep:
        # 表格行之间不允许空行（否则 Markdown 表在首行后断开）；只压缩“行后空行+下一行仍是表格行”的场景
        tail = re.sub(r"(\|[^\n]*)\n\n+(?=\|)", r"\1\n", tail)
        text = head + sep + tail
    today = fmt_cst()[:10]
    text = re.sub(r"^last_updated:\s*\S+", f"last_updated: {today}", text, count=1, flags=re.M)
    atomic_write_text(path, text)


def prepend_current(root: Path, block: str) -> None:
    path = root / "docs" / "handoff" / "CURRENT.md"
    text = path.read_text(encoding="utf-8")
    if text.startswith("# "):
        idx = text.find("\n")
        header, rest = text[: idx + 1], text[idx + 1 :].lstrip("\n")
        new = header + "\n" + block.strip() + "\n\n---\n\n" + rest
    else:
        new = block.strip() + "\n\n---\n\n" + text
    atomic_write_text(path, new)


def loop_current_block(
    *,
    title: str,
    loop_id: str,
    round_id: str,
    local_id: str,
    page: str,
    fix_commit: str,
    release_git: str,
    dist_sha256: str,
    gates_text: str,
    evidence_doc: str,
    verdict_files: list[str],
    phase: str,
    extra: str = "",
) -> str:
    """CURRENT.md 追加块（phase=待复测/closed/reopened）。"""
    verdicts = "、".join(f"{name}" for name in verdict_files) or "—"
    return (
        f"## {fmt_cst()} Loop 修复：{loop_id}（{title}）\n\n"
        f"- 来源：DSH 实测轮次 `{round_id}` / 问题 `{local_id}`；页面：{page}\n"
        f"- 修复提交：`{fix_commit}`；部署：web 组件（release `{release_git}`，dist sha256 `{dist_sha256}`）；"
        "未重启服务、未触真机/lease、未使用 `.66`。\n"
        f"- 门禁：{gates_text}。\n"
        f"- 证据：[{evidence_doc}]({evidence_doc})；verdict：{verdicts}。\n"
        f"- 状态：{phase}（outbox/receipts/{loop_id}.json）。{extra}\n"
    )


def retest_current_block(
    *,
    loop_id: str,
    round_id: str,
    result: str,
    release_git: str,
    actual: str,
    phase: str,
) -> str:
    return (
        f"## {fmt_cst()} Loop 复测：{loop_id}（{result}）\n\n"
        f"- 来源：DSH 实测轮次 `{round_id}`；被测 release `{release_git}`；未触真机/lease。\n"
        f"- 实际：{_cell(actual)[:600]}\n"
        f"- 状态：{phase}（outbox/receipts/{loop_id}.json）。\n"
    )
