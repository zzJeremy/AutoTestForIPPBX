#!/usr/bin/env python3
"""
ocr-sync-findings.py — 将 OCR 审查发现同步到 docs/bug_tracker.md

用法:
  python3 scripts/ocr-sync-findings.py [--session <session-id>] [--dry-run]

功能:
  1. 找到最新的 OCR session（或指定 session）
  2. 解析 synthesis.md 中的 Critical/Important 条目
  3. 去重后写入 docs/bug_tracker.md 的"待修复"区域
  4. 标记 session 已同步

多项目隔离: 从 .ocr/sessions/ 路径向上回溯到项目根目录
"""

import argparse
import re
from datetime import date
from pathlib import Path


def find_project_root(script_path: Path) -> Path:
    """从脚本位置向上回溯到项目根目录（包含 .ocr/ 的目录）"""
    current = script_path.parent.resolve()
    while current != current.parent:
        if (current / ".ocr").is_dir():
            return current
        current = current.parent
    raise RuntimeError("找不到项目根目录（未发现 .ocr/ 目录）")


def find_latest_session(project_root: Path, session_id: str | None = None) -> Path:
    """找到最新的 OCR session 目录"""
    sessions_dir = project_root / ".ocr" / "sessions"
    if not sessions_dir.is_dir():
        raise RuntimeError(f"未找到 OCR sessions 目录: {sessions_dir}")

    if session_id:
        session_dir = sessions_dir / session_id
        if not session_dir.is_dir():
            raise RuntimeError(f"指定的 session 不存在: {session_dir}")
        return session_dir

    # 找最新的（按目录名排序，日期格式保证时间序）
    sessions = sorted(
        [d for d in sessions_dir.iterdir() if d.is_dir()],
        key=lambda d: d.name,
        reverse=True,
    )
    if not sessions:
        raise RuntimeError(f"未找到任何 OCR session: {sessions_dir}")

    return sessions[0]


def find_synthesis(session_dir: Path) -> Path | None:
    """在 session 目录中查找 synthesis.md"""
    # 先找 synthesis.md
    for rounds_dir in sorted((session_dir / "rounds").iterdir()):
        synthesis = rounds_dir / "reviews" / "synthesis.md"
        if synthesis.is_file():
            return synthesis

    # 没有 synthesis.md 则合并所有 review 文件
    reviews = []
    for rounds_dir in sorted((session_dir / "rounds").iterdir()):
        reviews_dir = rounds_dir / "reviews"
        if reviews_dir.is_dir():
            reviews.extend(sorted(reviews_dir.glob("*.md")))
    return reviews[0] if reviews else None


def parse_findings(synthesis_path: Path) -> list[dict]:
    """解析 synthesis.md 中的 Critical/Important 条目"""
    content = synthesis_path.read_text(encoding="utf-8")
    findings = []

    # 匹配表格行: | C1 | **Issue** — description | `file:line` | Reviewer |
    # 使用 [^|]* 匹配单元格内容，允许转义的管道符 \|
    table_pattern = re.compile(
        r"^\|\s*([CI]\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|$",
        re.MULTILINE,
    )

    in_critical = False
    in_important = False

    for line in content.split("\n"):
        # 检测区域标题
        if "## Critical Issues" in line:
            in_critical = True
            in_important = False
        elif "## Important Issues" in line:
            in_critical = False
            in_important = True
        elif line.startswith("## ") and ("Suggestion" in line or "Priority" in line):
            in_critical = False
            in_important = False

        if not (in_critical or in_important):
            continue

        # 预处理: 将转义的管道符 \| 替换为占位符，避免误分割列
        safe_line = line.replace("\\|", "\x00")
        m = table_pattern.match(safe_line)
        if not m:
            continue

        issue_id = m.group(1)
        description = m.group(2).strip().replace("\x00", "|")
        location = m.group(3).strip().replace("\x00", "|")
        reviewer = m.group(4).strip().replace("\x00", "|")

        # 清理 markdown 格式
        description = re.sub(r"\*\*(.*?)\*\*", r"\1", description)
        # 清理 location 中的反引号
        location = location.strip("`")

        severity = "High" if in_critical else "Medium"
        findings.append(
            {
                "id": issue_id,
                "severity": severity,
                "description": description,
                "location": location,
                "reviewer": reviewer,
                "source": "OCR",
            }
        )

    return findings


def read_existing_ids(bug_tracker: Path) -> set[str]:
    """读取 bug_tracker.md 中已有的 OCR 条目 ID"""
    if not bug_tracker.is_file():
        return set()

    content = bug_tracker.read_text(encoding="utf-8")
    # 匹配 OCR-xxx 标记
    return set(re.findall(r"OCR-[CI]\d+", content))


def detect_table_columns(content: str) -> str | None:
    """检测'待修复'区域表格的列结构，返回表头行"""
    in_pending = False
    for line in content.split("\n"):
        if "## 待修复" in line:
            in_pending = True
            continue
        if in_pending and line.startswith("## "):
            break
        if in_pending and line.strip().startswith("|") and "严重性" in line:
            return line.strip()
    return None


def infer_category(description: str) -> str:
    """根据描述推断分类前缀（使用单词前缀匹配避免误判）"""
    import re
    desc_lower = description.lower()
    # 使用 \b...\w* 匹配单词前缀，避免 "build" 中的 "ui" 误匹配
    def has_word(*keywords: str) -> bool:
        return any(re.search(rf'\b{re.escape(kw)}\w*', desc_lower) for kw in keywords)

    if has_word("inject", "auth", "password", "secret", "cors", "xss", "csrf", "vulnerab", "sanitiz"):
        return "SEC"
    if has_word("performance", "slow", "memory", "leak", "latency") or "n+1" in desc_lower:
        return "PERF"
    if has_word("test", "coverage", "assert", "mock", "spec"):
        return "TEST"
    if has_word("display", "render", "style", "css", "layout", "button", "modal", "dialog"):
        return "UI"
    if has_word("doc", "readme", "comment", "document"):
        return "DOC"
    if has_word("refactor", "duplicate", "complexity", "debt", "legacy", "tech-debt"):
        return "DEBT"
    if has_word("build", "deploy", "ci", "cd", "docker", "infra", "pipeline"):
        return "INFRA"
    return "FUNC"


def format_finding(finding: dict, today: str, columns: str | None = None) -> str:
    """格式化为 bug_tracker.md 表格行，匹配目标表格的列结构"""
    category = infer_category(finding["description"])
    # 新 schema: | 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方案概要 | 日期 |
    return (
        f"| 待修复 | **{finding['severity']}** | "
        f"OCR-{finding['id']} | {category} | "
        f"{finding['description']} | "
        f"`{finding['location']}` | OCR 自动同步 | {today} |"
    )


def sync_to_bug_tracker(
    project_root: Path, findings: list[dict], dry_run: bool = False
) -> int:
    """将发现同步到 docs/bug_tracker.md，返回新增条数"""
    bug_tracker = project_root / "docs" / "bug_tracker.md"
    if not bug_tracker.is_file():
        raise RuntimeError(f"未找到 {bug_tracker}")

    content = bug_tracker.read_text(encoding="utf-8")
    existing_ids = read_existing_ids(bug_tracker)

    # 过滤已存在的
    new_findings = [f for f in findings if f"OCR-{f['id']}" not in existing_ids]
    if not new_findings:
        print(f"[OK] 所有 {len(findings)} 条发现已存在于 bug_tracker.md，无新增")
        return 0

    today = date.today().isoformat()
    columns = detect_table_columns(content)
    new_lines = [format_finding(f, today, columns) for f in new_findings]
    new_block = "\n".join(new_lines)

    if dry_run:
        print(f"[DRY-RUN] 将新增 {len(new_findings)} 条到 bug_tracker.md:")
        for line in new_lines:
            print(f"  {line}")
        return len(new_findings)

    # 找到"待修复"区域的表格末尾，插入新行
    lines = content.split("\n")
    insert_idx = None
    in_pending = False

    for i, line in enumerate(lines):
        if "## 待修复" in line:
            in_pending = True
            continue
        if in_pending and line.startswith("## "):
            insert_idx = i
            break

    if insert_idx is None:
        # 没找到下一个 section，在文件末尾追加
        lines.append("")
        lines.append(new_block)
    else:
        # 在 section 标题前插入
        # 往回跳过空行
        while insert_idx > 0 and lines[insert_idx - 1].strip() == "":
            insert_idx -= 1
        insert_idx += 1
        lines.insert(insert_idx, new_block)

    # 更新 last_updated
    updated = "\n".join(lines)
    updated = re.sub(
        r"last_updated: \d{4}-\d{2}-\d{2}",
        f"last_updated: {today}",
        updated,
        count=1,
    )

    bug_tracker.write_text(updated, encoding="utf-8")
    print(f"[OK] 新增 {len(new_findings)} 条 OCR 发现到 {bug_tracker}")
    for f in new_findings:
        print(f"  + OCR-{f['id']}: {f['description'][:60]}...")

    return len(new_findings)


def mark_session_synced(session_dir: Path):
    """标记 session 已同步"""
    marker = session_dir / ".synced"
    marker.write_text(date.today().isoformat(), encoding="utf-8")


def is_session_synced(session_dir: Path) -> bool:
    """检查 session 是否已同步"""
    return (session_dir / ".synced").is_file()


def main():
    parser = argparse.ArgumentParser(description="OCR 审查发现同步到 bug_tracker.md")
    parser.add_argument("--session", help="指定 OCR session ID（默认使用最新的）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不实际写入")
    parser.add_argument("--force", action="store_true", help="忽略已同步标记，强制重新同步")
    args = parser.parse_args()

    # 定位项目根目录
    script_path = Path(__file__).resolve()
    project_root = find_project_root(script_path)
    print(f"[INFO] 项目根目录: {project_root}")

    # 找 OCR session
    session_dir = find_latest_session(project_root, args.session)
    print(f"[INFO] OCR session: {session_dir.name}")

    # 检查是否已同步
    if is_session_synced(session_dir) and not args.force:
        print(f"[OK] session {session_dir.name} 已同步，跳过（使用 --force 强制重新同步）")
        return

    # 找 synthesis.md
    synthesis = find_synthesis(session_dir)
    if synthesis is None:
        print("[WARN] 未找到 synthesis.md 或 review 文件，跳过")
        return
    print(f"[INFO] 解析: {synthesis.relative_to(project_root)}")

    # 解析发现
    findings = parse_findings(synthesis)
    print(f"[INFO] 解析到 {len(findings)} 条发现 (Critical + Important)")

    if not findings:
        print("[WARN] 未解析到任何发现，跳过")
        return

    # 同步到 bug_tracker.md
    added = sync_to_bug_tracker(project_root, findings, args.dry_run)

    # 标记已同步
    if not args.dry_run and added >= 0:
        mark_session_synced(session_dir)
        print(f"[OK] session {session_dir.name} 已标记为已同步")

    print(f"[DONE] 完成，新增 {added} 条")


if __name__ == "__main__":
    main()
