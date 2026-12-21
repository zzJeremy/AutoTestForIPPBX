#!/usr/bin/env python3
"""双轨收敛迁移：旧 steps JSON → test_steps 编号文本。

背景：TestCase 同时维护 test_steps（编号文本，主轨道）与 steps（旧 JSON 步骤列表，
兼容保留）。step_resolver.resolve_steps() 在 test_steps 为空时回退返回 steps JSON。
本脚本把 steps-only 的存量行转换为 test_steps 编号文本，使回退轨道可安全退役。

转换规则（文本按 app.services.step_parser 可解析的编号文本生成）：
- 优先使用每步 description → "i.<description>" 换行拼接；
- description 缺失时按 plugin/action/params 反查生成近似文本（映射表 _PARAM_TEXT_MAP，
  文案已核对可被 StepParser 重新解析为同一动作，如 "呼叫633001"→call、"等待5秒"→wait）；
- 映射不上的步骤生成 "i.[TODO 无法自动转换 plugin=<p> action=<a>]" 并计入 lossy；
  TODO 行中的 plugin/action 值转成全角字符，避免英文关键词（ssh/web 等）被
  StepParser 误识别成真实动作（否则 lossy 行可能在执行时触发设备副作用）；
- {"format":"structured-v1"} 标记的 steps 为结构化编排数据，非旧格式，跳过不迁移。

只处理 steps 非空且 test_steps 为空的行（幂等：迁移后 test_steps 非空，不再命中）。
默认 dry-run（只打印预览与统计），--apply 才写库；--apply 前强制先备份到
/tmp/opencode/steps_backup_<ts>.json，写库按行事务，结束打印 before/after 计数核对。

模式：
- 默认 DB 模式：从 app.config.get_settings().database_url 读平台开发库（异步驱动
  自动切换为同步驱动，绝不打印 URL）；
- --file <json 文件>：处理本地用例 JSON 文件（列表或 {"cases": [...]}），默认只
  预览；--apply 需配合 --output <路径>，生成迁移后的副本（绝不改写输入文件）。

退出码：0 成功 / 1 失败（含 lossy 中止）/ 3 用法或环境错误。
用法：
    venv/bin/python scripts/migrate_steps_json_to_text.py            # DB dry-run
    venv/bin/python scripts/migrate_steps_json_to_text.py --apply    # 备份后写库
    venv/bin/python scripts/migrate_steps_json_to_text.py --file cases.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from _scriptlib import to_sync_url as _shared_to_sync_url  # noqa: E402

STRUCTURED_V1_FORMAT = "structured-v1"
BACKUP_DIR = Path("/tmp/opencode")

# ------------------------------------------------------------------
# 纯转换函数（可独立测试，不连 DB、不读配置）
# ------------------------------------------------------------------


@dataclass
class ConversionOutcome:
    """一次 steps → test_steps 转换的结果。"""

    text: str | None  # 生成的编号文本；None 表示跳过
    skip_reason: str | None = None  # text 为 None 时的原因（empty/structured-v1/unrecognized）
    total_steps: int = 0  # steps 列表长度
    lossy_count: int = 0  # 生成 TODO 行的数量
    lossy_details: list[str] = field(default_factory=list)  # 各 TODO 行的定位信息（ASCII 可读）


def _uri_user(to_uri: Any) -> str:
    """从 sip:user@host 形式的 to_uri 提取用户部分（号码）。"""
    if not to_uri:
        return ""
    match = re.match(r"\s*(?:sip|sips|tel):([^@;\s]+)@", str(to_uri), re.IGNORECASE)
    return match.group(1) if match else ""


def _callee_number(params: dict) -> str:
    """call 步骤的被叫号码：callee 优先，其次 to_uri 用户部分/其他别名。"""
    return (
        str(params.get("callee") or "")
        or _uri_user(params.get("to_uri"))
        or str(params.get("callee_number") or "")
        or str(params.get("to_extension") or "")
    )


def _text_call(params: dict) -> str | None:
    """SipTerminal.call → "主叫(633000)呼叫633001" / "呼叫633001"。"""
    callee = _callee_number(params)
    if not callee:
        return None
    from_ua = str(params.get("from_ua") or "")
    prefix = f"主叫({from_ua})" if from_ua else ""
    return f"{prefix}呼叫{callee}"


def _text_answer(params: dict) -> str | None:
    """SipTerminal.answer → "被叫应答"；显式 ua_id 追加括号（解析为 ua_id）。"""
    text = "被叫应答"
    ua_id = str(params.get("ua_id") or "")
    if ua_id:
        text += f"({ua_id})"
    return text


def _text_hangup(params: dict) -> str | None:
    """SipTerminal.hangup/disconnect → "挂机"；显式 ua_id 追加括号。"""
    text = "挂机"
    ua_id = str(params.get("ua_id") or "")
    if ua_id:
        text += f"({ua_id})"
    return text


def _text_cancel(params: dict) -> str | None:  # noqa: ARG001 保持签名一致
    """SipTerminal.cancel（取消未决呼叫）→ "取消"。"""
    return "取消"


def _text_off_hook(params: dict) -> str | None:  # noqa: ARG001
    """off_hook（摘机等待后续拨号）→ "主叫摘机"。"""
    return "主叫摘机"


def _text_wait(params: dict) -> str | None:
    """builtin.wait → "等待N秒"（时长缺失时无法保真，返回 None 计 lossy）。"""
    duration = params.get("duration") or params.get("seconds")
    if isinstance(duration, (int, float)) and duration > 0:
        return f"等待{int(duration)}秒"
    return None


def _text_register(params: dict) -> str | None:
    """SipTerminal.register → "注册分机<extension>"（"分机"保证号码可被 StepParser 提取）。"""
    extension = params.get("extension") or params.get("number") or params.get("ua_id")
    if not extension:
        return None
    return f"注册分机{extension}"


def _text_dtmf(params: dict) -> str | None:
    """DTMF/功能码步骤 → "拨<code>"；显式 ua_id 追加括号。"""
    digits = params.get("digits") or params.get("dtmf") or params.get("code")
    if not digits:
        return None
    text = f"拨{digits}"
    ua_id = str(params.get("ua_id") or "")
    if ua_id:
        text += f"({ua_id})"
    return text


def _text_transfer(params: dict) -> str | None:
    """SipTerminal.transfer → "转接(<ua_id>)至<target>"；缺 target 计 lossy。"""
    target = params.get("target") or params.get("target_number")
    if not target:
        return None
    ua_id = str(params.get("ua_id") or "")
    prefix = f"({ua_id})" if ua_id else ""
    return f"转接{prefix}至{target}"


def _text_ssh(params: dict) -> str | None:
    """SshPlugin.execute → "SSH: <command>"（StepParser 以 "SSH: 命令" 提取 command）。"""
    command = params.get("command") or params.get("cmd")
    if not command:
        return None
    return f"SSH: {command}"


def _text_web_navigate(params: dict) -> str | None:
    """WebPage.navigate → "打开页面 <url>"（解析为 web 动作并自动提取 url）。"""
    url = params.get("url")
    if not url:
        return None
    return f"打开页面 {url}"


# (plugin, action) → 文本生成器；返回 None 表示参数不足、无法保真转换（计 lossy）
# 注意：StepParser 对 取消前转/登记前转/unregister/hold 等动作没有可解析的文本
# 形态（动作模式被更早的关键词截胡），这些动作一律走 TODO lossy，不做近似转换。
_PARAM_TEXT_MAP: dict[tuple[str, str], Callable[[dict], str | None]] = {
    ("SipTerminal", "call"): _text_call,
    ("SipTerminal", "answer"): _text_answer,
    ("SipTerminal", "hangup"): _text_hangup,
    ("SipTerminal", "disconnect"): _text_hangup,
    ("SipTerminal", "cancel"): _text_cancel,
    ("SipTerminal", "register"): _text_register,
    ("SipTerminal", "dtmf"): _text_dtmf,
    ("SipTerminal", "send_feature_code"): _text_dtmf,
    ("SipTerminal", "off_hook"): _text_off_hook,
    ("builtin", "off_hook"): _text_off_hook,
    ("builtin", "wait"): _text_wait,
    ("SshPlugin", "execute"): _text_ssh,
    ("WebPage", "navigate"): _text_web_navigate,
    ("SipTerminal", "transfer"): _text_transfer,
}

def _step_text_from_params(plugin: Any, action: Any, params: dict) -> str | None:
    """按 plugin/action/params 反查生成近似步骤文本；映射不上返回 None。"""
    builder = _PARAM_TEXT_MAP.get((str(plugin or ""), str(action or "")))
    if builder is None:
        return None
    try:
        return builder(params or {})
    except Exception:  # noqa: BLE001 转换器对脏数据保持健壮
        return None


def _is_structured_v1(value: Any) -> bool:
    """识别结构化编排标记数据（非旧格式，跳过不迁移）。"""
    return isinstance(value, dict) and str(value.get("format", "")) == STRUCTURED_V1_FORMAT


def _fullwidth(value: Any) -> str:
    """ASCII 字母数字转全角，防止 TODO 行中的英文关键词被 StepParser 误识别。"""
    table = {
        code: ord("！") + code - ord("!")
        for code in range(ord("!"), ord("~") + 1)
    }
    return str(value).translate(table)


def _todo_line(index: int, plugin: Any, action: Any) -> str:
    """生成 lossy TODO 行。plugin/action 用全角防 StepParser 误识别；细节走 lossy_details。"""
    return f"{index}.[TODO 无法自动转换 plugin={_fullwidth(plugin)} action={_fullwidth(action)}]"


def convert_steps_json(steps: Any) -> ConversionOutcome:
    """旧 steps JSON → 编号文本。

    - structured-v1 标记 / 空值 / 非列表形态 → text=None（skip_reason 说明）；
    - 列表逐步转换：description 优先，缺失时按 plugin/action/params 反查，
      都不行则生成 "[TODO 无法自动转换 ...]" 行并计入 lossy。
    """
    if steps is None or steps == [] or steps == {}:
        return ConversionOutcome(text=None, skip_reason="empty")
    if isinstance(steps, str) and not steps.strip():
        return ConversionOutcome(text=None, skip_reason="empty")
    if _is_structured_v1(steps):
        return ConversionOutcome(text=None, skip_reason=STRUCTURED_V1_FORMAT)
    if not isinstance(steps, list):
        return ConversionOutcome(text=None, skip_reason="unrecognized")

    lines: list[str] = []
    lossy_count = 0
    lossy_details: list[str] = []
    for i, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            lines.append(_todo_line(i, "<non-dict>", "<non-dict>"))
            lossy_count += 1
            lossy_details.append(f"第{i}步: 非字典元素")
            continue
        if _is_structured_v1(step):
            # 单步出现 structured-v1 标记视为结构化数据混入，同样跳过该行不猜
            lines.append(_todo_line(i, "<structured-v1>", "<structured-v1>"))
            lossy_count += 1
            lossy_details.append(f"第{i}步: 单步 structured-v1 标记")
            continue
        description = str(step.get("description") or step.get("desc") or "").strip()
        if description:
            lines.append(f"{i}.{description}")
            continue
        generated = _step_text_from_params(
            step.get("plugin"), step.get("action"), step.get("params") or {}
        )
        if generated:
            lines.append(f"{i}.{generated}")
            continue
        plugin = str(step.get("plugin") or "<missing>")
        action = str(step.get("action") or "<missing>")
        lines.append(_todo_line(i, plugin, action))
        lossy_count += 1
        lossy_details.append(f"第{i}步 plugin={plugin} action={action}")

    return ConversionOutcome(
        text="\n".join(lines),
        skip_reason=None,
        total_steps=len(steps),
        lossy_count=lossy_count,
        lossy_details=lossy_details,
    )


def steps_nonempty(steps: Any) -> bool:
    """steps 是否非空（旧 JSON 轨道有数据）。"""
    if isinstance(steps, (list, dict)):
        return len(steps) > 0
    if isinstance(steps, str):
        return bool(steps.strip())
    return steps is not None


def test_steps_empty(test_steps: Any) -> bool:
    """test_steps 是否为空（主轨道缺数据，真正依赖回退的判定条件）。"""
    return not (isinstance(test_steps, str) and test_steps.strip())


def needs_migration(steps: Any, test_steps: Any) -> bool:
    """行级判定：steps 非空且 test_steps 为空（幂等迁移的目标行）。

    structured-v1 标记数据是结构化编排轨道（另一 agent 写入），不属于旧 JSON
    格式，永远不算迁移候选。
    """
    if _is_structured_v1(steps):
        return False
    return steps_nonempty(steps) and test_steps_empty(test_steps)


def normalize_case_list(data: Any) -> list[dict]:
    """把 JSON 文件内容规整为用例字典列表（支持列表或 {"cases": [...]}）。"""
    if isinstance(data, dict):
        for key in ("cases", "items", "data"):
            if isinstance(data.get(key), list):
                return [c for c in data[key] if isinstance(c, dict)]
        return [data] if data else []
    if isinstance(data, list):
        return [c for c in data if isinstance(c, dict)]
    return []


# ------------------------------------------------------------------
# CLI（DB / 文件两种模式）
# ------------------------------------------------------------------


def _print_outcome(case_id: str, outcome: ConversionOutcome, preview_limit: int = 12) -> None:
    """打印单个用例的转换预览。"""
    if outcome.text is None:
        print(f"  SKIP {case_id}: {outcome.skip_reason}")
        return
    status = "LOSSY" if outcome.lossy_count else "OK   "
    line_count = len(outcome.text.splitlines())
    print(f"  {status} {case_id}: {outcome.total_steps} 步, lossy={outcome.lossy_count}")
    for line in outcome.text.splitlines()[:preview_limit]:
        print(f"      {line}")
    if line_count > preview_limit:
        print(f"      ... 共 {line_count} 行")
    for detail in outcome.lossy_details:
        print(f"      [lossy] {detail}")


def _summarize(outcomes: list[tuple[str, ConversionOutcome]]) -> dict:
    """汇总一批转换结果的统计。"""
    migrated = [o for _, o in outcomes if o.text is not None]
    lossy = sum(o.lossy_count for o in migrated)
    return {
        "candidates": len(outcomes),
        "migratable": len(migrated),
        "lossy_total": lossy,
        "skipped": len(outcomes) - len(migrated),
    }


def run_file_mode(args: argparse.Namespace) -> int:
    """--file 模式：处理本地 JSON 文件，绝不改写输入文件。"""
    src = Path(args.file)
    if not src.is_file():
        print(f"ERROR: 文件不存在: {src}", file=sys.stderr)
        return 3
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"ERROR: 读取/解析失败: {e}", file=sys.stderr)
        return 3

    cases = normalize_case_list(data)
    outcomes: list[tuple[str, ConversionOutcome]] = []
    changed: dict[str, ConversionOutcome] = {}
    for case in cases:
        case_id = str(case.get("case_id") or case.get("id") or f"<index {len(outcomes)}>")
        if not needs_migration(case.get("steps"), case.get("test_steps")):
            continue
        outcome = convert_steps_json(case.get("steps"))
        outcomes.append((case_id, outcome))
        if outcome.text is not None:
            changed[case_id] = outcome

    print(f"FILE {src}: 共 {len(cases)} 条用例")
    print(f"  steps-only 候选（steps 非空且 test_steps 为空）: {len(outcomes)}")
    for case_id, outcome in outcomes:
        _print_outcome(case_id, outcome)
    stats = _summarize(outcomes)
    print(f"  汇总: {stats}")

    if args.apply:
        if not args.output:
            print(
                "ERROR: --apply 需要配合 --output <路径>（生成迁移副本，不改输入文件）",
                file=sys.stderr,
            )
            return 3
        if stats["lossy_total"] > 0 and not args.force_lossy:
            print(
                f"ABORT: 存在 lossy={stats['lossy_total']} 的 TODO 行；"
                "请人工核对后加 --force-lossy 再写文件",
                file=sys.stderr,
            )
            return 1
        for case in cases:
            case_id = str(case.get("case_id") or case.get("id") or "")
            outcome = changed.get(case_id)
            if outcome:
                case["test_steps"] = outcome.text
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"APPLY: 已写入迁移副本 {out}（{len(changed)} 条改动；输入文件未动）")
    else:
        print("DRY-RUN（加 --apply 且配合 --output 才会写迁移副本）")
    return 0


def _to_sync_url(url: str) -> str:
    """把异步驱动 URL 换成同步驱动（迁移脚本用同步事务更简单）。不打印原 URL。"""
    return _shared_to_sync_url(url, postgres_driver="psycopg")


def run_db_mode(args: argparse.Namespace) -> int:
    """默认 DB 模式：读平台开发库（settings 自取），dry-run 或备份后 --apply。"""
    # 脚本方式运行时 sys.path[0] 是 scripts/，需补项目根才能 import app
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from sqlalchemy import create_engine, text

        from app.config import get_settings
    except ImportError as e:
        print(f"ERROR: 缺少依赖（需在项目 venv 运行）: {e}", file=sys.stderr)
        return 3

    settings = get_settings()
    if not settings.database_url:
        print("ERROR: database_url 未配置（检查 /etc/sysconfig/ippbx-test）", file=sys.stderr)
        return 3

    engine = create_engine(_to_sync_url(settings.database_url))
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id, case_id, steps, test_steps FROM test_cases ORDER BY id")
            ).all()
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: 只读查询失败: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    candidates = [(r.id, r.case_id, r.steps, r.test_steps) for r in rows
                  if needs_migration(r.steps, r.test_steps)]
    skipped_structured = sum(1 for r in rows if _is_structured_v1(r.steps))
    outcomes: list[tuple[str, ConversionOutcome]] = []
    lossy_total = 0
    for _, case_id, steps, _ in candidates:
        outcome = convert_steps_json(steps)
        outcomes.append((case_id, outcome))
        if outcome.text is not None:
            lossy_total += outcome.lossy_count

    print(f"DB: test_cases 总数 {len(rows)}")
    print(f"  steps 非空: {sum(1 for r in rows if steps_nonempty(r.steps))}")
    print(f"  structured-v1（跳过不迁移）: {skipped_structured}")
    print(f"  steps-only 候选（steps 非空且 test_steps 为空）: {len(candidates)}")
    for case_id, outcome in outcomes:
        _print_outcome(case_id, outcome)
    print(f"  汇总: {_summarize(outcomes)}")

    if not candidates:
        print("DRY-RUN: 无需迁移的行（幂等：重复执行无二次改动）")
        return 0

    if not args.apply:
        print("DRY-RUN（加 --apply 才写库；--apply 前会先备份到 /tmp/opencode/）")
        return 0

    if lossy_total > 0 and not args.force_lossy:
        print(
            f"ABORT: 存在 lossy={lossy_total} 的 TODO 行，生成的文本不能完整表达原步骤；"
            "请先人工核对，确认可接受后加 --force-lossy 再写库",
            file=sys.stderr,
        )
        return 1

    # 强制备份：把将改动的行完整 dump 出来
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = BACKUP_DIR / f"steps_backup_{ts}.json"
    backup_rows = [
        {"id": rid, "case_id": case_id, "steps": steps, "test_steps": test_steps}
        for rid, case_id, steps, test_steps in candidates
    ]
    backup_path.write_text(
        json.dumps(backup_rows, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(f"BACKUP: {len(backup_rows)} 行已备份到 {backup_path}")

    applied = 0
    for rid, case_id, steps, _ in candidates:
        outcome = convert_steps_json(steps)
        if outcome.text is None:
            continue
        # 按行事务：单行失败不影响其他行
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE test_cases SET test_steps = :ts WHERE id = :rid"),
                    {"ts": outcome.text, "rid": rid},
                )
            applied += 1
            print(f"  APPLIED {case_id} (id={rid}) lossy={outcome.lossy_count}")
        except Exception as e:  # noqa: BLE001
            print(f"  FAILED  {case_id} (id={rid}): {type(e).__name__}: {e}", file=sys.stderr)

    # before/after 计数核对
    with engine.connect() as conn:
        after_rows = conn.execute(
            text("SELECT id, steps, test_steps FROM test_cases ORDER BY id")
        ).all()
    remaining = [r for r in after_rows if needs_migration(r.steps, r.test_steps)]
    print(f"COUNT-CHECK: steps-only 行 before={len(candidates)} after={len(remaining)}")
    print(f"APPLY 完成: 计划 {len(candidates)} 行，实际写入 {applied} 行；备份在 {backup_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="旧 steps JSON → test_steps 编号文本迁移（默认 dry-run）"
    )
    parser.add_argument("--file", help="处理本地 JSON 用例文件（默认走 DB）")
    parser.add_argument("--output", help="--file --apply 时的迁移副本输出路径")
    parser.add_argument(
        "--apply", action="store_true", help="执行写入（DB 写库 / 文件写副本）；默认 dry-run"
    )
    parser.add_argument(
        "--force-lossy",
        action="store_true",
        help="存在 lossy（TODO 行）时仍强制写入（默认中止，先人工核对）",
    )
    args = parser.parse_args(argv)
    if args.output and not args.file:
        print("ERROR: --output 仅在 --file 模式下有效", file=sys.stderr)
        return 3
    try:
        if args.file:
            return run_file_mode(args)
        return run_db_mode(args)
    except KeyboardInterrupt:
        print("INTERRUPTED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
