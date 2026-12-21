"""atip CLI v1b：env/check/unit/audit/front/integration/live/e2e/soak/lease/gate(plan/prompt/backlog/case)/evidence/report/hooks。

收编而非新建：check 复用 CI 阻断集，unit 复用 CI 的 pytest ignore 集，
live/e2e/soak 包装既有验收/闭环/soak 脚本并内建环境门控与 lease 强制（设计 §4.8）。
规格：docs/design/workbench-design-autotest-for-ippbx.md
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from . import audit, case_gate, evidence, front, lease, plan, report
from .verdict import (
    ENV_FIRST_LOOK,
    INVALID_INPUT_EXIT,
    emit,
    junit_failures,
    make_verdict,
    parse_junit,
)

ROOT = Path(__file__).resolve().parent.parent
SERVICES = ["ippbx-test-api", "ippbx-test-worker", "ippbx-test-scheduler", "ippbx-test-sip", "postgresql", "redis"]
SECRET_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))
RUFF_BLOCKING = "E9,F63,F7,F82,TID251"  # 与 scripts/ci/backend-checks.sh 一致
UNIT_IGNORES = [
    "tests/acceptance",
    "tests/integration",
    "tests/test_closed_loop.py",
    "tests/minimal_closed_loop.py",
    "tests/e2e_full_flow.py",
    "tests/benchmark_real_device.py",
    "tests/benchmark_batch_register.py",
]


MAIN_VENV = Path("/opt/AutoTestForIPPBX/venv/bin")  # worktree 无独立 venv 时回退主 checkout


def _bin(name: str) -> str | None:
    for cand in (ROOT / "venv" / "bin" / name, MAIN_VENV / name):
        if cand.exists():
            return str(cand)
    return shutil.which(name)


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=kw.pop("cwd", ROOT), capture_output=True, text=True, timeout=kw.pop("timeout", 3600), **kw
    )

def _verdict(
    command: str,
    gate: str,
    verdict: str,
    *,
    started=None,
    t0=None,
    root=None,
    started_at=None,
    duration_s=None,
    **kw,
) -> dict:
    """make_verdict 的薄封装：仓库根与耗时统一取默认值，调用点只写差异。"""
    if started_at is None:
        started_at = started
    if duration_s is None:
        duration_s = time.monotonic() - t0 if t0 is not None else 0.0
    return make_verdict(
        command,
        gate,
        verdict,
        root=root or ROOT,
        started_at=started_at,
        duration_s=duration_s,
        **kw,
    )


class _InvalidInput(Exception):
    """输入非法（退出 3），与 blocked/fail 严格区分。"""


class _Parser(argparse.ArgumentParser):
    """参数错误 = invalid-input（退出 3），不得与 blocked=2 混淆（设计 §4.3）。"""

    def error(self, message):
        as_json = "--json" in getattr(self, "_atip_argv", sys.argv[1:])
        v = _verdict(
            "atip " + " ".join(getattr(self, "_atip_argv", sys.argv[1:])),
            "input",
            "error",
            root=ROOT,
            started_at=_dt.datetime.now().astimezone(),
            duration_s=0.0,
            failures=[{"id": "invalid-input", "first_look": message}],
        )
        if as_json:
            import json

            print(json.dumps(v, ensure_ascii=False))
        else:
            print(f"[atip] invalid-input: {message}", file=sys.stderr)
        sys.exit(INVALID_INPUT_EXIT)


def cmd_env(args) -> dict:
    started = _dt.datetime.now().astimezone()
    t0 = time.monotonic()
    env: dict = {"host": socket.gethostname(), "python": sys.version.split()[0]}
    failures: list[dict] = []

    node = shutil.which("node")
    env["node"] = _run([node, "--version"]).stdout.strip() if node else "未安装"

    services = {}
    for svc in SERVICES:
        if shutil.which("systemctl"):
            r = _run(["systemctl", "is-active", svc], timeout=15)
            services[svc] = r.stdout.strip() or "unknown"
        else:
            services[svc] = "unknown"  # CI 容器无 systemd：如实报告，不伪造
    env["services"] = services
    for svc, state in services.items():
        if state != "active":
            failures.append(
                {"id": f"service:{svc}", "first_look": f"{svc}={state}；live/integration 前置不满足。" + ENV_FIRST_LOOK}
            )

    if SECRET_FILE.exists():
        mode = oct(SECRET_FILE.stat().st_mode & 0o777)
        env["secret_file"] = {"path": str(SECRET_FILE), "mode": mode}
        if mode != "0o600":
            failures.append({"id": "secret-file-mode", "first_look": f"{SECRET_FILE} 权限 {mode}，必须 600"})
    else:
        env["secret_file"] = {"path": str(SECRET_FILE), "mode": None}
        failures.append(
            {
                "id": "secret-file-missing",
                "first_look": f"缺 {SECRET_FILE}（CI 容器属预期；181 上需修复）。" + ENV_FIRST_LOOK,
            }
        )

    registrar = os.environ.get("IPPBX_REGISTRAR", "198.51.100.1:5060")
    host, _, port = registrar.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=2).close()
        env["devices"] = {registrar: "reachable"}
    except Exception:
        env["devices"] = {registrar: "unreachable"}  #  advisory：真机可达性由 live 命令门控

    verdict = "blocked" if failures else "pass"
    return _verdict(
        "atip env",
        "L0",
        verdict,
        started=started, t0=t0,
        env=env,
        failures=failures,
        summary={
            "services_active": sum(1 for s in services.values() if s == "active"),
            "services_total": len(SERVICES),
        },
    )


def cmd_check(args) -> dict:
    started = _dt.datetime.now().astimezone()
    t0 = time.monotonic()
    failures: list[dict] = []
    summary: dict = {}

    ruff = _bin("ruff")
    pytest = _bin("pytest")
    if not ruff or not pytest:
        return _verdict(
            "atip check",
            "L0",
            "blocked",
            started=started, t0=t0,
            failures=[
                {
                    "id": "tool-missing",
                    "first_look": "venv 缺 ruff/pytest：pip install -r requirements-dev.txt。" + ENV_FIRST_LOOK,
                }
            ],
        )

    r = _run([ruff, "check", "app", "tests", "--select", RUFF_BLOCKING, "--output-format", "json"])
    if r.returncode not in (0, 1):
        return _verdict(
            "atip check",
            "L0",
            "error",
            started=started, t0=t0,
            failures=[{"id": "ruff-error", "first_look": (r.stderr or r.stdout)[:300] + " | " + ENV_FIRST_LOOK}],
        )

    violations = json.loads(r.stdout or "[]")
    summary["ruff_violations"] = len(violations)
    for v in violations[:20]:
        failures.append(
            {
                "id": f"{v.get('code')}:{v.get('filename')}:{v.get('location', {}).get('row')}",
                "first_look": v.get("message", "") + "（静态门禁，与设备环境无关；按 msg 修复）",
            }
        )

    with tempfile.TemporaryDirectory(prefix="atip-check-") as tmp:
        junit = Path(tmp) / "arch.xml"
        p = _run([pytest, "tests/architecture/", "-q", "--tb=short", f"--junitxml={junit}"])
        if junit.exists():
            summary["architecture"] = parse_junit(junit)
            failures.extend(junit_failures(junit))
        if p.returncode not in (0, 1):
            failures.append(
                {"id": "pytest-error", "first_look": f"架构测试运行异常 rc={p.returncode}。" + ENV_FIRST_LOOK}
            )

    verdict = "fail" if failures else "pass"
    return _verdict(
        "atip check",
        "L0",
        verdict,
        started=started, t0=t0,
        summary=summary,
        failures=failures,
    )


def cmd_unit(args) -> dict:
    started = _dt.datetime.now().astimezone()
    t0 = time.monotonic()
    pytest = _bin("pytest")
    if not pytest:
        return _verdict(
            "atip unit",
            "L1",
            "blocked",
            started=started, t0=t0,
            failures=[{"id": "tool-missing", "first_look": "venv 缺 pytest。" + ENV_FIRST_LOOK}],
        )

    cmd = [pytest, "tests/", "--strict-markers", "-q", "--tb=short"]
    for ign in UNIT_IGNORES:
        cmd.append(f"--ignore={ign}")
    if args.ci:
        cmd += ["--cov=app", "--cov-report=term-missing:skip-covered", "--cov-report=xml:coverage.xml"]
    env = dict(os.environ, IPPBX_ALLOW_MOCK_PLUGINS="true")

    with tempfile.TemporaryDirectory(prefix="atip-unit-") as tmp:
        junit = Path(tmp) / "unit.xml"
        cmd.append(f"--junitxml={junit}")
        p = _run(cmd, env=env, timeout=args.timeout)
        summary = parse_junit(junit) if junit.exists() else {}
        failures = junit_failures(junit) if junit.exists() else []

    rc_map = {0: "pass", 1: "fail", 5: "blocked"}
    if p.returncode in rc_map:
        verdict = rc_map[p.returncode]
        if verdict == "blocked":
            failures.append(
                {"id": "no-tests-collected", "first_look": "未收集到测试：检查 pytest.ini/路径。" + ENV_FIRST_LOOK}
            )
    elif p.returncode == 4:
        return _verdict(
            "atip unit",
            "L1",
            "error",
            started=started, t0=t0,
            failures=[{"id": "pytest-usage", "first_look": (p.stderr or p.stdout)[:300]}],
        )
    else:
        verdict = "error"
        failures.append(
            {
                "id": "pytest-crash",
                "first_look": f"pytest rc={p.returncode}（中断/内部错误，属工具层）。" + ENV_FIRST_LOOK,
            }
        )

    return _verdict(
        "atip unit" + (" --ci" if args.ci else ""),
        "L1",
        verdict,
        started=started, t0=t0,
        summary=summary,
        failures=failures,
    )


def _blocked(command: str, gate: str, started, t0, failures: list[dict]) -> dict:
    return _verdict(
        command, gate, "blocked", started=started, t0=t0, failures=failures
    )


def _pytest_verdict(
    command: str, gate: str, paths: list[str], *, started, t0, env_extra=None, extra_args=(), timeout=3600
) -> dict:
    """通用 pytest 运行器：junit 结构化计数 + rc 映射（0/1/5→pass/fail/blocked，其余→error）。"""
    pytest = _bin("pytest")
    if not pytest:
        return _blocked(
            command, gate, started, t0, [{"id": "tool-missing", "first_look": "缺 pytest。" + ENV_FIRST_LOOK}]
        )
    cmd = [pytest, *paths, "--strict-markers", "-q", "--tb=short", *extra_args]
    env = dict(os.environ, **(env_extra or {}))
    with tempfile.TemporaryDirectory(prefix="atip-pytest-") as tmp:
        junit = Path(tmp) / "j.xml"
        cmd.append(f"--junitxml={junit}")
        p = _run(cmd, env=env, timeout=timeout)
        summary = parse_junit(junit) if junit.exists() else {}
        failures = junit_failures(junit) if junit.exists() else []
    rc_map = {0: "pass", 1: "fail", 5: "blocked"}
    if p.returncode in rc_map:
        verdict = rc_map[p.returncode]
        if verdict == "blocked":
            failures.append({"id": "no-tests-collected", "first_look": "未收集到测试。" + ENV_FIRST_LOOK})
    else:
        verdict = "error"
        failures.append({"id": "pytest-crash", "first_look": f"pytest rc={p.returncode}（工具层）。" + ENV_FIRST_LOOK})
    return _verdict(
        command,
        gate,
        verdict,
        started=started, t0=t0,
        summary=summary,
        failures=failures,
    )


def cmd_integration(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    gates = ["IPPBX_RUN_LIVE_API_TESTS", "IPPBX_RUN_LIVE_SIP_INTEGRATION"]
    if not any(os.environ.get(g) == "1" for g in gates):
        return _blocked(
            "atip integration",
            "L2",
            started,
            t0,
            [
                {
                    "id": "env-gate",
                    "first_look": "L2 门控未开：set -a; source /etc/sysconfig/ippbx-test; set +a"
                    "（或显式 export IPPBX_RUN_LIVE_API_TESTS=1 / IPPBX_RUN_LIVE_SIP_INTEGRATION=1）。绝不静默降级。",
                }
            ],
        )
    return _pytest_verdict(
        "atip integration", "L2", ["tests/integration/"], started=started, t0=t0, timeout=args.timeout
    )


def cmd_live(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    command = f"atip live --suite {args.suite}"
    device = args.device or os.environ.get("IPPBX_REGISTRAR", "198.51.100.6:5060").rpartition(":")[0]
    agent = os.environ.get("ATIP_AGENT", "unknown")
    try:
        lease.require(device, agent)
    except lease.LeaseError as exc:
        return _blocked(command, "L3", started, t0, [{"id": "lease", "first_look": str(exc)}])
    if os.environ.get("IPPBX_RUN_LIVE_API_TESTS") != "1":
        return _blocked(
            command,
            "L3",
            started,
            t0,
            [
                {
                    "id": "env-gate",
                    "first_look": "live 门控未开：IPPBX_RUN_LIVE_API_TESTS=1（source 密钥文件）。",
                }
            ],
        )
    if args.suite == "acceptance":
        return _pytest_verdict(command, "L3", ["tests/acceptance/"], started=started, t0=t0, timeout=args.timeout)
    script = {"verify-fix": "scripts/verify_fix.py", "verify-sip-manager": "scripts/verify_sip_manager.py"}[args.suite]
    p = _run([sys.executable, script], timeout=args.timeout)
    verdict = "pass" if p.returncode == 0 else "fail"
    failures = (
        []
        if verdict == "pass"
        else [
            {
                "id": script,
                "first_look": ((p.stdout or "") + (p.stderr or ""))[-300:] + " | " + ENV_FIRST_LOOK,
            }
        ]
    )
    return _verdict(
        command,
        "L3",
        verdict,
        started=started, t0=t0,
        summary={"script": script, "rc": p.returncode},
        failures=failures,
    )


def cmd_e2e(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    agent = os.environ.get("ATIP_AGENT", "unknown")
    if args.flow:
        command = "atip e2e --flow"
        device = args.device or "198.51.100.1"
        try:
            lease.require(device, agent)
        except lease.LeaseError as exc:
            return _blocked(command, "L4", started, t0, [{"id": "lease", "first_look": str(exc)}])
        try:
            urllib.request.urlopen("http://localhost:8003/health", timeout=3).read()
        except Exception:
            return _blocked(
                command,
                "L4",
                started,
                t0,
                [
                    {
                        "id": "api-health",
                        "first_look": "localhost:8003/health 不可达：全栈服务未起。" + ENV_FIRST_LOOK,
                    }
                ],
            )
        p = _run([sys.executable, "tests/e2e_full_flow.py"], timeout=args.timeout)
        verdict = "pass" if p.returncode == 0 else "fail"
        failures = (
            []
            if verdict == "pass"
            else [
                {
                    "id": "e2e_full_flow",
                    "first_look": ((p.stdout or "") + (p.stderr or ""))[-300:] + " | " + ENV_FIRST_LOOK,
                }
            ]
        )
        return _verdict(
            command,
            "L4",
            verdict,
            started=started, t0=t0,
            summary={"rc": p.returncode},
            failures=failures,
            evidence={"artifacts": ["test-results/"]},
        )
    # --web：B4 坑封装——Playwright 必须从 web/ 运行（本地二进制，避 npx 缓存副本冲突）
    command = "atip e2e --web"
    pw = ROOT / "web" / "node_modules" / ".bin" / "playwright"
    if not pw.exists():
        return _blocked(
            command,
            "L4",
            started,
            t0,
            [
                {
                    "id": "tool-missing",
                    "first_look": "web/node_modules 缺 playwright：cd web && npm ci。" + ENV_FIRST_LOOK,
                }
            ],
        )
    cmd = [str(pw), "test", "--reporter=list"]
    if args.spec:
        cmd.append(args.spec)
    p = _run(cmd, cwd=ROOT / "web", timeout=args.timeout)
    verdict = {0: "pass", 1: "fail"}.get(p.returncode, "error")
    failures = (
        []
        if verdict == "pass"
        else [
            {
                "id": "playwright",
                "first_look": ((p.stdout or "") + (p.stderr or ""))[-300:] + "（产物 web/test-results/）",
            }
        ]
    )
    return _verdict(
        command,
        "L4",
        verdict,
        started=started, t0=t0,
        summary={"rc": p.returncode},
        failures=failures,
        evidence={"artifacts": ["web/test-results/"]},
    )


def cmd_soak(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    host = args.target.rpartition(":")[0]
    agent = os.environ.get("ATIP_AGENT", "unknown")
    out_dir = ROOT / "data" / "soak"
    pidfile = out_dir / f"atip-soak-{host}.pid"
    if args.status:
        if not pidfile.exists():
            return _blocked(
                "atip soak --status",
                "L5",
                started,
                t0,
                [
                    {
                        "id": "no-job",
                        "first_look": f"无 {host} 后台 soak 记录（{pidfile}）",
                    }
                ],
            )
        pid = int(pidfile.read_text().strip())
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
        output = Path(args.output)
        last = ""
        if output.exists():
            lines = output.read_text(encoding="utf-8", errors="replace").splitlines()
            last = lines[-1][:300] if lines else ""
        return _verdict(
            "atip soak --status",
            "L5",
            "pass",
            started=started, t0=t0,
            summary={"pid": pid, "alive": alive, "last": last},
            evidence={"artifacts": [str(output)]},
        )
    command = f"atip soak --target {args.target} --duration {args.duration}"
    try:
        lease.require(host, agent)
    except lease.LeaseError as exc:
        return _blocked(command, "L5", started, t0, [{"id": "lease", "first_look": str(exc)}])
    out_dir.mkdir(parents=True, exist_ok=True)
    output = Path(args.output)
    cmd = [
        sys.executable,
        "scripts/soak_sip.py",
        "--target",
        args.target,
        "--duration",
        str(args.duration),
        "--interval",
        str(args.interval),
        "--caller",
        args.caller,
        "--callee",
        args.callee,
        "--output",
        str(output),
    ]
    if args.background:
        log = out_dir / f"atip-soak-{host}.log"
        with open(log, "ab") as logf:
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        pidfile.write_text(str(proc.pid))
        return _verdict(
            command + " --background",
            "L5",
            "pass",
            started=started, t0=t0,
            summary={"pid": proc.pid, "log": str(log), "duration_s": args.duration},
            evidence={"artifacts": [str(output), str(log)]},
        )
    p = _run(cmd, timeout=args.duration + 600)
    verdict = "pass" if p.returncode == 0 else "fail"
    failures = (
        []
        if verdict == "pass"
        else [
            {
                "id": "soak_sip",
                "first_look": ((p.stdout or "") + (p.stderr or ""))[-300:] + " | " + ENV_FIRST_LOOK,
            }
        ]
    )
    return _verdict(
        command,
        "L5",
        verdict,
        started=started, t0=t0,
        summary={"rc": p.returncode},
        failures=failures,
        evidence={"artifacts": [str(output)]},
    )


def cmd_lease(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    agent = os.environ.get("ATIP_AGENT", "unknown")
    command = f"atip lease {args.device} {args.action}"
    try:
        if args.action == "acquire":
            info = lease.acquire(args.device, agent, args.ttl, args.restore_plan)
            summary = {"device": args.device, "agent": agent, "expires_iso": info["expires_iso"]}
        elif args.action == "release":
            lease.release(args.device, agent, args.force)
            summary = {"device": args.device, "released": True}
        elif args.action == "renew":
            info = lease.renew(args.device, agent, args.ttl)
            summary = {"device": args.device, "expires_iso": info["expires_iso"]}
        else:
            summary = {"leases": lease.status()}
    except lease.LeaseError as exc:
        return _blocked(command, "coord", started, t0, [{"id": "lease", "first_look": str(exc)}])
    return _verdict(
        command, "coord", "pass", started=started, t0=t0, summary=summary
    )


def cmd_audit(args) -> dict:
    """依赖/密钥门禁：pip-audit + secret scan（+ --web 时 npm audit）。"""
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    dep = audit.pip_audit()
    sec = audit.secret_scan()
    run_web = bool(getattr(args, "web", False))
    npm = audit.npm_audit() if run_web else {"status": "skipped", "reason": "未指定 --web"}

    failures: list[dict] = []
    blocked: list[dict] = []
    if dep["status"] == "vulns":
        failures.extend(
            {
                "id": f"dep-{v['name']}",
                "first_look": f"{v['name']} {v['version']} {v['id']} fix={v['fix_versions'] or '无'}：升级或替换依赖",
            }
            for v in dep["vulns"]
        )
    elif dep["status"] == "blocked":
        blocked.append({"id": "pip-audit", "first_look": dep["reason"] + " | " + ENV_FIRST_LOOK})

    if sec["status"] == "hits":
        failures.extend(
            {
                "id": f"secret-{i}",
                "first_look": f"密钥命中 {h.get('key') or h.get('pattern')} @ {h['file']}：移除明文并轮换凭据",
            }
            for i, h in enumerate(sec["hits"], 1)
        )

    if run_web:
        if npm["status"] == "vulns":
            failures.append({"id": "npm-audit", "first_look": f"前端依赖漏洞：{npm.get('counts')}：升级依赖"})
        elif npm["status"] == "blocked":
            blocked.append({"id": "npm-audit", "first_look": npm["reason"] + " | " + ENV_FIRST_LOOK})

    if failures:
        verdict = "fail"
    elif blocked:
        verdict = "blocked"
    else:
        verdict = "pass"
    return _verdict(
        "atip audit" + (" --web" if run_web else ""),
        "audit",
        verdict,
        started=started, t0=t0,
        summary={"dependency_audit": dep, "secrets_scan": sec, "npm_audit": npm},
        failures=failures + blocked,
        secrets_scan=sec,
    )


def cmd_front(args) -> dict:
    """前端等价门禁：vitest / vue-tsc / vite build。"""
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    action = args.front_action
    actions = list(front.ACTIONS) if action == "all" else [action]
    problems = front.preflight()
    if problems:
        return _verdict(
            f"atip front {action}",
            "front",
            "blocked",
            started=started, t0=t0,
            summary={"problems": problems, "actions": []},
            failures=[{"id": "front-env", "first_look": p + " | " + ENV_FIRST_LOOK} for p in problems],
        )

    results: list[dict] = []
    for act in actions:
        result = front.run_action(act)
        results.append(result)
        if result["status"] != "pass":
            break
    statuses = {r["status"] for r in results}
    if "error" in statuses:
        verdict = "error"
    elif "fail" in statuses:
        verdict = "fail"
    elif "blocked" in statuses:
        verdict = "blocked"
    else:
        verdict = "pass"
    failures = [
        {
            "id": f"front-{r['action']}",
            "first_look": f"{r['status']}: {r.get('reason') or (r.get('tail') or '')[-300:]}",
        }
        for r in results
        if r["status"] != "pass"
    ]
    return _verdict(
        f"atip front {action}",
        "front",
        verdict,
        started=started, t0=t0,
        summary={
            "actions": [{k: r.get(k) for k in ("action", "status", "exit_code", "duration_s")} for r in results],
            "stopped_early": len(results) < len(actions),
        },
        failures=failures,
    )


def cmd_gate_backlog(args) -> dict:
    """收编 scripts/gate-audit.py：处置审计 + 水位扫描 + 基线燃尽（默认报告模式）。"""
    import json

    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    cmd = [sys.executable, str(ROOT / "scripts" / "gate-audit.py"), "--json"]
    for flag in ("scan", "baseline", "all", "strict", "update_state"):
        if getattr(args, flag, False):
            cmd.append("--" + flag.replace("_", "-"))
    if getattr(args, "state", None):
        cmd.extend(["--state", args.state])
    if getattr(args, "experience_dir", None):
        cmd.extend(["--experience-dir", args.experience_dir])
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode == 4 or not proc.stdout.strip():
        return _verdict(
            "atip gate backlog",
            "gate",
            "error",
            started=started, t0=t0,
            failures=[
                {
                    "id": "tool-error",
                    "first_look": (proc.stderr or proc.stdout).strip()[:300] + " | " + ENV_FIRST_LOOK,
                }
            ],
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return _verdict(
            "atip gate backlog",
            "gate",
            "error",
            started=started, t0=t0,
            failures=[{"id": "tool-error", "first_look": f"gate-audit JSON 解析失败：{exc}"}],
        )

    scan = payload.get("scan") or {}
    alarms = payload.get("alarms", [])
    failure_items = list(payload.get("failures", [])) + [
        {"id": f"alarm-{i}", "first_look": a} for i, a in enumerate(alarms, 1)
    ]
    strict = bool(getattr(args, "strict", False))
    verdict = "fail" if (strict and failure_items) else "pass"
    summary = {
        "audit": payload.get("summary", {}),
        "scan": {
            "since": scan.get("since"),
            "new_bug_candidates": len(scan.get("new_bug_candidates", [])),
            "experience_candidates": len(scan.get("experience_candidates", [])),
            "recurrence_alarms": len(scan.get("recurrence_alarms", [])),
        }
        if scan
        else None,
        "baseline": payload.get("baseline"),
        "alarms": alarms,
        "report_only": not strict,
    }
    return _verdict(
        "atip gate backlog",
        "gate",
        verdict,
        started=started, t0=t0,
        summary=summary,
        failures=failure_items,
    )


def cmd_gate_case(args) -> dict:
    """用例判断门禁：JSON/Excel 用例库的预期结果、验证点、验证方式、PBX 结构/代称/判据。"""
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    path = Path(args.file)
    try:
        cases = case_gate.load_cases(path)
    except ValueError as exc:
        raise _InvalidInput(str(exc))
    except Exception as exc:
        return _verdict(
            f"atip gate case {args.file}",
            "case",
            "error",
            started=started, t0=t0,
            failures=[{"id": "tool-error", "first_look": f"{type(exc).__name__}: {exc} | " + ENV_FIRST_LOOK}],
        )

    findings = case_gate.check_cases(cases)
    summary = case_gate.summarize(cases, findings)
    fails = [f for f in findings if f["severity"] == "fail"]
    warns = [f for f in findings if f["severity"] == "warn"]
    verdict = "fail" if fails else "pass"
    return _verdict(
        f"atip gate case {args.file}",
        "case",
        verdict,
        started=started, t0=t0,
        summary={"file": args.file, **summary, "warnings": [f"{f['rule']}:{f['case_id']}" for f in warns[:10]]},
        failures=[
            {"id": f"{f['rule']}:{f['case_id']}", "first_look": f["message"] + " | " + ENV_FIRST_LOOK}
            for f in fails
        ],
    )


def cmd_flow(args) -> dict:
    """flow-v1 迁移/核对：薄封装 scripts/flow_migrate.py（plan 只读 / apply 先备份）。"""
    started = _dt.datetime.now().astimezone()
    t0 = time.monotonic()
    script = ROOT / "scripts" / "flow_migrate.py"
    py = ROOT / "venv" / "bin" / "python"
    if not script.is_file() or not py.exists():
        return _verdict(
            "atip flow", "L2", "blocked", started=started, t0=t0,
            failures=[{"id": "tool-missing", "first_look": f"缺少 {script} 或 venv python。" + ENV_FIRST_LOOK}],
        )
    action = args.flow_action
    title = f"atip flow {action}"
    derive = action == "derive"
    if derive:
        script = ROOT / "scripts" / "flow_bulk.py"
        cmd = [str(py), str(script), "derive-spec"]
        if getattr(args, "apply", False):
            cmd.append("--apply")
        if getattr(args, "inplace", False):
            cmd.append("--inplace")
        if getattr(args, "module", None):
            cmd += ["--module", args.module]
        rc_map, rc_label, empty = {0: "pass", 2: "blocked"}, "flow-derive", "flow_bulk 无输出"
    else:
        cmd = [str(py), str(script), "plan" if action == "verify" else action]
        if getattr(args, "include_deprecated", False):
            cmd.append("--include-deprecated")
        if getattr(args, "verify", False) or action == "verify":
            cmd.append("--verify")
        rc_map, rc_label, empty = {0: "pass", 1: "fail", 2: "blocked", 3: "input"}, f"flow-{action}", "flow_migrate 无输出"
    for attr, flag in (("case_id", "--case-id"), ("limit", "--limit"), ("db_url", "--db-url"), ("backup_dir", "--backup-dir")):
        value = getattr(args, attr, None)
        if value:
            cmd += [flag, str(value)]
    p = _run(cmd, timeout=getattr(args, "timeout", 1800))
    output = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
    verdict = rc_map.get(p.returncode, "fail" if derive else "error")
    failures = [] if verdict == "pass" else [{
        "id": f"{rc_label}-rc{p.returncode}",
        "first_look": output.strip()[-1500:] or empty,
    }]
    return _verdict(
        title, "L2", verdict, started=started, t0=t0,
        summary={"exit_code": p.returncode, "output_tail": output.strip()[-2000:]},
        failures=failures,
    )

def cmd_gate(args) -> dict:
    if args.gate_cmd == "backlog":
        return cmd_gate_backlog(args)
    if args.gate_cmd == "case":
        return cmd_gate_case(args)
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    command = f"atip gate {args.gate_cmd} {args.file}"
    path = Path(args.file)
    if not path.exists():
        raise _InvalidInput(f"任务卡不存在：{path}")
    try:
        card = plan.load_card(path)
    except Exception as exc:
        raise _InvalidInput(f"任务卡 YAML 解析失败：{exc}")
    errors = plan.validate_card(card)
    if errors:
        raise _InvalidInput("；".join(errors))
    checker = plan.check_prompt if args.gate_cmd == "prompt" else plan.check_plan
    blocked, fails = checker(card)
    failures = [{"id": "lease", "first_look": b} for b in blocked] + [{"id": "dedup", "first_look": f} for f in fails]
    verdict = "blocked" if blocked else ("fail" if fails else "pass")
    return _verdict(
        command,
        "loop",
        verdict,
        started=started, t0=t0,
        summary={"card": card.get("id"), "layer": card.get("layer")},
        failures=failures,
    )


def cmd_evidence(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    findings, summary = evidence.check_session_doc(Path(args.file))
    verdict = "fail" if findings else "pass"
    return _verdict(
        f"atip evidence {args.file}",
        "evidence",
        verdict,
        started=started, t0=t0,
        summary=summary,
        failures=[{"id": f"evidence-{i}", "first_look": f} for i, f in enumerate(findings, 1)],
    )


def cmd_report(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    assets = Path(args.dir) if args.dir else report.DEFAULT_ASSETS
    verdicts = report.collect(assets, args.since)
    agg = report.aggregate(verdicts)
    return _verdict(
        f"atip report{' --since ' + args.since if args.since else ''}",
        "metrics",
        "pass",
        started=started, t0=t0,
        summary=agg,
    )


def cmd_hooks(args) -> dict:
    started, t0 = _dt.datetime.now().astimezone(), time.monotonic()
    hooks_dir = ROOT / "scripts" / "hooks"
    pre_commit = hooks_dir / "pre-commit"
    if not pre_commit.exists():
        return _verdict(
            "atip hooks install",
            "local",
            "error",
            started=started, t0=t0,
            failures=[{"id": "hook-missing", "first_look": f"缺 {pre_commit}"}],
        )
    if args.unset:
        _run(["git", "config", "--unset", "core.hooksPath"])
        action = "unset"
    elif args.dry_run:
        action = "dry-run"
    else:
        r = _run(["git", "config", "core.hooksPath", str(hooks_dir)])
        if r.returncode != 0:
            return _verdict(
                "atip hooks install",
                "local",
                "error",
                started=started, t0=t0,
                failures=[{"id": "git-config", "first_look": r.stderr[:300]}],
            )
        action = "installed"
    current = _run(["git", "config", "--get", "core.hooksPath"]).stdout.strip()
    return _verdict(
        "atip hooks install" + (" --dry-run" if args.dry_run else "") + (" --unset" if args.unset else ""),
        "local",
        "pass",
        started=started, t0=t0,
        summary={"action": action, "hooksPath": current or "(default .git/hooks)", "would_set": str(hooks_dir)},
    )


def main(argv: list[str] | None = None) -> int:
    # 全局标志在子命令前后均可用：子解析器以 SUPPRESS 默认继承，避免覆盖主解析器已解析的值
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出结构化 verdict")
    common.add_argument("--agent", default=argparse.SUPPRESS, help="署名（默认取 ATIP_AGENT 环境变量）")
    parser = _Parser(prog="atip", description="AutoTestForIPPBX 统一验证 CLI（v1b）")
    parser.add_argument("--json", action="store_true", help="输出结构化 verdict")
    parser.add_argument("--agent", help="署名（默认取 ATIP_AGENT 环境变量）")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("env", parents=[common], help="L0 环境体检")
    sub.add_parser("check", parents=[common], help="L0 静态门禁（ruff 阻断集 + 架构测试）")
    p_unit = sub.add_parser("unit", parents=[common], help="L1 单元测试（CI 同款 ignore 集）")
    p_unit.add_argument("--ci", action="store_true", help="附加覆盖率（CI 等价，含 coverage.xml）")
    p_unit.add_argument("--timeout", type=int, default=3600)
    p_int = sub.add_parser("integration", parents=[common], help="L2 集成（仅 181，环境门控内建）")
    p_int.add_argument("--timeout", type=int, default=3600)
    p_live = sub.add_parser("live", parents=[common], help="L3 真机验收（lease + 门控内建，I3）")
    p_live.add_argument("--suite", choices=["acceptance", "verify-fix", "verify-sip-manager"], default="acceptance")
    p_live.add_argument("--device", help="预约设备（默认取 IPPBX_REGISTRAR host）")
    p_live.add_argument("--timeout", type=int, default=3600)
    p_e2e = sub.add_parser("e2e", parents=[common], help="L4 端到端（--web 封装正确 cwd；--flow 需 lease）")
    p_e2e.add_argument("--flow", action="store_true", help="e2e_full_flow.py（全栈+真机，需 lease）")
    p_e2e.add_argument("--web", action="store_true", help="Playwright（默认，从 web/ 运行）")
    p_e2e.add_argument("--spec", help="指定 spec 文件")
    p_e2e.add_argument("--device", help="--flow 预约设备（默认 198.51.100.1）")
    p_e2e.add_argument("--timeout", type=int, default=3600)
    p_soak = sub.add_parser("soak", parents=[common], help="L5 稳定性（lease 内建；--background 后台化）")
    p_soak.add_argument("--target", default="198.51.100.8:15082")
    p_soak.add_argument("--duration", type=int, default=86400)
    p_soak.add_argument("--interval", type=float, default=30.0)
    p_soak.add_argument("--caller", default="soak-client")
    p_soak.add_argument("--callee", default="8712345678")
    p_soak.add_argument("--output", default=str(ROOT / "data" / "soak" / "sip-soak.jsonl"))
    p_soak.add_argument("--background", action="store_true")
    p_soak.add_argument("--status", action="store_true")
    p_audit = sub.add_parser("audit", parents=[common], help="依赖/密钥门禁（pip-audit + secret scan）")
    p_audit.add_argument("--web", action="store_true", help="同时跑前端 npm audit（通道可用时）")
    p_front = sub.add_parser("front", parents=[common], help="前端门禁：vitest / vue-tsc / vite build")
    p_front.add_argument("front_action", nargs="?", default="all", choices=["unit", "type", "build", "all"])
    p_lease = sub.add_parser("lease", parents=[common], help="设备预约原子锁（台账只是视图）")
    p_lease.add_argument("device")
    p_lease.add_argument("action", choices=["acquire", "release", "renew", "status"])
    p_lease.add_argument("--ttl", type=int, default=lease.DEFAULT_TTL)
    p_lease.add_argument("--restore-plan", default="", help="acquire 必填：备份/恢复方案（I3）")
    p_lease.add_argument("--force", action="store_true", help="release 他人锁（需人工确认）")
    p_gate = sub.add_parser("gate", parents=[common], help="loop 准入（完整性检查，不查正确性）")
    gate_sub = p_gate.add_subparsers(dest="gate_cmd")
    for name in ("plan", "prompt"):
        gp = gate_sub.add_parser(name, parents=[common])
        gp.add_argument("file", help="YAML 任务卡路径")
    gc = gate_sub.add_parser("case", parents=[common], help="用例判断门禁：预期结果/验证点/验证方式/PBX 结构代称判据")
    gc.add_argument("file", help="用例库 JSON 或标准 Excel（.xlsx）")
    gb = gate_sub.add_parser("backlog", parents=[common], help="门禁固化流水线：处置审计/水位扫描/基线燃尽")
    gb.add_argument("--scan", action="store_true", help="水位扫描 + 已转类别复发警报（元门禁 2）")
    gb.add_argument("--baseline", action="store_true", help="采集 M3 基线并检查燃尽（元门禁 3）")
    gb.add_argument("--all", action="store_true", help="处置审计 + 扫描 + 基线")
    gb.add_argument("--strict", action="store_true", help="有发现/复发/基线停滞时退出 1")
    gb.add_argument("--state", help="水位/基线状态文件（默认 /var/lib/atip/gate_state.json）")
    gb.add_argument("--experience-dir", help="经验库目录（默认 /opt/workbench/experience）")
    gb.add_argument("--update-state", action="store_true", help="成功后推进水位（cron 用）")
    p_flow = sub.add_parser("flow", parents=[common], help="flow-v1 迁移/核对（plan 只读；apply 先备份）")
    p_flow.add_argument(
        "flow_action", nargs="?", default="plan",
        choices=["plan", "apply", "verify", "derive"],
        help="derive=批量从场景模板生成可编辑 flow（默认 copy 预览）",
    )
    p_flow.add_argument("--db-url", help="数据库连接串（缺省读环境变量/系统配置，不回显）")
    p_flow.add_argument("--case-id", help="只处理指定用例（文本用例迁移/单条派生）")
    p_flow.add_argument("--module", help="仅 derive：按模块筛选（中文，如 基本呼叫）")
    p_flow.add_argument("--apply", action="store_true", help="仅 derive：写库（默认只预览）")
    p_flow.add_argument("--inplace", action="store_true", help="仅 derive：原地转换（默认 copy 新建图版本）")
    p_flow.add_argument("--include-deprecated", action="store_true", help="连已废弃用例一起迁移")
    p_flow.add_argument("--backup-dir", help="备份目录")
    p_flow.add_argument("--limit", type=int, help="本次最多转换 N 条")
    p_flow.add_argument("--verify", action="store_true", help="迁移后核对 C2/C3")
    p_flow.add_argument("--timeout", type=int, default=1800)
    p_ev = sub.add_parser("evidence", parents=[common], help="会话证据机器校验（三方对账）")
    p_ev.add_argument("file")
    p_rep = sub.add_parser("report", parents=[common], help="聚合 verdict JSON（信任度量输入）")
    p_rep.add_argument("--since", help="YYYY-MM-DD")
    p_rep.add_argument("--dir", help="verdict JSON 目录（默认 sessions/assets）")
    p_hooks = sub.add_parser("hooks", parents=[common], help="G-local：安装 core.hooksPath（每 clone 一次）")
    p_hooks.add_argument("action", nargs="?", default="install", choices=["install"])
    p_hooks.add_argument("--dry-run", action="store_true")
    p_hooks.add_argument("--unset", action="store_true")
    parser._atip_argv = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(argv)
    if args.agent:
        os.environ["ATIP_AGENT"] = args.agent
    if not args.cmd:
        parser.error(
            "需要子命令（env/check/unit/audit/front/integration/live/e2e/soak/lease/gate/flow/evidence/report/hooks）"
        )
    if args.cmd == "gate" and not getattr(args, "gate_cmd", None):
        parser.error("gate 需要 plan / prompt / backlog / case")

    dispatch = {
        "env": cmd_env,
        "check": cmd_check,
        "unit": cmd_unit,
        "audit": cmd_audit,
        "front": cmd_front,
        "integration": cmd_integration,
        "live": cmd_live,
        "e2e": cmd_e2e,
        "soak": cmd_soak,
        "lease": cmd_lease,
        "gate": cmd_gate,
        "flow": cmd_flow,
        "evidence": cmd_evidence,
        "report": cmd_report,
        "hooks": cmd_hooks,
    }
    started = _dt.datetime.now().astimezone()
    try:
        verdict = dispatch[args.cmd](args)
    except _InvalidInput as exc:
        verdict = _verdict(
            f"atip {args.cmd}",
            "input",
            "error",
            root=ROOT,
            started_at=started,
            duration_s=0.0,
            failures=[{"id": "invalid-input", "first_look": str(exc)}],
        )
        emit(verdict, args.json)
        return INVALID_INPUT_EXIT
    except Exception as exc:
        verdict = _verdict(
            f"atip {args.cmd}",
            "L0",
            "error",
            root=ROOT,
            started_at=started,
            duration_s=0.0,
            failures=[{"id": "tool-error", "first_look": f"{type(exc).__name__}: {exc} | " + ENV_FIRST_LOOK}],
        )
    return emit(verdict, args.json)


if __name__ == "__main__":
    sys.exit(main())
