#!/usr/bin/env python3
"""场景映射表校验、用例映射与覆盖报告 CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.scenario_matrix import MATRIX, build_coverage, map_case  # noqa: E402


def _load_cases(path: str | Path) -> list[Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cases", data.get("test_cases", data))
    if not isinstance(data, list):
        raise ValueError("用例文件必须是数组，或包含 cases/test_cases 数组的对象")
    return data


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _coverage_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 场景矩阵覆盖报告",
        "",
        f"- 矩阵版本：{report['matrix_version']}",
        f"- 矩阵摘要：`{report['matrix_digest'][:12]}`",
        f"- 用例：{summary['cases']}（已映射 {summary['mapped_cases']}，未映射 {summary['unmapped_cases']}，需拆分 {summary['bundled_cases']}）",
        f"- 呼叫单元格：{summary['call_cells_covered']}/{summary['call_cells_expected']}（{summary['call_coverage']:.1%}）",
        f"- 信令场景：{summary['signaling_covered']}/{summary['signaling_expected']}",
        f"- 路由场景：{summary['routing_covered']}/{summary['routing_expected']}",
        "",
        "## 缺失呼叫单元格",
        "",
        "| 路径 | 流程 | 必需观察点 |",
        "|---|---|---|",
    ]
    for item in report["missing_call_cells"]:
        lines.append(
            f"| `{item['path_id']}` | `{item['flow_id']}` | {', '.join(item['required_observations'])} |"
        )
    if not report["missing_call_cells"]:
        lines.append("| — | — | 全覆盖 |")
    lines.extend(["", "## 缺失信令场景", ""])
    lines.extend([f"- `{item}`" for item in report["missing_signaling"]] or ["- 无"])
    lines.extend(["", "## 缺失路由场景", ""])
    lines.extend([f"- `{item}`" for item in report["missing_routing"]] or ["- 无"])
    lines.extend(["", "## 需人工复核/拆分的用例", ""])
    for item in report["mappings"]:
        if item["needs_review"] or item["needs_split"]:
            lines.append(
                f"- `{item['case_id']}`：paths={item['paths']} flows={item['flows']} "
                f"signaling={item['signaling']} routing={item['routing']}；{'；'.join(item['reasons'])}"
            )
    if not any(item["needs_review"] or item["needs_split"] for item in report["mappings"]):
        lines.append("- 无")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="校验矩阵结构与引用")

    map_cmd = sub.add_parser("map", help="把用例映射到矩阵")
    map_cmd.add_argument("--cases", required=True, action="append", help="用例 JSON；可重复传入多个文件")
    map_cmd.add_argument("--out", help="输出文件；缺省写 stdout")

    coverage_cmd = sub.add_parser("coverage", help="生成矩阵覆盖报告")
    coverage_cmd.add_argument("--cases", required=True, action="append", help="用例 JSON；可重复传入多个文件")
    coverage_cmd.add_argument("--format", choices=("json", "markdown"), default="json")
    coverage_cmd.add_argument("--out", help="输出文件；缺省写 stdout")

    export_cmd = sub.add_parser("export", help="导出机器可读矩阵 JSON")
    export_cmd.add_argument("--out", help="输出文件；缺省写 stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        MATRIX.load()
        if args.command == "validate":
            output = _json({"status": "pass", "summary": MATRIX.summary(), "digest": MATRIX.digest()})
        elif args.command == "map":
            cases = [case for path in args.cases for case in _load_cases(path)]
            output = _json({"matrix_version": MATRIX.data["version"], "mappings": [map_case(case) for case in cases]})
        elif args.command == "coverage":
            cases = [case for path in args.cases for case in _load_cases(path)]
            report = build_coverage(cases)
            output = _coverage_markdown(report) if args.format == "markdown" else _json(report)
        elif args.command == "export":
            output = _json(MATRIX.to_dict())
        else:  # pragma: no cover - argparse 已保证
            raise ValueError(f"未知命令: {args.command}")
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "out", None):
        Path(args.out).write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
