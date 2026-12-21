"""atip/front.py — 前端等价门禁（vitest / vue-tsc / vite build）。

设计 §4.1「前端等价 atip 命令」；全部在 web/ 下执行，工具缺失或 node_modules
未安装时落 blocked（不静默跳过）。
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

ACTIONS = ("unit", "type", "build")


def command_for(action: str, web: Path = WEB) -> list[str]:
    if action == "unit":
        return ["npm", "run", "test:unit"]
    if action == "type":
        return [str(web / "node_modules" / ".bin" / "vue-tsc"), "--noEmit"]
    if action == "build":
        return ["npm", "run", "build"]
    raise ValueError(f"未知前端动作：{action}")


def preflight(web: Path = WEB) -> list[str]:
    """返回环境阻塞原因列表；空列表表示可执行。"""
    problems: list[str] = []
    if not web.is_dir():
        problems.append(f"{web} 不存在")
        return problems
    if not (web / "package.json").exists():
        problems.append("web/package.json 不存在")
    if not (web / "node_modules").is_dir():
        problems.append("web/node_modules 不存在（先 cd web && npm ci）")
    for tool in ("npm", "node"):
        if not shutil.which(tool):
            problems.append(f"{tool} 未安装")
    return problems


def run_action(action: str, web: Path = WEB, timeout: int = 900) -> dict:
    """执行一个前端动作，返回 {action,status,exit_code,duration_s,command,tail}。"""
    cmd = command_for(action, web)
    if action == "type" and not Path(cmd[0]).exists():
        return {
            "action": action,
            "status": "blocked",
            "reason": "vue-tsc 不在 web/node_modules/.bin（先 npm ci）",
            "command": " ".join(cmd),
        }
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=web, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return {"action": action, "status": "blocked", "reason": f"{cmd[0]} 不可用", "command": " ".join(cmd)}
    except subprocess.TimeoutExpired:
        return {
            "action": action,
            "status": "error",
            "reason": f"超时（{timeout}s）",
            "duration_s": round(time.monotonic() - started, 3),
            "command": " ".join(cmd),
        }
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return {
        "action": action,
        "status": "pass" if proc.returncode == 0 else "fail",
        "exit_code": proc.returncode,
        "duration_s": round(time.monotonic() - started, 3),
        "command": " ".join(cmd),
        "tail": output.strip()[-2000:],
    }
