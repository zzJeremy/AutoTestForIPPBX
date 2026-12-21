"""设备配置生效验证器（verify_method「设备配置」）。

判据来源（WEB 网管修改后的生效检查，依据 shared-knowledge-base 项目记忆与
references/ippbx_database_design.md）：
1. **号码生效**：用例主叫/被叫号码在设备 ippbx 库 ``num_list`` 存在、
   ``num_attribute.is_blockd=0``、能关联到非空密码的 ``num_account``（即网管
   开通号码后底层落库正确）；
2. **业务生效**：verify_points 中出现机器可读判据
   ``num_business(号码,业务ID[,期望值])`` 时，逐条比对 ``num_business`` 实际
   开通状态（业务编号 15=无条件前转/16=无应答前转/17=遇忙前转）。

上下文 ``device_db`` 由验证执行器按用例绑定设备解析（连接参数，不含明文回显）；
不可用时按 policy 判 skipped/inconclusive，不得伪装通过。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from app.services.verifiers.base import BaseVerifier, VerifyResult

# verify_points 中的机器可读判据：num_business(633000,15) / num_business(633000,15,666666)
_NUM_BUSINESS_PATTERN = re.compile(
    r"num_business\s*\(\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([^)]*?)\s*)?\)"
)

_TRUNK_INTERFACES = {"FXO环路中继", "E1数字中继", "SIP中继", "无"}
_TRUNK_MODULES = {"中继对接", "路由呼叫"}


def _number_roles_to_check(test_case) -> tuple[bool, bool]:
    """返回 (是否校验主叫本局生效, 是否校验被叫本局生效)。

    - 入局中继：主叫外部、被叫本局；
    - 出局：主叫本局、被叫外部字冠；
    - 汇接：双方外部，都不查本局（交给 SIP/CDR 判据）；
    - 普通本局用例：主/被叫都校验。
    """
    module = getattr(test_case, "module", None)
    module_value = str(getattr(module, "value", module) or "")
    direction = getattr(test_case, "trunk_direction", None)
    direction_value = str(getattr(direction, "value", direction) or "")
    caller_interface = getattr(test_case, "caller_interface", None)
    caller_interface_value = str(getattr(caller_interface, "value", caller_interface) or "")
    callee_interface = getattr(test_case, "callee_interface", None)
    callee_interface_value = str(getattr(callee_interface, "value", callee_interface) or "")

    if direction_value == "入局":
        return False, True
    if direction_value == "出局":
        return True, False
    if direction_value == "汇接":
        return False, False
    if module_value in _TRUNK_MODULES:
        return (
            caller_interface_value not in _TRUNK_INTERFACES,
            callee_interface_value not in _TRUNK_INTERFACES,
        )
    return True, True


class DeviceConfigVerifier(BaseVerifier):
    name = "设备配置"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        caller = str(context.get("caller_number") or "").strip()
        callee = str(context.get("callee_number") or "").strip()
        db_params = context.get("device_db") or {}
        test_case = context.get("test_case")
        check_caller, check_callee = (
            _number_roles_to_check(test_case) if test_case is not None else (True, True)
        )
        business_matches = list(
            _NUM_BUSINESS_PATTERN.finditer(str(context.get("verify_points") or ""))
        )
        has_number_check = any((
            caller and check_caller,
            callee and check_callee,
        ))
        if not has_number_check and not business_matches:
            # 号码为空（或按中继方向都不需要查本局）且没有机器判据时，设备配置
            # 验证本用例不适用；应在查询凭据/DB 之前 neutral skip。
            return self._skip(
                "设备配置验证跳过（无可执行的配置判据："
                "号码为空且 verify_points 无 num_business 判据）",
                reason="not_applicable",
                checks=[],
            )

        if not db_params:
            message = "设备数据库凭据不可用（未配置 db_user/密码或解密失败），无法做配置生效判据"
            if policy == "lenient":
                return self._skip(message)
            return self._inconclusive(message)

        checks: list[dict[str, Any]] = []
        for label, number, should_check in (
            ("主叫", caller, check_caller),
            ("被叫", callee, check_callee),
        ):
            if not number or not should_check:
                continue
            row = await self._check_number_registration(db_params, number)
            checks.append({
                "judge": "number_registration",
                "label": label,
                "number": number,
                "found": row is not None,
                "detail": row,
            })

        for match in business_matches:
            number, business_id, expected_value = match.group(1), int(match.group(2)), match.group(3)
            result = await self._verify_business(
                db_params,
                number,
                business_id,
                expected_value.strip() if expected_value else None,
            )
            checks.append({"judge": "num_business", **result})

        if not checks:
            return self._skip(
                "无可执行的配置判据（号码为空且 verify_points 无 num_business 判据）",
                reason="not_applicable",
                checks=[],
            )

        failed = [check for check in checks if not check.get("ok", check.get("found", False))]
        if failed:
            detail = "；".join(
                f"{check.get('label') or ''}{check.get('number', '')}"
                f"{'未开通' if check.get('judge') == 'num_business' else '号码未生效'}"
                for check in failed
            )
            return self._fail(f"设备配置生效判据未通过: {detail}", checks=checks)
        return self._result(
            "passed", f"设备配置生效判据通过（{len(checks)} 项）", {"checks": checks}
        )

    @staticmethod
    async def _check_number_registration(db_params: dict, number: str) -> Optional[dict]:
        from app.services import device_access

        return await device_access.db_get_number_registration(db_params, number)

    @staticmethod
    async def _verify_business(
        db_params: dict,
        number: str,
        business_id: int,
        expected_value: Optional[str],
    ) -> dict[str, Any]:
        from app.services import device_access

        return await device_access.db_verify_business(
            db_params,
            number=number,
            business_id=business_id,
            expected_enable=True,
            expected_value=expected_value,
        )
