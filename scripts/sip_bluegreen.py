#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-01-B 蓝绿 SipManager cell CLI（默认 dry-run，只读 status，不调用 systemctl）。

用法：
    venv/bin/python scripts/sip_bluegreen.py status --socket-dir /run/sipp
    venv/bin/python scripts/sip_bluegreen.py provision --dry-run
    venv/bin/python scripts/sip_bluegreen.py provision --apply --switch
    venv/bin/python scripts/sip_bluegreen.py switch --generation 2 --apply
    venv/bin/python scripts/sip_bluegreen.py rollback --to 1 --apply
    venv/bin/python scripts/sip_bluegreen.py cleanup --generation 1 --apply

约定：
- status 只读；
- provision/switch/rollback/cleanup 默认 dry-run，必须显式 `--apply`（或
  `--execute`）才会启动进程/切换符号链接/清理 socket；
- 本脚本从不调用 systemctl；真实生产应由 systemd template 拉起新 cell，
  再用本脚本做健康校验/切换（详见 docs/design/bluegreen-sip-cell.md）；
- 所有输出为 JSON；
- 退出码：0 pass / 1 fail / 2 blocked（环境/socket/未就绪）/ 3 invalid-input。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (PROJECT_ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.protocol.sip.bluegreen import (  # noqa: E402
    BlueGreenController,
    BlueGreenError,
    EnvironmentBlockedError,
    InvalidInputError,
    ProvisionError,
    SwitchError,
    subprocess_launcher,
)

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_BLOCKED = 2
EXIT_INVALID = 3

_ENV_LAUNCHER_CMD = "IPPBX_SIP_BG_LAUNCHER_CMD"


class _Parser(argparse.ArgumentParser):
    """把 argparse 参数错误转成 InvalidInputError 以便统一退出码 3。"""

    def error(self, message: str):  # type: ignore[override]
        raise InvalidInputError(message)


def _positive_int_text(raw: str) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise InvalidInputError(f"generation must be an integer: {raw!r}") from exc
    if value < 1:
        raise InvalidInputError(f"generation must be >= 1: {value}")
    return value


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--socket-dir", default=argparse.SUPPRESS, help="cell socket 目录（默认 IPPBX_SIP_SOCKET_DIR 或 /run/sipp）")
    parser.add_argument("--current-socket", default=argparse.SUPPRESS, help="current 符号链接/指针路径")
    parser.add_argument("--ready-timeout", type=float, default=argparse.SUPPRESS, help="新 cell 就绪等待秒数")
    parser.add_argument("--poll-interval", type=float, default=argparse.SUPPRESS, help="健康轮询间隔秒数")
    parser.add_argument("--launcher-cmd", default=argparse.SUPPRESS, help="launcher 命令模板（支持 {generation}/{socket_path} 占位符）")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON（默认即 JSON）")


def _add_mutating_options(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="实际执行（默认 dry-run）")
    mode.add_argument("--execute", action="store_true", help="--apply 的别名")
    mode.add_argument("--dry-run", action="store_true", help="仅打印计划（默认）")


def build_parser() -> argparse.ArgumentParser:
    common = _Parser(add_help=False)
    _add_common_options(common)
    parser = _Parser(
        prog="sip_bluegreen.py",
        description="SipManager 蓝绿 cell 控制（默认 dry-run；不调用 systemctl）",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status_p = sub.add_parser("status", parents=[common], help="只读查看 generation/current/健康状态")
    status_p.add_argument("--probe", action="store_true", help="对存活 socket 执行健康探测（默认仅 stat）")

    provision_p = sub.add_parser("provision", parents=[common], help="启动新 generation 并等待健康")
    provision_p.add_argument("--switch", action="store_true", help="健康后立即原子切换 current")
    _add_mutating_options(provision_p)

    switch_p = sub.add_parser("switch", parents=[common], help="健康校验后原子切换到指定 generation")
    switch_p.add_argument("--generation", required=True, help="目标 generation（>=1）")
    _add_mutating_options(switch_p)

    rollback_p = sub.add_parser("rollback", parents=[common], help="回滚到既有 generation")
    rollback_p.add_argument("--to", dest="generation", required=True, help="目标 generation（>=1）")
    _add_mutating_options(rollback_p)

    cleanup_p = sub.add_parser("cleanup", parents=[common], help="清理非当前 generation 的 socket/状态")
    cleanup_p.add_argument("--generation", required=True, help="待清理 generation（>=1）")
    _add_mutating_options(cleanup_p)
    return parser


def _build_controller(args: argparse.Namespace, *, launcher: Callable[[int, str], Any] | None = None):
    kwargs: dict[str, Any] = {}
    socket_dir = getattr(args, "socket_dir", None)
    if socket_dir is not None:
        kwargs["socket_dir"] = socket_dir
    current_socket = getattr(args, "current_socket", None)
    if current_socket is not None:
        kwargs["current_path"] = current_socket
    ready_timeout = getattr(args, "ready_timeout", None)
    if ready_timeout is not None:
        kwargs["ready_timeout"] = ready_timeout
    poll_interval = getattr(args, "poll_interval", None)
    if poll_interval is not None:
        kwargs["poll_interval"] = poll_interval
    launcher_cmd = getattr(args, "launcher_cmd", None) or os.environ.get(_ENV_LAUNCHER_CMD)
    if launcher is not None:
        kwargs["launcher"] = launcher
    elif launcher_cmd:
        kwargs["launcher"] = subprocess_launcher(launcher_cmd)
    return BlueGreenController(**kwargs)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _is_apply(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "apply", False) or getattr(args, "execute", False))


def _emit_error(exc: Exception) -> int:
    _emit({
        "ok": False,
        "error": str(exc),
        "error_type": type(exc).__name__,
    })
    if isinstance(exc, InvalidInputError):
        return EXIT_INVALID
    if isinstance(exc, EnvironmentBlockedError):
        return EXIT_BLOCKED
    if isinstance(exc, BlueGreenError):
        return EXIT_FAIL
    return EXIT_FAIL


def _plan_payload(controller: Any, command: str, args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "dry_run": True,
        "applied": False,
        "action": command,
        "socket_dir": str(controller.socket_dir),
        "current_socket": str(controller.current_path),
        "current_generation": controller.current_generation(),
    }
    if command == "provision":
        gen = controller.peek_next_generation()
        payload["planned_generation"] = gen
        payload["planned_socket"] = str(controller.socket_path_for(gen))
        payload["switch"] = bool(getattr(args, "switch", False))
    elif command in {"switch", "rollback", "cleanup"}:
        gen = _positive_int_text(args.generation)
        target = controller.socket_path_for(gen)
        payload["generation"] = gen
        payload["target_socket"] = str(target)
        payload["target_exists"] = target.exists()
        if command == "rollback":
            payload["to"] = gen
    return payload


def run_cli(
    argv: list[str] | None = None,
    *,
    controller_factory: Callable[[argparse.Namespace], Any] | None = None,
) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        args.json = True
        command = args.command
        generation: int | None = None
        if command in {"switch", "rollback", "cleanup"}:
            generation = _positive_int_text(args.generation)
            args.generation = generation

        apply = _is_apply(args)
        if command == "status":
            factory = controller_factory or _build_controller
            controller = factory(args)
            probe = None
            if getattr(args, "probe", False):
                resolver = getattr(controller, "_resolve_probe", None)
                if callable(resolver):
                    probe = resolver(None)
            result = controller.status(probe=probe) if probe is not None else controller.status()
            payload = {
                "ok": bool(result.get("socket_dir_exists", True)),
                "action": "status",
                "dry_run": True,
                "applied": False,
                **result,
            }
            _emit(payload)
            return EXIT_PASS if payload["ok"] else EXIT_BLOCKED

        if not apply:
            factory = controller_factory or _build_controller
            controller = factory(args)
            _emit(_plan_payload(controller, command, args))
            return EXIT_PASS

        factory = controller_factory or _build_controller
        controller = factory(args)
        if command == "provision":
            result = controller.provision_generation(switch=bool(getattr(args, "switch", False)))
            payload = {
                "ok": True,
                "dry_run": False,
                "applied": True,
                "action": "provision",
                **result,
            }
            _emit(payload)
            return EXIT_PASS
        if command == "switch":
            old_generation = controller.switch_current(generation)
            payload = {
                "ok": True,
                "dry_run": False,
                "applied": True,
                "action": "switch",
                "generation": generation,
                "previous_generation": old_generation,
            }
            _emit(payload)
            return EXIT_PASS
        if command == "rollback":
            old_generation = controller.rollback(generation)
            payload = {
                "ok": True,
                "dry_run": False,
                "applied": True,
                "action": "rollback",
                "to": generation,
                "generation": generation,
                "previous_generation": old_generation,
            }
            _emit(payload)
            return EXIT_PASS
        if command == "cleanup":
            result = controller.cleanup_generation(generation)
            payload = {
                "ok": True,
                "dry_run": False,
                "applied": True,
                "action": "cleanup",
                **result,
            }
            _emit(payload)
            return EXIT_PASS
        raise InvalidInputError(f"unknown command: {command}")
    except ProvisionError as exc:
        return _emit_error(exc)
    except SwitchError as exc:
        return _emit_error(exc)
    except (InvalidInputError, EnvironmentBlockedError, BlueGreenError) as exc:
        return _emit_error(exc)
    except ValueError as exc:
        return _emit_error(InvalidInputError(str(exc)))
    except Exception as exc:  # 不输出 traceback/环境细节
        return _emit_error(exc)


def main(argv: list[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
