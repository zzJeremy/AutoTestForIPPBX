"""信任度量输入：聚合 verdict JSON（workbench 设计 §3.5/§4.1）。

只读 *.verdict.json，不解析 markdown（G2）。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ASSETS = ROOT / "docs" / "testing" / "sessions" / "assets"


def collect(assets_dir: Path = DEFAULT_ASSETS, since: str | None = None) -> list[dict]:
    out = []
    if not assets_dir.exists():
        return out
    for path in sorted(assets_dir.glob("*.verdict.json")):
        try:
            v = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if since and str(v.get("started_at", ""))[:10] < since:
            continue
        v["_file"] = str(path)
        out.append(v)
    return out


def aggregate(verdicts: list[dict]) -> dict:
    by_verdict: dict[str, int] = {}
    by_gate: dict[str, int] = {}
    blocked: list[dict] = []
    duration = 0.0
    for v in verdicts:
        verdict = v.get("verdict", "unknown")
        by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        gate = v.get("gate", "?")
        by_gate[gate] = by_gate.get(gate, 0) + 1
        duration += float(v.get("duration_s", 0))
        if verdict == "blocked":
            first = (v.get("failures") or [{}])[0]
            blocked.append({"command": v.get("command"), "first_look": first.get("first_look", "")})
    decided = by_verdict.get("pass", 0) + by_verdict.get("fail", 0)
    return {
        "total": len(verdicts),
        "by_verdict": by_verdict,
        "by_gate": by_gate,
        "pass_rate": round(by_verdict.get("pass", 0) / decided, 4) if decided else None,
        "duration_s_total": round(duration, 1),
        "blocked": blocked,
    }
