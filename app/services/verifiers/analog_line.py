"""模拟线路（FXS/FXO 环回）验证器。

判定对象是 ``analog_rig`` 步骤写入 ``device_config["analog_line"]`` 的证据：

1. **状态序列**（主判据）：按场景独立复核 ``state_line`` 转场，不直接相信执行器的
   ``checks``——例如被叫场景必须出现 FXS ``2(振铃) → 3(通话) → 0(空闲)``，
   主叫场景必须出现 ``1(摘机) → 3(通话) → 0``；
2. **成对一致**：FXO 侧必须同步进入通话（两通呼叫靠铜线耦合）；
3. **并发/串音**：10 路同时通话，每口不同频率，互不串扰；
4. **音频**：有录音证据时复核 1 kHz 能量占比（证明 A/D-D/A 通路）。

缺少证据时返回 skipped（不假绿）；``blocked=true`` 的场景（设备能力不支持，
如通话中 DTMF）整体跳过，不计失败；有证据但序列/音频不满足返回 failed。
"""

from __future__ import annotations

from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult

# 场景 -> (FXS 线期望子序列, FXO 线期望子序列, 是否必须回到空闲)
SCENARIO_EXPECTATIONS: dict[str, tuple[list[int], list[int], bool]] = {
    "fxs_inbound_answer": ([2, 3], [3], True),
    "fxs_inbound_callee_hangup": ([2, 3, 0], [0], True),
    "fxs_outbound_dial": ([1, 3], [1, 3], True),
    "caller_cancel": ([2, 0], [0], True),
    "fxs_inbound_no_answer": ([2, 0], [], True),
    # FXS 终端经数字/SIP 中继出局（模型 B）；数字/SIP 中继入局 FXS（模型 A）；
    # IP→FXS 本局环回；PRI 入局→FXS。
    "trunk_outbound": ([1, 3], [1, 3], True),
    "trunk_inbound": ([2, 3], [3], True),
    "ip_to_fxs": ([2, 3], [3], True),
    "pri_in": ([2, 3], [3], True),
}

# 不以 FXS/FXO 线路状态为主要判据的场景：以 rig 硬检查 + CDR 证据判定。
EVIDENCE_ONLY_SCENARIOS = frozenset({
    "ip_pri_out", "sip_in_ip", "tandem", "three_party", "call_forward",
})

TONE_MIN_RATIO = 0.20


def _as_sequence(transitions: dict, line: Any) -> list[int]:
    seq = (transitions or {}).get(str(line)) or []
    out: list[int] = []
    for item in seq:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                out.append(int(item[1]))
            except (TypeError, ValueError):
                continue
    return out


def _hard_failures(checks: list[dict] | None) -> list[dict]:
    return [check for check in checks or [] if not check.get("ok") and not check.get("soft")]


def _contains_subsequence(seq: list[int], wanted: list[int]) -> bool:
    if not wanted:
        return True
    index = 0
    for value in seq:
        if value == wanted[index]:
            index += 1
            if index == len(wanted):
                return True
    return False


class AnalogLineVerifier(BaseVerifier):
    name = "analog_line"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        evidence = context.get("analog_line")
        if not evidence:
            device_config = context.get("device_config") or {}
            if isinstance(device_config, dict):
                evidence = device_config.get("analog_line")
        if not evidence:
            return self._skip(
                "模拟线路验证跳过（未采集到环回证据）", reason="evidence_unavailable"
            )
        results = evidence if isinstance(evidence, list) else [evidence]
        results = [result for result in results if isinstance(result, dict) and result]
        if not results:
            return self._skip("模拟线路验证跳过（证据为空）")

        failures: list[str] = []
        details: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        for result in results:
            scenario = str(result.get("scenario") or "")
            port = result.get("port")
            if result.get("blocked"):
                blocked.append(
                    {
                        "scenario": scenario,
                        "port": port,
                        "reason": result.get("blocked_reason") or "",
                    }
                )
                continue
            if result.get("error"):
                failures.append(f"port {port} {scenario}: 执行错误 {result['error']}")
            evidence_data = result.get("evidence") or {}
            transitions = evidence_data.get("transitions") or {}

            if scenario == "precheck":
                for check in _hard_failures(result.get("checks")):
                    detail = str(check.get("detail") or "")[:160]
                    failures.append(f"precheck: {check.get('name')} {detail}")
                details.append(
                    {
                        "scenario": scenario,
                        "checks": result.get("checks") or [],
                    }
                )
                continue

            if scenario == "concurrent_talk":
                failures.extend(self._check_concurrent(result, evidence_data, transitions))
                details.append(
                    {
                        "scenario": scenario,
                        "ports": evidence_data.get("ports") or [],
                        "crosstalk": evidence_data.get("crosstalk") or [],
                    }
                )
                continue

            fxs_line = evidence_data.get("fxs_line")
            fxo_line = evidence_data.get("fxo_line")
            if scenario in EVIDENCE_ONLY_SCENARIOS or (
                scenario == "pri_in" and evidence_data.get("answer_target") == "ip"
            ):
                # 无本地 FXS/FXO 线路转场：以 rig 硬检查为准（CDR 为软证据）
                hard_bad = _hard_failures(result.get("checks"))
                if hard_bad:
                    failures.append(
                        f"port {port} {scenario}: " + "; ".join(
                            f"{c.get('name')} {c.get('detail')}" for c in hard_bad[:4]
                        )
                    )
                detail_item = {
                    "scenario": scenario,
                    "port": port,
                    "checks": result.get("checks") or [],
                    "cdr": evidence_data.get("cdr"),
                }
                # 保留 FWD 等场景的段级耗时证据（门 D 实测输入；不影响判定）。
                phase_timings = evidence_data.get("phase_timings")
                if isinstance(phase_timings, dict) and phase_timings:
                    detail_item["phase_timings"] = dict(phase_timings)
                cleanup_timings = evidence_data.get("cleanup_timings")
                if isinstance(cleanup_timings, dict) and cleanup_timings:
                    detail_item["cleanup_timings"] = dict(cleanup_timings)
                details.append(detail_item)
                continue
            item = {
                "scenario": scenario,
                "port": port,
                "fxs_line": fxs_line,
                "fxo_line": fxo_line,
                "checks": result.get("checks") or [],
            }
            phase_timings = evidence_data.get("phase_timings")
            if isinstance(phase_timings, dict) and phase_timings:
                item["phase_timings"] = dict(phase_timings)
            cleanup_timings = evidence_data.get("cleanup_timings")
            if isinstance(cleanup_timings, dict) and cleanup_timings:
                item["cleanup_timings"] = dict(cleanup_timings)
            if fxs_line is None or fxo_line is None:
                failures.append(f"port {port} {scenario}: 缺少成对线路状态证据")
                details.append(item)
                continue
            expectation = SCENARIO_EXPECTATIONS.get(scenario)
            if expectation is None:
                failures.append(f"port {port}: 未知场景 {scenario}")
                details.append(item)
                continue
            fxs_wanted, fxo_wanted, must_idle = expectation
            fxs_seq = _as_sequence(transitions, fxs_line)
            fxo_seq = _as_sequence(transitions, fxo_line)
            item["fxs_states"] = fxs_seq
            item["fxo_states"] = fxo_seq
            if not _contains_subsequence(fxs_seq, fxs_wanted):
                failures.append(
                    f"port {port} {scenario}: FXS 线 {fxs_line} 状态序列 {fxs_seq} 未包含期望 {fxs_wanted}"
                )
            if fxo_wanted and not _contains_subsequence(fxo_seq, fxo_wanted):
                failures.append(
                    f"port {port} {scenario}: FXO 线 {fxo_line} 状态序列 {fxo_seq} 未包含期望 {fxo_wanted}"
                )
            if must_idle:
                if not fxs_seq or fxs_seq[-1] != 0:
                    failures.append(f"port {port} {scenario}: FXS 线 {fxs_line} 未回到空闲（{fxs_seq}）")
                if fxo_seq and fxo_seq[-1] != 0:
                    failures.append(f"port {port} {scenario}: FXO 线 {fxo_line} 未回到空闲（{fxo_seq}）")

            for key in ("audio_uplink", "audio_downlink"):
                audio = (result.get("evidence") or {}).get(key)
                if not isinstance(audio, dict):
                    continue
                ratio = float(audio.get("ratio") or 0)
                item[key] = audio
                if ratio < TONE_MIN_RATIO:
                    failures.append(
                        f"port {port} {scenario}: {key} 1kHz 能量占比 {ratio:.3f} < {TONE_MIN_RATIO}"
                    )
            details.append(item)

        if failures:
            return self._fail(
                "；".join(failures[:6]) + ("…" if len(failures) > 6 else ""),
                results=details,
                blocked=blocked,
                failures=failures,
            )
        if blocked and len(blocked) == len(results):
            return self._skip(
                "模拟线路验证跳过（设备/拓扑能力不支持："
                + ", ".join(f"{item['scenario']}" for item in blocked)
                + "）",
                blocked=blocked,
            )
        message = f"模拟线路验证通过（{len(results) - len(blocked)} 个场景"
        if blocked:
            message += f"，{len(blocked)} 个 blocked"
        return self._result("passed", message + "）", {"results": details, "blocked": blocked})

    @staticmethod
    def _check_concurrent(result: dict, evidence: dict, transitions: dict) -> list[str]:
        failures: list[str] = []
        ports = evidence.get("ports") or []
        if not ports:
            return ["concurrent_talk: 缺少端口证据"]
        simultaneous = evidence.get("simultaneous") or {}
        fxs_states = simultaneous.get("fxs") or {}
        fxo_states = simultaneous.get("fxo") or {}
        for port in ports:
            fxs_line = port.get("fxs_line")
            fxo_line = port.get("fxo_line")
            if fxs_states.get(str(fxs_line)) != 3:
                failures.append(f"并发: 端口 {port.get('index')} FXS 线 {fxs_line} 未同时通话")
            if fxo_states.get(str(fxo_line)) != 3:
                failures.append(f"并发: 端口 {port.get('index')} FXO 线 {fxo_line} 未同时通话")
            fxs_seq = _as_sequence(transitions, fxs_line)
            fxo_seq = _as_sequence(transitions, fxo_line)
            if not _contains_subsequence(fxs_seq, [2, 3]):
                failures.append(
                    f"并发: 端口 {port.get('index')} FXS 序列 {fxs_seq} 未包含 [2, 3]"
                )
            if fxs_seq and fxs_seq[-1] != 0:
                failures.append(f"并发: 端口 {port.get('index')} FXS 未回空闲（{fxs_seq}）")
            if fxo_seq and fxo_seq[-1] != 0:
                failures.append(f"并发: 端口 {port.get('index')} FXO 未回空闲（{fxo_seq}）")
        for item in evidence.get("crosstalk") or []:
            if not item.get("ok"):
                failures.append(
                    f"并发串音: 端口 {item.get('port')} 期望 {item.get('expected_freq')}Hz "
                    f"占比 {item.get('expected_ratio')}，串扰比 {item.get('leak_ratio')}"
                )
        return failures
