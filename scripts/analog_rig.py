#!/usr/bin/env python3
"""FXS/FXO 环回测试台 CLI（真机执行 + 证据输出）。

用法：
  python scripts/analog_rig.py selfcheck                 # 拓扑/号码/UAS/线路状态自检
  python scripts/analog_rig.py run fxs_inbound_answer --port 0
  python scripts/analog_rig.py run fxs_outbound_dial --port 0 --no-audio
  python scripts/analog_rig.py suite --ports 0,1,2       # 4 个核心场景 + 取消
  python scripts/analog_rig.py cleanup                   # 只清场

退出码：0=全部通过，1=有失败，2=参数/环境错误，3=阻断（设备被占用/线路非空闲）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from _scriptlib import load_env  # noqa: E402


def _load_service_env() -> None:
    """直接命令行运行时加载 systemd EnvironmentFile（避免必须手工 source）。"""

    if os.environ.get("IPPBX_DATABASE_URL"):
        return
    path = Path("/etc/sysconfig/ippbx-test")
    if path.exists():
        load_env(path)


def _ensure_runtime_deps() -> None:
    """用系统 python 运行时自动切到项目 venv（脚本依赖 asyncssh/aiomysql）。"""

    try:
        import asyncssh  # noqa: F401
        return
    except ImportError:
        pass
    candidates = [
        REPO_ROOT / "venv" / "bin" / "python",
        Path("/opt/AutoTestForIPPBX/venv/bin/python"),
    ]
    for candidate in candidates:
        if not candidate.exists():
            continue
        if Path(sys.prefix).resolve() == (candidate.parent.parent).resolve():
            continue
        os.execv(str(candidate), [str(candidate), str(Path(__file__).resolve()), *sys.argv[1:]])
    print(
        "缺少依赖 asyncssh/aiomysql，请用项目虚拟环境运行："
        "venv/bin/python scripts/analog_rig.py ...",
        file=sys.stderr,
    )
    raise SystemExit(2)


_load_service_env()
_ensure_runtime_deps()

from app.capabilities.analog_rig import build_rig  # noqa: E402
from app.services.analog_loop.config import get_rig_config  # noqa: E402
from app.services.analog_loop.rig import AnalogRig, RigResult  # noqa: E402

SCENARIOS = [
    "fxs_inbound_answer",
    "fxs_inbound_callee_hangup",
    "fxs_outbound_dial",
    "caller_cancel",
    "trunk_outbound",
    "trunk_inbound",
    "ip_to_fxs",
    "pri_in",
    "ip_pri_out",
    "sip_in_ip",
    "tandem",
    "three_party",
    "call_forward",
]

SLOW_SCENARIOS = ["fxs_inbound_no_answer"]


async def _load_credentials(host: str) -> dict:
    """按设备 IP 从平台设备表解密凭据（CLI 属于脚本层，可直接访问 db/security）。"""

    from sqlalchemy import select

    from app.db.session import get_async_session_factory, init_database
    from app.models.device import Device
    from app.security.device_credentials import decrypt_device_credentials

    try:
        get_async_session_factory()
    except RuntimeError:
        await init_database()
    factory = get_async_session_factory()
    async with factory() as session:
        devices = (await session.execute(select(Device))).scalars().all()
    target = None
    for device in devices:
        candidates = {
            str(getattr(device, "name", "") or ""),
            str(getattr(device, "ssh_ip", "") or ""),
            str(getattr(device, "ip", "") or ""),
        }
        if any(host == c or (c and host in c) for c in candidates):
            target = device
            break
    if target is None:
        raise LookupError(f"device not found for host {host}")
    creds = decrypt_device_credentials(
        target, include_sip=False, include_web=True, include_ssh=True, include_db=True
    )
    return {
        "host": host,
        "ssh_user": getattr(target, "ssh_user", None) or "root",
        "ssh_port": int(getattr(target, "ssh_port", None) or 22),
        "ssh_password": creds.get("ssh_password"),
        "db_user": getattr(target, "db_user", None) or "root",
        "db_port": int(getattr(target, "db_port", None) or 3306),
        "db_password": creds.get("db_password"),
        "web_user": getattr(target, "web_user", None) or "",
        "web_password": creds.get("web_password"),
    }


def _print_result(result: RigResult) -> None:
    if result.blocked:
        status = "BLOCKED"
    else:
        status = "PASS" if result.ok else "FAIL"
    print(f"[{status}] {result.scenario} port={result.port}")
    for check in result.checks:
        if check.soft and not check.ok:
            mark = "warn"
        else:
            mark = "ok" if check.ok else "FAIL"
        detail = f" — {check.detail}" if check.detail else ""
        print(f"    {mark:4} {check.name}{detail}")
    if result.error:
        print(f"    error: {result.error}")
    transitions = (result.evidence or {}).get("transitions") or {}
    for key in sorted(transitions, key=lambda x: int(x)):
        seq = transitions[key]
        if len(seq) > 1:
            print(f"    line {key}: " + " -> ".join(f"{state}@{t}" for t, state in seq))


async def _selfcheck(rig: AnalogRig) -> int:
    cfg = rig.cfg
    states = await rig.states()
    print(f"device={cfg.device_host} board={cfg.board} ports={cfg.port_count}")
    print(f"reserved numbers: {len(cfg.reserved_numbers)}")
    print("state:", {line: f"{state}" for line, state in sorted(states.items())})
    busy = {line: state for line, state in states.items() if state != 0}
    print("busy:", busy or "none")
    if rig._sip is not None:
        for port in cfg.ports():
            status = await rig._sip.get_status(port.answer_number)
            print(
                f"  port {port.index}: fxs {port.fxs_number} (line {port.fxs_line}) <- "
                f"fxo {port.fxo_line} [{port.prefix}@gw {port.gateway}] answer {port.answer_number} "
                f"registered={status.get('registered')}"
            )
    return 0 if not busy else 3


async def _run(args) -> int:
    host = args.host or get_rig_config().device_host
    credentials = await _load_credentials(host)
    if args.command == "cleanup":
        rig = await build_rig(host=host, credentials=credentials)
        try:
            print(json.dumps(await rig.cleanup(), ensure_ascii=False))
        finally:
            await rig.stop()
        return 0

    rig = await build_rig(host=host, credentials=credentials)
    try:
        if args.command == "selfcheck":
            return await _selfcheck(rig)
        if args.command == "run":
            extra: dict = {}
            if getattr(args, "trunk", None):
                extra["trunk"] = args.trunk
            if getattr(args, "callee", None):
                extra["callee"] = args.callee
            if getattr(args, "matrix", None):
                extra["matrix"] = args.matrix
            if getattr(args, "answer_target", None):
                extra["answer_target"] = args.answer_target
            for key in ("subject_kind", "mode", "target_kind", "in_prefix", "out_trunk"):
                if getattr(args, key, None):
                    extra[key] = getattr(args, key)
            result = await rig.run_scenario(
                args.scenario,
                args.port,
                talk_seconds=args.talk,
                audio=not args.no_audio,
                **extra,
            )
            _print_result(result)
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, [result])
            return 0 if result.ok else 1
        if args.command == "precheck":
            ports = [int(p) for p in str(args.ports).split(",") if p.strip()]
            result = await rig.run_scenario(
                "precheck", ports=ports, continuity=args.continuity
            )
            _print_result(result)
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, [result])
            return 3 if result.blocked else (0 if result.ok else 1)
        if args.command == "concurrent":
            ports = [int(p) for p in str(args.ports).split(",") if p.strip()]
            result = await rig.run_scenario(
                "concurrent_talk",
                ports=ports,
                talk_seconds=args.talk,
                audio=not args.no_audio,
            )
            _print_result(result)
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, [result])
            return 3 if result.blocked else (0 if result.ok else 1)
        if args.command == "trunk":
            scenario = "trunk_outbound" if args.name in ("sip_out", "pri_out") else "trunk_inbound"
            extra = {"trunk": args.name}
            if args.callee:
                extra["callee"] = args.callee
            result = await rig.run_scenario(
                scenario, args.port,
                talk_seconds=args.talk, audio=not args.no_audio, **extra,
            )
            _print_result(result)
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, [result])
            return 3 if result.blocked else (0 if result.ok else 1)
        if args.command == "dtmf":
            result = await rig.run_scenario("dtmf_probe", args.port)
            _print_result(result)
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, [result])
            return 3 if result.blocked else (0 if result.ok else 1)
        if args.command == "suite":
            ports = [int(p) for p in str(args.ports).split(",") if p.strip()]
            results: list[RigResult] = []
            scenarios = SCENARIOS + (SLOW_SCENARIOS if args.include_slow else [])
            for scenario in scenarios:
                for port in ports:
                    extra = {}
                    if scenario in ("trunk_outbound", "trunk_inbound"):
                        # 需要显式 trunk；无配置则标记 blocked，不中断整套
                        cfg = get_rig_config()
                        trunks = getattr(cfg, "trunks", None) or {}
                        candidates = [k for k, v in trunks.items() if (v or {}).get("direction") == ("out" if scenario == "trunk_outbound" else "in")]
                        if not candidates:
                            from app.services.analog_loop.rig import RigResult as _RR
                            r = _RR(scenario=scenario, port=port)
                            r.blocked = True
                            r.blocked_reason = "no trunk configured in analog_rig.yaml"
                            r.add("trunk_config", False, r.blocked_reason)
                            _print_result(r)
                            results.append(r)
                            continue
                        extra["trunk"] = candidates[0]
                    try:
                        result = await rig.run_scenario(
                            scenario,
                            port,
                            talk_seconds=args.talk,
                            audio=not args.no_audio,
                            **extra,
                        )
                    except Exception as exc:
                        from app.services.analog_loop.rig import RigResult as _RR
                        result = _RR(scenario=scenario, port=port, error=f"{type(exc).__name__}: {exc}")
                        result.add("exception", False, result.error)
                    _print_result(result)
                    results.append(result)
            passed = sum(1 for r in results if r.ok)
            blocked = sum(1 for r in results if r.blocked)
            print(f"\n{passed}/{len(results)} passed, {blocked} blocked")
            if args.evidence_dir:
                _write_evidence(args.evidence_dir, results)
            return 0 if passed + blocked == len(results) and passed > 0 else 1
        raise SystemExit(2)
    finally:
        await rig.stop()


def _write_evidence(directory: str, results: list[RigResult]) -> None:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = path / f"analog-rig-{stamp}.json"
    out.write_text(
        json.dumps(
            {
                "generated_at": stamp,
                "results": [r.as_dict() for r in results],
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"evidence: {out}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=None, help="设备 IP（默认取 analog_rig.yaml）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("selfcheck", help="拓扑/号码/注册/线路状态自检")
    sub.add_parser("cleanup", help="清场")

    run = sub.add_parser("run", help="执行单个场景")
    run.add_argument("scenario", choices=SCENARIOS + SLOW_SCENARIOS)
    run.add_argument("--port", type=int, default=0)
    run.add_argument("--talk", type=float, default=3.0, help="通话保持秒数")
    run.add_argument("--no-audio", action="store_true")
    run.add_argument("--evidence-dir", default="")
    run.add_argument("--trunk", default="", help="中继名（trunk_outbound/trunk_inbound，见 config/analog_rig.yaml trunks）")
    run.add_argument("--callee", default="", help="入局被叫号码（默认 FXS 号码）")
    run.add_argument("--matrix", default="", help="汇接矩阵：sip_pri / pri_pri")
    run.add_argument("--answer-target", default="fxs", choices=["fxs", "ip"], help="入局应答侧：FXS 环回或本局 IP 用户")
    run.add_argument("--subject-kind", default="", choices=["", "ip", "fxs"], help="前转主体类型")
    run.add_argument("--mode", default="", choices=["", "unconditional", "no_answer", "busy"], help="前转模式")
    run.add_argument("--target-kind", default="", choices=["", "fxs", "ip", "pri", "tup", "isup", "no1", "sip"], help="前转目标类型")
    run.add_argument("--in-prefix", default="", help="PRI 入局信令前缀（35/31/32/33）")
    run.add_argument("--out-trunk", default="", help="汇接出局中继（pri_out/tup_out/isup_out/no1_out）")

    precheck = sub.add_parser("precheck", help="前置快检（可选内置用户线测试）")
    precheck.add_argument("--ports", default="0,1,2,3,4,5,6,7,8,9")
    precheck.add_argument("--continuity", action="store_true", help="逐口摘机 + 内置线测连续性探针")
    precheck.add_argument("--evidence-dir", default="")

    concurrent = sub.add_parser("concurrent", help="10 路并发通话 + 串音")
    concurrent.add_argument("--ports", default="0,1,2,3,4,5,6,7,8,9")
    concurrent.add_argument("--talk", type=float, default=3.0)
    concurrent.add_argument("--no-audio", action="store_true")
    concurrent.add_argument("--evidence-dir", default="")

    trunk = sub.add_parser("trunk", help="FXS 终端 → 数字/SIP 中继 出入局真机验证")
    trunk.add_argument("name", choices=["sip_out", "sip_in", "pri_out", "pri_in"])
    trunk.add_argument("--port", type=int, default=0)
    trunk.add_argument("--talk", type=float, default=3.0)
    trunk.add_argument("--no-audio", action="store_true")
    trunk.add_argument("--callee", default="", help="入局被叫号码（默认 FXS 号码）")
    trunk.add_argument("--evidence-dir", default="")

    dtmf = sub.add_parser("dtmf", help="通话中 DTMF 能力探测")
    dtmf.add_argument("--port", type=int, default=0)
    dtmf.add_argument("--evidence-dir", default="")

    suite = sub.add_parser("suite", help="批量执行核心场景")
    suite.add_argument("--ports", default="0")
    suite.add_argument("--talk", type=float, default=3.0)
    suite.add_argument("--no-audio", action="store_true")
    suite.add_argument("--include-slow", action="store_true", help="包含久叫无应答（约 70s/口）")
    suite.add_argument("--evidence-dir", default="")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("ANALOG_RIG_LOG", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI 顶层
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
