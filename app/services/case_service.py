"""
测试用例数据的校验、转换与序列化（M10）

原先分散在 app/api/routers/case_crud.py 与 case_import_export.py，两份
_prepare_create_data 完全相同、case_import_export 里还有一份已不再使用的
_validate_case_fields（缺少 exception_scenarios 校验）。现统一到这里，路由只负责
HTTP 参数与响应。

本模块只依赖 models；校验错误用 FieldError 表示，由 API 层转换为响应 schema。
"""

import re
from datetime import datetime
from typing import NamedTuple

from app.models.test_case import (
    AccessMode,
    BoardType,
    CaseStatus,
    CaseType,
    DeviceModel,
    DtmfMode,
    InterfaceType,
    Module,
    Priority,
    ProtocolType,
    TestCase,
    TrunkDirection,
    YesNo,
)


class FieldError(NamedTuple):
    """单个字段的校验错误"""

    field: str
    message: str


# 结构化步骤的存储格式标识（存入 steps JSON 列，不加数据库列）。
# 设计文档: docs/design/structured-steps-design.md
STEPS_STRUCTURED_FORMAT = "structured-v1"


# 枚举类型的字段 → 枚举类
ENUM_FIELDS = {
    "module": Module, "priority": Priority, "case_type": CaseType,
    "device_model": DeviceModel, "board_type": BoardType,
    "caller_interface": InterfaceType, "callee_interface": InterfaceType,
    "trunk_direction": TrunkDirection, "protocol": ProtocolType,
    "access_mode": AccessMode, "dtmf_mode": DtmfMode,
    "is_concurrent": YesNo, "need_capture": YesNo, "status": CaseStatus,
}

# TestCase 真实列（prepare_case_data 过滤模板扩展字段用）；模型定义固定，缓存集合。
_TEST_CASE_COLUMNS = frozenset(TestCase.__table__.columns.keys())


def _validate_enum(value: str, enum_cls, field_name: str) -> list[FieldError]:
    """校验枚举值"""
    errors = []
    if value:
        try:
            enum_cls(value)
        except ValueError:
            valid = [e.value for e in enum_cls]
            errors.append(FieldError(
                field=field_name,
                message=f"无效值 '{value}'，可选: {valid}"
            ))
    return errors


def _value(value, enum_cls):
    """枚举成员 → 字符串值；非枚举原样返回。"""
    return value.value if isinstance(value, enum_cls) else value


def _validate_case_id_format(case_id: str) -> list[FieldError]:
    """校验 case_id 格式"""
    errors = []
    if case_id and not re.match(r"^TC-[A-Z]+-\d{3,}$", case_id):
        errors.append(FieldError(
            field="case_id",
            message=f"格式错误 '{case_id}'，应为 TC-模块缩写-序号，如 TC-CALL-001"
        ))
    return errors


def validate_case_fields(data: dict) -> list[FieldError]:
    """校验用例字段"""
    errors = []

    # case_id 格式
    if data.get("case_id"):
        errors.extend(_validate_case_id_format(data["case_id"]))

    # 必填字段
    required = ["case_id", "case_name", "module", "priority", "case_type",
                "device_model", "caller_interface", "callee_interface",
                "protocol", "access_mode", "status"]
    for field in required:
        if not data.get(field):
            errors.append(FieldError(field=field, message=f"必填字段 '{field}' 缺失"))

    # 枚举校验
    # exception_scenarios 结构校验(可选,若提供须为 dict 列表且每项含必要键)
    exc = data.get("exception_scenarios")
    if exc is not None:
        if not isinstance(exc, list):
            errors.append(FieldError(field="exception_scenarios", message="必须为数组"))
        else:
            for i, item in enumerate(exc):
                if not isinstance(item, dict):
                    errors.append(FieldError(field="exception_scenarios", message=f"第{i+1}项必须为对象"))
                    continue
                for k in ("scenario", "expected_result"):
                    if not str(item.get(k, "")).strip():
                        errors.append(FieldError(field="exception_scenarios", message=f"第{i+1}项缺少 '{k}'"))
    for field, enum_cls in ENUM_FIELDS.items():
        if data.get(field):
            errors.extend(_validate_enum(data[field], enum_cls, field))

    # 结构化步骤浅校验（services 层不能 import engine；词汇表/when 语法等
    # 深度校验由 API 层 case_crud 调 app.engine.step_flow 完成）
    errors.extend(validate_steps_structured_field(data.get("steps_structured")))

    # 日期格式
    for date_field in ["create_date", "update_date"]:
        if data.get(date_field):
            try:
                datetime.strptime(data[date_field], "%Y-%m-%d")
            except ValueError:
                errors.append(FieldError(
                    field=date_field,
                    message=f"日期格式错误 '{data[date_field]}'，应为 YYYY-MM-DD"
                ))

    # 数字字段
    if data.get("timeout_sec") is not None:
        try:
            int(data["timeout_sec"])
        except (ValueError, TypeError):
            errors.append(FieldError(field="timeout_sec", message="必须为数字"))

    if data.get("retry_count") is not None:
        try:
            int(data["retry_count"])
        except (ValueError, TypeError):
            errors.append(FieldError(field="retry_count", message="必须为数字"))

    return errors


def _steps_format(steps, test_steps) -> str:
    """步骤存储格式（供列表区分 可编辑图 / 场景只读 / 文本）。"""
    if isinstance(steps, dict) and steps.get("format"):
        return str(steps["format"])
    if isinstance(steps, list) and steps:
        return "structured-v1"
    return "text" if str(test_steps or "").strip() else "empty"


def case_to_dict(case: TestCase) -> dict:
    """将模型转换为响应字典"""
    return {
        "id": case.id,
        "case_id": case.case_id,
        "case_name": case.case_name,
        "module": _value(case.module, Module),
        "sub_function": case.sub_function,
        "req_product_id": case.req_product_id,
        "req_test_id": case.req_test_id,
        "priority": _value(case.priority, Priority),
        "case_type": _value(case.case_type, CaseType),
        "device_model": _value(case.device_model, DeviceModel),
        "board_type": _value(case.board_type, BoardType),
        "caller_interface": _value(case.caller_interface, InterfaceType),
        "callee_interface": _value(case.callee_interface, InterfaceType),
        "trunk_direction": _value(case.trunk_direction, TrunkDirection),
        "protocol": _value(case.protocol, ProtocolType),
        "access_mode": _value(case.access_mode, AccessMode),
        "dtmf_mode": _value(case.dtmf_mode, DtmfMode),
        "caller_number": case.caller_number,
        "callee_number": case.callee_number,
        "caller_device_id": case.caller_device_id,
        "callee_device_id": case.callee_device_id,
        "precondition": case.precondition,
        "test_steps": case.test_steps,
        "expected_result": case.expected_result,
        "verify_points": case.verify_points,
        "verify_method": case.verify_method,
        "steps_format": _steps_format(getattr(case, "steps", None), getattr(case, "test_steps", None)),
        "scenario_id": case.scenario_id,
        "scenario_version": case.scenario_version,
        "spec_review_status": case.spec_review_status,
        "timeout_sec": case.timeout_sec,
        "retry_count": case.retry_count,
        "is_concurrent": _value(case.is_concurrent, YesNo),
        "need_capture": _value(case.need_capture, YesNo),
        "status": _value(case.status, CaseStatus),
        "designer": case.designer,
        "create_date": case.create_date,
        "update_date": case.update_date,
        "remark": case.remark,
        "exception_scenarios": case.exception_scenarios,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
    }


def prepare_case_data(data: dict) -> dict:
    """准备创建数据，转换枚举值和类型"""
    result = dict(data)
    for field, enum_cls in ENUM_FIELDS.items():
        if field not in result:
            continue
        v = result[field]
        if v is None or v == "":
            result[field] = None
        else:
            try:
                result[field] = enum_cls(v)
            except ValueError:
                result[field] = None

    # 转换整数字段（空串/NULL 统一置 None）
    for int_field in [
        "timeout_sec", "retry_count", "caller_device_id", "callee_device_id",
        "scenario_version", "timeout",
    ]:
        if int_field in result and result[int_field] is not None:
            v = result[int_field]
            if v == "":
                result[int_field] = None
            else:
                try:
                    result[int_field] = int(v)
                except (ValueError, TypeError):
                    result[int_field] = None

    # 转换时间戳字段：JSON 中的日期字符串("YYYY-MM-DD")需转为 datetime，
    # 否则 asyncpg 拒绝把 str 绑给 TIMESTAMP 列（Excel 路径读到的本就是 datetime 对象）。
    for dt_field in ["created_at", "updated_at"]:
        v = result.get(dt_field)
        if isinstance(v, str) and v.strip():
            s = v.strip()
            try:
                if " " in s or "T" in s:
                    result[dt_field] = datetime.fromisoformat(s)
                else:
                    result[dt_field] = datetime.strptime(s, "%Y-%m-%d")
            except ValueError:
                pass

    # 只保留 TestCase 模型真实存在的列，过滤掉 creator 等模板扩展字段，
    # 避免 repository 的 create/update(**data) 收到非法关键字参数。
    result = {k: v for k, v in result.items() if k in _TEST_CASE_COLUMNS}

    return result


def convert_update_enums(update_data: dict) -> dict:
    """更新用例时就地转换枚举字段；空串按 NULL 处理，无效值保持原样。"""
    for field, enum_cls in ENUM_FIELDS.items():
        if field not in update_data:
            continue
        value = update_data[field]
        if value is None:
            continue
        if value == "":
            # 前端编辑表单对未选择的可选枚举会提交空串。PG 枚举列不接受 ""，
            # 这里映射为 NULL；非空列的空串则直接忽略该字段，避免 500。
            column = TestCase.__table__.columns.get(field)
            if column is None or column.nullable:
                update_data[field] = None
            else:
                update_data.pop(field)
            continue
        try:
            update_data[field] = enum_cls(value)
        except ValueError:
            pass
    return update_data


def validate_steps_structured_field(value) -> list[FieldError]:
    """steps_structured 字段浅校验（容器形态与元素类型）。

    深度校验（动作词汇表 / when 语法 / times 语义）依赖 app.engine.step_flow，
    而 services 层按分层规则不允许依赖 engine，故由 API 层（case_crud）完成。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        return [FieldError(field="steps_structured", message="必须为步骤对象数组")]
    errors = []
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            errors.append(FieldError(
                field="steps_structured", message=f"第{i+1}项必须为对象"
            ))
    return errors


def merge_steps_structured(data: dict) -> dict:
    """把 API 字段 steps_structured 包装为 steps 列存储格式（就地修改并返回）。

    存储形态: {"format": "structured-v1", "steps": [...]}，写入现有 steps JSON 列，
    本轮不加数据库列、不改 test_steps 文本（步骤见 docs/design/structured-steps-design.md）。
    非 list 值不写入 steps（类型错误由校验层拦截）。
    """
    value = data.pop("steps_structured", None)
    if isinstance(value, list):
        data["steps"] = {"format": STEPS_STRUCTURED_FORMAT, "steps": value}
    return data


async def attach_device_bindings(
    device_repo, cases: list[dict]
) -> list[dict]:
    """导入场景：把设备名/设备 ID 解析为 caller_device_id / callee_device_id（就地写回）。

    - ``caller_device_name`` / ``callee_device_name`` 按设备管理中的名称精确匹配；
    - 已带 ``caller_device_id`` / ``callee_device_id`` 的用例校验设备存在；
    - 返回错误列表，格式与 testcase_io.validate_cases 一致（row/field/message）。
    """
    errors: list[dict] = []
    name_cache: dict[str, int | None] = {}

    async def _device_id_by_name(name, row: int, field: str) -> int | None:
        key = str(name or "").strip()
        if not key:
            return None
        if key not in name_cache:
            device = await device_repo.get_by_name(key)
            name_cache[key] = device.id if device else None
        device_id = name_cache[key]
        if device_id is None:
            errors.append({
                "row": row,
                "field": field,
                "message": f"设备「{key}」不存在，请先到设备管理添加",
            })
        return device_id

    async def _ensure_device_id(device_id, row: int, field: str) -> int | None:
        try:
            device_id = int(device_id)
        except (TypeError, ValueError):
            errors.append({"row": row, "field": field, "message": f"设备 ID 非法: {device_id}"})
            return None
        device = await device_repo.get(device_id)
        if device is None:
            errors.append({"row": row, "field": field, "message": f"设备 ID {device_id} 不存在"})
            return None
        return device_id

    async def _bind(item: dict, prefix: str, row: int) -> None:
        id_field = f"{prefix}_device_id"
        name_field = f"{prefix}_device_name"
        device_id = item.get(id_field)
        if device_id in (None, ""):
            resolved = await _device_id_by_name(item.pop(name_field, None), row, name_field)
            if resolved is not None:
                item[id_field] = resolved
        else:
            await _ensure_device_id(device_id, row, id_field)
        item.pop(name_field, None)

    for idx, item in enumerate(cases):
        if not isinstance(item, dict):
            continue
        row = idx + 1
        await _bind(item, "caller", row)
        await _bind(item, "callee", row)
    return errors
