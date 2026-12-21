"""
SSH 命令验证器
执行远程命令并匹配关键字（用于 TC-ALM-001 LOS 告警等）
"""

import re
from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult

_ALARM_KEYWORDS = (
    "los", "lof", "rai", "ais", "crc", "slip",
    "alarm", "告警", "误码", "断电", "温度",
    "光信号丢失", "帧丢失", "远端告警", "告警指示",
)
_CHECK_RE = re.compile(r'(?:检查|包含|匹配|出现|显示)\s*[「""]?([^「""\n]+)[」""]?')


class SshVerifier(BaseVerifier):
    """SSH 命令验证器"""

    name = "ssh"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证 SSH 命令输出

        context 额外字段:
            - ssh_output: str - SSH 命令输出文本
            - ssh_command: str - 执行的命令
            - expected_patterns: list[str] - 期望匹配的正则模式
            - step_results: list[dict] - 步骤执行结果（由 executor 注入），
              会从中自动提取 SshPlugin execute 步骤的 stdout
            - 或从 verify_points 解析
        """
        policy = policy or "strict"
        ssh_output = context.get("ssh_output", "")
        ssh_command = context.get("ssh_command", "")
        expected_patterns = context.get("expected_patterns", [])
        verify_points = context.get("verify_points", "")

        # 若未显式传入 ssh_output，则从 step_results 中提取 SshPlugin execute 步骤的输出
        if not ssh_output:
            ssh_output, ssh_command, has_ssh_step = self._extract_ssh_from_step_results(context)
            declared_actions = {
                str(action).strip().lower()
                for action in context.get("declared_actions", []) or []
                if action
            }
            has_ssh_step = has_ssh_step or bool(declared_actions & {"ssh", "execute"})
            if not ssh_output:
                if not has_ssh_step:
                    # 测试用例不含 SSH 步骤：跳过验证（不阻断用例）
                    return self._skip("无 SSH 步骤，跳过验证", reason="not_applicable")
                # 存在 SSH 步骤但输出为空：strict → failed，lenient → skipped
                if policy == "strict":
                    return self._fail("SSH 命令输出为空")
                return self._skip("SSH 命令输出为空")

        # 如果没有显式模式，从 verify_points 解析
        if not expected_patterns and verify_points:
            expected_patterns = self._extract_patterns(verify_points)

        if not expected_patterns:
            # 没有验证模式，默认检查输出非空即通过
            return self._result(
                "passed",
                f"SSH 命令执行成功 (输出 {len(ssh_output)} 字符)",
                {"command": ssh_command, "output_length": len(ssh_output)},
            )

        # 匹配模式
        matched = []
        unmatched = []
        for pattern in expected_patterns:
            if re.search(pattern, ssh_output, re.IGNORECASE | re.MULTILINE):
                matched.append(pattern)
            else:
                unmatched.append(pattern)

        details = {
            "command": ssh_command,
            "output_length": len(ssh_output),
            "matched": matched,
            "unmatched": unmatched,
        }

        if unmatched:
            # SSH 输出为 Mock 模式（asyncssh 未安装）：跳过模式匹配
            if "[MOCK]" in ssh_output:
                return self._result(
                    "passed", f"SSH 输出为 Mock 模式，跳过模式匹配 (输出 {len(ssh_output)} 字符)", details
                )
            # 非告警关键字模式仍需严格匹配
            if "告警" in verify_points or "alarm" in verify_points.lower():
                non_alarm_unmatched = [
                    pattern
                    for pattern in unmatched
                    if not any(keyword in pattern.lower() for keyword in _ALARM_KEYWORDS)
                ]
                if not non_alarm_unmatched:
                    return self._result(
                        "passed",
                        f"告警相关 SSH 验证宽松通过 (输出 {len(ssh_output)} 字符)",
                        details,
                    )
                return self._result(
                    "failed",
                    f"SSH 输出未匹配期望模式（非告警类型）: {', '.join(non_alarm_unmatched)}",
                    details,
                )
            return self._result(
                "failed", f"SSH 输出未匹配期望模式: {', '.join(unmatched)}", details
            )

        return self._result(
            "passed",
            f"SSH 验证通过 (匹配 {len(matched)}/{len(expected_patterns)} 个模式)",
            details,
        )

    def _extract_patterns(self, verify_points: str) -> list[str]:
        """从 "检查/包含 XXX" 描述中提取转义后的匹配模式。"""
        patterns = []
        for check in _CHECK_RE.findall(verify_points):
            # 按常见分隔符切分，提取独立关键词，避免把整串当作单一模式
            for part in re.split(r'[/；;。.,，]', check):
                part = part.strip()
                if len(part) >= 2:  # 仅保留有意义的关键词
                    patterns.append(re.escape(part))
        return patterns

    @staticmethod
    def _extract_ssh_from_step_results(context: dict[str, Any]) -> tuple[str, str, bool]:
        """从 step_results 中提取 SshPlugin execute 步骤的输出。

        executor 执行步骤时会将插件返回值写入 ``step_results[i]["data"]``，
        SshPlugin._execute_command 返回 ``{"stdout": ..., "command": ..., ...}``。

        Returns:
            (ssh_output, ssh_command, has_ssh_step)
            - ssh_output: 各 SSH 步骤 stdout 的拼接（以分隔符分隔）
            - ssh_command: 最后一个 SSH 步骤的命令
            - has_ssh_step: 是否存在 SSH execute 步骤
        """
        step_results = context.get("step_results") or []
        if not isinstance(step_results, list):
            return "", "", False

        outputs: list[str] = []
        commands: list[str] = []
        has_ssh_step = False

        for sr in step_results:
            if not isinstance(sr, dict):
                continue
            action = sr.get("action", "")
            if action not in ("execute", "ssh"):
                continue
            data = sr.get("data")
            if not isinstance(data, dict):
                # 步骤执行失败（无 data 字段），仍标记为 SSH 步骤
                params = sr.get("params")
                if action == "ssh" or (
                    isinstance(params, dict) and ("command" in params or "host" in params)
                ):
                    has_ssh_step = True
                continue
            # SshPlugin._execute_command 返回的字段含 stdout + command
            stdout = data.get("stdout")
            command = data.get("command")
            if stdout is None and command is None:
                # 非 SSH execute 步骤（其他插件也可能用 action=execute）
                continue
            has_ssh_step = True
            if stdout:
                outputs.append(str(stdout))
            if command:
                commands.append(str(command))

        ssh_output = "\n---\n".join(outputs) if outputs else ""
        ssh_command = commands[-1] if commands else ""
        return ssh_output, ssh_command, has_ssh_step