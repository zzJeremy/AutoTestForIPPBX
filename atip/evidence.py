"""会话证据机器校验（workbench 设计 §4.2/§4.6，缺口 G5）。

把"没有证据不标 PASS"从 prose 变成检查：必填字段、章节、清理段、
证据路径存在性、Git HEAD 可解析、verdict-json 三方对账。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_FIELDS = ["Agent/模型", "时间", "Git", "环境", "目标"]
REQUIRED_SECTIONS = ["## 执行", "## 发现的问题", "## 清理", "## 结论与未覆盖"]
HEAD_RE = re.compile(r"HEAD[：:\s]*([0-9a-f]{7,40})")
VERDICT_REF_RE = re.compile(r"(?:docs/testing/sessions/|assets/)[\w.-]+\.verdict\.json")
EVIDENCE_PATH_RE = re.compile(r"(?:docs/testing/sessions/|assets/)[\w./-]+\.(?:pcap|png|json|jsonl|log|xml|md)")


def _section_body(text: str, header: str) -> str:
    idx = text.find(header)
    if idx < 0:
        return ""
    rest = text[idx + len(header) :]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def check_session_doc(path: Path, root: Path = ROOT) -> tuple[list[str], dict]:
    findings: list[str] = []
    if not path.exists():
        return [f"会话文档不存在：{path}"], {}
    text = path.read_text(encoding="utf-8")

    for field in REQUIRED_FIELDS:
        # 字段名允许带后缀（如模板中的 "时间(Asia/Shanghai)："）
        m = re.search(rf"^-\s*{re.escape(field)}[^：:\n]*[：:]\s*(.*)$", text, re.M)
        if not m:
            findings.append(f"缺必填字段：- {field}：")
        elif not m.group(1).strip():
            findings.append(f"必填字段为空：{field}")

    for section in REQUIRED_SECTIONS:
        if section not in text:
            findings.append(f"缺章节：{section}")

    cleanup = _section_body(text, "## 清理")
    if not re.search(r"\S", re.sub(r"^[-\s]*", "", cleanup, flags=re.M)):
        findings.append("清理段为空（涉真机写操作时必须有清理/恢复记录）")

    head_m = HEAD_RE.search(text)
    doc_head = head_m.group(1) if head_m else None
    if doc_head:
        r = subprocess.run(
            ["git", "cat-file", "-e", f"{doc_head}^{{commit}}"],
            cwd=root,
            capture_output=True,
            timeout=10,
        )
        if r.returncode != 0:
            findings.append(f"Git HEAD {doc_head} 在仓库中不存在（git log 对不上）")
    else:
        findings.append("Git 字段未含可解析的 HEAD hash")

    for ref in VERDICT_REF_RE.findall(text):
        vpath = root / ref if ref.startswith("docs/") else path.parent / ref
        if not vpath.exists():
            findings.append(f"verdict-json 指针失效：{ref}")
            continue
        try:
            verdict = json.loads(vpath.read_text(encoding="utf-8"))
        except Exception as exc:
            findings.append(f"verdict-json 解析失败：{ref}（{exc}）")
            continue
        vhead = (verdict.get("git") or {}).get("head")
        if doc_head and vhead and not (doc_head.startswith(vhead) or vhead.startswith(doc_head)):
            findings.append(f"三方对账失败：文档 HEAD {doc_head} ≠ verdict HEAD {vhead}（{ref}）")

    for ref in EVIDENCE_PATH_RE.findall(text):
        if "*" in ref:
            continue
        epath = root / ref if ref.startswith("docs/") else path.parent / ref
        if not epath.exists():
            findings.append(f"证据路径不存在：{ref}")

    summary = {
        "fields_checked": len(REQUIRED_FIELDS),
        "sections_checked": len(REQUIRED_SECTIONS),
        "head": doc_head,
        "verdict_refs": len(VERDICT_REF_RE.findall(text)),
    }
    return findings, summary
