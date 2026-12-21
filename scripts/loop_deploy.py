#!/usr/bin/env python3
"""Loop 选择性部署 CLI（仅 web 组件；不自带真机/后端重启）。

用法：
  scripts/loop_deploy.py [deploy] --git <sha> [--prev-sha <sha>] [--run-id <id>] [--components web] [--home /opt/loop] [--json]
  scripts/loop_deploy.py baseline [--home /opt/loop] [--json]
  scripts/loop_deploy.py rollback --snapshot <dir> [--prev-sha <sha>] [--reset-git] [--home /opt/loop] [--json]

退出码：0 成功 / 1 失败 / 2 blocked / 3 参数错误 / 4 内部错误。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loopctl import deploy as deploy_mod  # noqa: E402
from loopctl.core import (  # noqa: E402
    DEFAULT_HOME,
    REPO_ROOT,
    LoopBlocked,
    LoopError,
    LoopInputError,
    read_json,
)


def _emit(obj: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
    else:
        print(f"[loop_deploy] {obj.get('verdict', 'pass')} — {obj.get('message', '')}")
        for err in obj.get("errors", [])[:10]:
            print(f"  - {err}")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    parser = argparse.ArgumentParser(prog="loop_deploy.py")
    parser.add_argument("--home", default=str(DEFAULT_HOME))
    parser.add_argument("--components", default="web")
    parser.add_argument("--git", default="")
    parser.add_argument("--prev-sha", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--snapshot", default="")
    parser.add_argument("--reset-git", action="store_true")
    parser.add_argument("--base-url", default="http://localhost:8888")
    parser.add_argument("--api-url", default="http://127.0.0.1:8003")
    parser.add_argument("action", nargs="?", default="deploy", choices=["deploy", "baseline", "rollback"])
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code not in (0, None) else 0
    home = Path(args.home)
    repo = REPO_ROOT
    try:
        if args.action == "baseline":
            release = deploy_mod.init_release(home, repo, base_url=args.base_url, api_url=args.api_url)
            obj = {"verdict": "pass", "exit_code": 0, "action": "baseline", "release": release, "message": f"baseline release {release.get('release_git', '')[:12]}（health={release.get('health')}）"}
            _emit(obj, as_json)
            return 0
        if args.action == "rollback":
            snap = args.snapshot
            if not snap:
                release = read_json(home / "outbox" / "release.json", None) or {}
                snap = str(release.get("prev_dist_snapshot", ""))
            if not snap:
                raise LoopInputError("rollback 需要 --snapshot（或 release.json.prev_dist_snapshot）")
            res = deploy_mod.rollback_web(
                home, repo, snapshot=snap, prev_sha=args.prev_sha, reset_git=args.reset_git
            )
            obj = {"verdict": "pass" if res["ok"] else "fail", "exit_code": 0 if res["ok"] else 1, "action": "rollback", **res}
            _emit(obj, as_json)
            return obj["exit_code"]
        components = [c.strip() for c in args.components.split(",") if c.strip()]
        res = deploy_mod.deploy_web(
            home,
            repo,
            git_sha=args.git,
            prev_sha=args.prev_sha,
            components=components,
            run_id=args.run_id,
            base_url=args.base_url,
            api_url=args.api_url,
        )
        obj = {
            "verdict": "pass" if res["ok"] else "fail",
            "exit_code": 0 if res["ok"] else 1,
            "action": "deploy",
            **res,
        }
        _emit(obj, as_json)
        return obj["exit_code"]
    except LoopInputError as exc:
        obj = {"verdict": "invalid-input", "exit_code": 3, "message": exc.message, "errors": [exc.message]}
        _emit(obj, as_json)
        return 3
    except LoopBlocked as exc:
        obj = {"verdict": "blocked", "exit_code": 2, "message": exc.message, "errors": [exc.message]}
        _emit(obj, as_json)
        return 2
    except LoopError as exc:
        obj = {"verdict": "error", "exit_code": 4, "message": exc.message, "errors": [exc.message]}
        _emit(obj, as_json)
        return 4
    except Exception as exc:  # noqa: BLE001
        obj = {"verdict": "error", "exit_code": 4, "message": f"{type(exc).__name__}: {exc}", "errors": [str(exc)]}
        _emit(obj, as_json)
        return 4


if __name__ == "__main__":
    sys.exit(main())
