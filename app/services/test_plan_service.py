"""测试方案服务——用例包组织 / 解析 / 执行投递

设计文档: docs/design/test-plan-design.md

resolve 规则（v1 冻结）：
1. 静态列表按 seq 顺序保留（按 DB id 去重，重复提交保留首次）；
2. 动态筛选结果追加（排除已在静态列表中的用例）；
3. 已废弃用例一律排除（静态侧排除并告警，动态侧查询即排除）；
4. 未激活（草稿/评审中）保留但记 warning（worker 会记 SKIPPED，评审流程可见）。
"""

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.models.test_case import CaseStatus, CaseType, Module, Priority, TestCase
from app.models.test_plan import PlanStatus, TestPlan, generate_plan_id
from app.services.execution_service import SubmittedExecution

if TYPE_CHECKING:
    from app.repositories import Repositories

logger = logging.getLogger(__name__)

_VALID_FILTER_KEYS = {"modules", "priorities", "case_types", "keyword", "statuses"}
_INACTIVE_STATUSES = {CaseStatus.DRAFT.value, CaseStatus.REVIEW.value}
_PLAN_STATUSES = {s.value for s in PlanStatus}


@dataclass
class PlanResolution:
    """方案解析结果（preview/run 共用）"""

    case_ids: list[int] = field(default_factory=list)
    cases: list[TestCase] = field(default_factory=list)
    static_ids: list[int] = field(default_factory=list)
    dynamic_ids: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    by_module: dict[str, int] = field(default_factory=dict)
    by_priority: dict[str, int] = field(default_factory=dict)


class TestPlanService:
    """测试方案：CRUD + 用例包维护 + 解析 + 执行投递"""

    def __init__(self, repos: "Repositories", submit: Callable[..., Any]):
        """
        Args:
            repos: Repositories 容器
            submit: ExecutionService.submit（API 层注入，签名含 plan_id/device_id）
        """
        self._repos = repos
        self._submit = submit

    # ------------------------------------------------------------------
    # 校验
    # ------------------------------------------------------------------

    @staticmethod
    def validate_dynamic_filter(dynamic_filter: Optional[dict]) -> Optional[dict]:
        """dynamic_filter 白名单校验：未知键/非法枚举值直接拒绝（防 500 化 DB 错误）。"""
        if dynamic_filter is None:
            return None
        if not isinstance(dynamic_filter, dict):
            raise InvalidInputError("dynamic_filter 必须为对象")
        unknown = sorted(set(dynamic_filter) - _VALID_FILTER_KEYS)
        if unknown:
            raise InvalidInputError(
                f"dynamic_filter 含未知字段 {unknown}，可用字段: {sorted(_VALID_FILTER_KEYS)}"
            )
        checks = (
            ("modules", Module),
            ("priorities", Priority),
            ("case_types", CaseType),
            ("statuses", CaseStatus),
        )
        for key, enum_cls in checks:
            values = dynamic_filter.get(key)
            if values is None:
                continue
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise InvalidInputError(f"dynamic_filter.{key} 必须为字符串数组")
            valid = {e.value for e in enum_cls}
            bad = [v for v in values if v not in valid]
            if bad:
                raise InvalidInputError(
                    f"dynamic_filter.{key} 含非法值 {bad}，可用值: {sorted(valid)}"
                )
        keyword = dynamic_filter.get("keyword")
        if keyword is not None and not isinstance(keyword, str):
            raise InvalidInputError("dynamic_filter.keyword 必须为字符串")
        if dynamic_filter.get("statuses") and CaseStatus.DEPRECATED.value in dynamic_filter["statuses"]:
            raise InvalidInputError("dynamic_filter.statuses 不允许包含已废弃（已废弃用例一律不执行）")
        return dynamic_filter

    async def _validate_device_id(self, device_id: Optional[int]) -> None:
        if device_id is None:
            return
        if not isinstance(device_id, int) or device_id <= 0:
            raise InvalidInputError("device_id 必须为正整数")
        device = await self._repos.device.get(device_id)
        if not device:
            raise InvalidInputError(f"设备 {device_id} 不存在")

    async def _resolve_case_items(self, items: list) -> list[dict]:
        """case_items → [{test_case_id, seq, note}]；存在性与去重校验。

        接受 case_id（业务串）或 test_case_id（DB int）；按 DB id 去重，重复保留首次。
        """
        if not isinstance(items, list):
            raise InvalidInputError("case_items 必须为数组")
        resolved: list[dict] = []
        seen: dict[int, int] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise InvalidInputError(f"case_items[{index}] 必须为对象")
            case: Optional[TestCase] = None
            if item.get("test_case_id") is not None:
                case = await self._repos.test_case.get(int(item["test_case_id"]))
                if not case:
                    raise InvalidInputError(f"case_items[{index}] 用例 ID {item['test_case_id']} 不存在")
            elif item.get("case_id"):
                case = await self._repos.test_case.get_by_case_id_str(str(item["case_id"]))
                if not case:
                    raise InvalidInputError(f"case_items[{index}] 用例 {item['case_id']} 不存在")
            else:
                raise InvalidInputError(f"case_items[{index}] 缺少 case_id 或 test_case_id")
            if case.id in seen:
                raise InvalidInputError(
                    f"case_items[{index}] 用例 {case.case_id} 重复提交"
                    f"（首次出现在位置 {seen[case.id] + 1}）"
                )
            seen[case.id] = len(resolved)
            resolved.append({
                "test_case_id": case.id,
                "seq": index + 1,
                "note": item.get("note") or None,
            })
        return resolved

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    async def create(self, data: dict) -> TestPlan:
        """创建方案（可带静态用例包）。"""
        name = (data.get("name") or "").strip()
        if not name:
            raise InvalidInputError("name 必填且非空")
        plan_id = (data.get("plan_id") or "").strip() or generate_plan_id()
        if await self._repos.test_plan.get_by_plan_id_str(plan_id):
            raise ConflictError(f"方案 ID '{plan_id}' 已存在")
        await self._validate_device_id(data.get("device_id"))
        dynamic_filter = self.validate_dynamic_filter(data.get("dynamic_filter"))
        status = data.get("status") or PlanStatus.DRAFT.value
        if status not in _PLAN_STATUSES:
            raise InvalidInputError(f"status 非法：{status}，可用值: {[s.value for s in PlanStatus]}")

        case_items = data.get("case_items") or []
        resolved_items = await self._resolve_case_items(case_items) if case_items else []

        plan = await self._repos.test_plan.create(
            plan_id=plan_id,
            name=name,
            objective=data.get("objective"),
            dynamic_filter=dynamic_filter,
            device_id=data.get("device_id"),
            execution_config=data.get("execution_config") or None,
            status=PlanStatus(status),
            designer=data.get("designer"),
            remark=data.get("remark"),
        )
        if resolved_items:
            await self._repos.test_plan.replace_cases(plan.id, resolved_items)
        await self._repos.session.commit()
        # 重取（selectin 预载 cases/device）：新对象上的未加载关系在 async 会话里
        # 同步 lazy load 会触发 MissingGreenlet，返回前必须换可安全序列化的实例。
        return await self.get_by_plan_id(plan.plan_id)

    async def _require_plan(self, plan_id: str) -> TestPlan:
        plan = await self._repos.test_plan.get_by_plan_id_str(plan_id)
        if not plan:
            raise NotFoundError(f"方案 {plan_id} 不存在")
        return plan

    async def update(self, plan_id: str, data: dict) -> TestPlan:
        """更新方案元数据/筛选/状态（不动静态用例包，用 PUT /cases/{plan_id} 单独维护）。"""
        if not data:
            raise InvalidInputError("没有需要更新的字段")
        plan = await self._require_plan(plan_id)
        if "name" in data and not (data.get("name") or "").strip():
            raise InvalidInputError("name 不能为空")
        if "device_id" in data:
            await self._validate_device_id(data.get("device_id"))
        if "dynamic_filter" in data:
            plan.dynamic_filter = self.validate_dynamic_filter(data.get("dynamic_filter"))
        if "status" in data and data.get("status"):
            if data["status"] not in _PLAN_STATUSES:
                raise InvalidInputError(f"status 非法：{data['status']}")
            plan.status = PlanStatus(data["status"])
        for key in ("name", "objective", "designer", "remark", "device_id", "execution_config"):
            if key in data:
                setattr(plan, key, data.get(key))
        await self._repos.session.commit()
        return await self.get_by_plan_id(plan.plan_id)

    async def set_cases(self, plan_id: str, items: list) -> int:
        """全量替换静态用例包，返回用例数。"""
        plan = await self._require_plan(plan_id)
        resolved_items = await self._resolve_case_items(items)
        await self._repos.test_plan.replace_cases(plan.id, resolved_items)
        await self._repos.session.commit()
        return len(resolved_items)

    async def delete(self, plan_id: str) -> None:
        """删除方案（级联清静态用例包）。"""
        deleted = await self._repos.test_plan.delete_by_plan_id_str(plan_id)
        if not deleted:
            raise NotFoundError(f"方案 {plan_id} 不存在")
        await self._repos.session.commit()

    async def get_by_plan_id(self, plan_id: str) -> TestPlan:
        return await self._require_plan(plan_id)

    async def list_plans(self, page: int = 1, page_size: int = 20,
                         status: Optional[str] = None, keyword: Optional[str] = None):
        return await self._repos.test_plan.list_plans(page=page, page_size=page_size,
                                                      status=status, keyword=keyword)

    # ------------------------------------------------------------------
    # 解析与执行
    # ------------------------------------------------------------------

    async def resolve(self, plan: TestPlan) -> PlanResolution:
        """静态+动态合并解析（规则见模块 docstring）。"""
        resolution = PlanResolution()
        static_by_id: dict[int, TestCase] = {}
        for link in sorted(plan.cases, key=lambda c: (c.seq, c.id)):
            case = link.test_case
            if case is None:
                resolution.warnings.append(f"静态用例 DB id={link.test_case_id} 不存在，已忽略")
                continue
            if case.status == CaseStatus.DEPRECATED:
                resolution.warnings.append(
                    f"静态用例 {case.case_id} 已废弃，已从方案中排除"
                )
                continue
            if case.status and case.status.value in _INACTIVE_STATUSES:
                resolution.warnings.append(
                    f"静态用例 {case.case_id} 状态为 {case.status.value}（未激活），"
                    "执行时将被记为 SKIPPED"
                )
            static_by_id[case.id] = case
            resolution.static_ids.append(case.id)

        dynamic_cases = await self._repos.test_plan.resolve_dynamic_cases(plan.dynamic_filter)
        for case in dynamic_cases:
            if case.id in static_by_id:
                continue
            static_by_id[case.id] = case
            resolution.dynamic_ids.append(case.id)

        # 执行顺序：静态在前（seq 序），动态按模块/用例 ID 追加
        ordered = [static_by_id[cid] for cid in resolution.static_ids]
        ordered.extend(static_by_id[cid] for cid in resolution.dynamic_ids)
        resolution.cases = ordered
        resolution.case_ids = [c.id for c in ordered]

        for case in ordered:
            module_key = case.module.value if case.module else "未知"
            priority_key = case.priority.value if case.priority else "未知"
            resolution.by_module[module_key] = resolution.by_module.get(module_key, 0) + 1
            resolution.by_priority[priority_key] = resolution.by_priority.get(priority_key, 0) + 1
        if not ordered:
            resolution.warnings.append("方案解析结果为空（无静态用例且动态筛选无命中）")
        return resolution

    async def run(
        self,
        plan_id: str,
        device_id: Optional[int] = None,
        notes: Optional[str] = None,
        triggered_by: Optional[str] = None,
    ) -> SubmittedExecution:
        """解析方案并投递执行（复用执行管线，TestExecution 记录 plan_id）。"""
        plan = await self.get_by_plan_id(plan_id)
        resolution = await self.resolve(plan)
        if not resolution.case_ids:
            raise InvalidInputError(
                f"方案 {plan_id} 解析结果为空，无可执行用例"
                "（请添加静态用例或调整 dynamic_filter）"
            )
        if device_id is not None:
            await self._validate_device_id(device_id)
        effective_device_id = device_id if device_id is not None else plan.device_id
        submitted = await self._submit(
            resolution.case_ids,
            device_id=effective_device_id,
            triggered_by=triggered_by or "plan",
            notes=notes or f"TestPlan {plan.plan_id} ({plan.name})",
            plan_id=plan.plan_id,
        )
        logger.info(
            f"Plan {plan.plan_id} run submitted: batch={submitted.batch_id} "
            f"cases={submitted.total_cases} (static={len(resolution.static_ids)} "
            f"dynamic={len(resolution.dynamic_ids)})"
        )
        return submitted
