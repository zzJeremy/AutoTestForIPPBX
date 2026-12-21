"""
Pydantic v2 Schema 定义
请求和响应模型 — 对齐 32 字段模板

Typed API envelope 约定（F-08 试点，可逐步扩展到其余路由）:
1. 所有 envelope 响应统一用 `ApiResponse[T]`，在路由上声明
   `@router.get(..., response_model=ApiResponse[ConcreteDataModel])`；
   未迁移的旧路由继续使用裸 `ApiResponse`，运行时/JSON 完全兼容。
2. `data` 为具体模型（或 `PageData[ItemModel]` / 具体子类）；模型字段必须
   对齐 repository/service 真实返回结构，不确定的可选/扩展字段使用
   `ConfigDict(extra="allow")`，避免校验时静默丢字段。
3. 路由函数可以继续返回 `ApiResponse(success=True, data=...)`（未参数化）
   或传入模型实例；FastAPI 会按 `response_model` 校验并输出相同的
   `{success, message, data}` JSON 结构。`message` 默认仍为 `"ok"`，
   `data` 缺省为 `None`，以保持旧接口 JSON 不变。
4. 新增类型时优先复用本文件的 `PageData[T]`、错误/状态计数模型；完成后在
   OpenAPI 中确认 200 响应引用 `ApiResponse_<Model>_` 且 `data` 指向具体模型。
"""

from datetime import datetime
from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field

ResponseT = TypeVar("ResponseT")
PageItemT = TypeVar("PageItemT")

# ---- 通用 Schema ----

class ApiResponse(BaseModel, Generic[ResponseT]):
    """通用 API 响应 envelope（泛型试点；裸 ApiResponse 保持旧 Any 语义）"""
    success: bool = True
    message: Optional[str] = "ok"
    data: Optional[ResponseT] = None


class PageData(BaseModel, Generic[PageItemT]):
    """统一分页响应 data 结构（items/total/page/page_size）"""
    items: list[PageItemT]
    total: int
    page: int
    page_size: int


class DropdownGroup(BaseModel):
    """用例下拉选项分组"""
    key: str
    label: str
    options: list[str]


class CaseDropdownsData(BaseModel):
    """GET /api/case/dropdowns 的 data"""
    groups: list[DropdownGroup]


# ---- 测试用例 Schema（32 字段） ----

class TestCaseCreate(BaseModel):
    """创建测试用例 — 全量 32 字段"""
    case_id: str = Field(..., min_length=1, max_length=50, description="用例ID TC-模块-序号")
    case_name: str = Field(..., min_length=1, max_length=200, description="用例名称")
    module: str = Field(..., description="所属模块")
    sub_function: Optional[str] = Field(None, max_length=200, description="子功能")
    req_product_id: Optional[str] = Field(None, max_length=200, description="产品需求ID")
    req_test_id: Optional[str] = Field(None, max_length=200, description="测试需求ID")
    priority: str = Field(default="P2", description="优先级 P0/P1/P2/P3")
    case_type: str = Field(default="功能测试", description="用例类型")
    device_model: str = Field(default="全系列", description="被测设备型号")
    board_type: Optional[str] = Field(None, description="被测单板")
    caller_interface: str = Field(default="无", description="主叫接口类型")
    callee_interface: str = Field(default="无", description="被叫接口类型")
    trunk_direction: Optional[str] = Field(None, description="中继方向")
    protocol: str = Field(default="SIP", description="协议类型")
    access_mode: str = Field(default="SIP终端注册", description="接入方式")
    dtmf_mode: Optional[str] = Field(None, description="DTMF模式")
    caller_number: Optional[str] = Field(None, max_length=50, description="主叫号码（6位分机号，如633000）")
    callee_number: Optional[str] = Field(None, max_length=50, description="被叫号码（6位分机号，如633001）")
    caller_device_id: Optional[int] = Field(
        None, ge=1, description="主叫侧被测设备 ID（devices.id）；空=执行级设备/唯一设备"
    )
    callee_device_id: Optional[int] = Field(
        None, ge=1, description="被叫侧被测设备 ID；空或等于主叫设备=本机对呼"
    )
    precondition: Optional[str] = Field(None, description="前置条件（编号文本）")
    test_steps: Optional[str] = Field(None, description="测试步骤（编号文本）")
    steps_structured: Optional[list[dict]] = Field(
        None,
        description="结构化步骤(structured-v1)；存储时写入 steps 字段为 "
        "{'format':'structured-v1','steps':[...]}，见 docs/design/structured-steps-design.md",
    )
    expected_result: Optional[str] = Field(None, description="预期结果")
    verify_points: Optional[str] = Field(None, description="验证点")
    verify_method: Optional[str] = Field(None, max_length=500, description="验证方式（逗号分隔）")
    timeout_sec: int = Field(default=30, ge=1, description="超时时间(秒)")
    retry_count: int = Field(default=1, ge=0, description="重试次数")
    is_concurrent: str = Field(default="否", description="是否并发")
    need_capture: str = Field(default="否", description="关联抓包")
    status: str = Field(default="草稿", description="用例状态")
    designer: Optional[str] = Field(None, max_length=100, description="设计者")
    create_date: Optional[str] = Field(None, description="创建日期 YYYY-MM-DD")
    update_date: Optional[str] = Field(None, description="最后修改 YYYY-MM-DD")
    remark: Optional[str] = Field(None, description="备注")
    exception_scenarios: Optional[list[dict]] = Field(None, description="异常场景列表(设计参考，不参与执行)")


class TestCaseUpdate(BaseModel):
    """更新测试用例 — 全量可选"""
    case_name: Optional[str] = Field(None, min_length=1, max_length=200)
    module: Optional[str] = None
    sub_function: Optional[str] = None
    req_product_id: Optional[str] = None
    req_test_id: Optional[str] = None
    priority: Optional[str] = None
    case_type: Optional[str] = None
    device_model: Optional[str] = None
    board_type: Optional[str] = None
    caller_interface: Optional[str] = None
    callee_interface: Optional[str] = None
    trunk_direction: Optional[str] = None
    protocol: Optional[str] = None
    access_mode: Optional[str] = None
    dtmf_mode: Optional[str] = None
    caller_number: Optional[str] = None
    callee_number: Optional[str] = None
    caller_device_id: Optional[int] = Field(None, ge=1)
    callee_device_id: Optional[int] = Field(None, ge=1)
    precondition: Optional[str] = None
    test_steps: Optional[str] = None
    steps_structured: Optional[list[dict]] = None
    expected_result: Optional[str] = None
    verify_points: Optional[str] = None
    verify_method: Optional[str] = None
    timeout_sec: Optional[int] = Field(None, ge=1)
    retry_count: Optional[int] = Field(None, ge=0)
    is_concurrent: Optional[str] = None
    need_capture: Optional[str] = None
    status: Optional[str] = None
    designer: Optional[str] = None
    update_date: Optional[str] = None
    remark: Optional[str] = None
    exception_scenarios: Optional[list[dict]] = None


# ---- 校验 Schema ----

class ValidationError(BaseModel):
    """校验错误"""
    row: Optional[int] = None
    field: str
    message: str


class CasePlanRequest(BaseModel):
    """AI/人工产出的场景拆分 Plan；只含分类、槽位、覆盖与断言，不含执行步骤。"""
    plan: dict[str, Any] = Field(..., description="PlanResult JSON")


class CaseSpecPreviewRequest(BaseModel):
    """case-spec 槽位实时预览请求。"""
    slots: dict[str, Any] = Field(default_factory=dict, description="场景槽位")
    scenario_id: Optional[str] = Field(None, description="可选：切换到其他场景")
    scenario_version: Optional[int] = Field(None, ge=1, description="可选：模板版本")
    assertions: Optional[list[dict[str, Any]]] = Field(None, description="可选：覆盖断言")


class CaseSpecApproveRequest(BaseModel):
    """人工评审通过请求。"""
    note: Optional[str] = Field(None, max_length=500, description="评审备注")


class CaseAutoFillRequest(BaseModel):
    """用例号码/字冠自动填充请求（多设备场景免手改号码）"""
    case_ids: list[int] = Field(..., min_length=1, description="要填充的用例 ID 列表")
    device_id: int = Field(..., ge=1, description="目标被测设备 ID（从此设备取号与字冠）")
    overwrite: bool = Field(False, description="True=覆盖已有号码（换设备重填场景）")
    fill_prefix: bool = Field(True, description="中继/路由类用例被叫是否使用出局字冠")
    length: int = Field(6, ge=1, le=20, description="本机号码位数")


# ---- 测试执行 Schema ----

class ExecutionRequest(BaseModel):
    """测试执行请求"""
    test_case_ids: list[int] = Field(..., min_length=1, description="测试用例 ID 列表")
    device_id: Optional[int] = Field(None, ge=1, description="设备数据库 ID；选择后由后端解析凭据")
    device_config: Optional[dict] = Field(None, description="显式设备配置覆盖；优先级高于 device_id 解析值")
    triggered_by: Optional[str] = Field(None, description="触发人")
    notes: Optional[str] = Field(None, description="备注")


class ExecutionResponse(BaseModel):
    """测试执行响应"""
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: str
    status: str
    trigger_type: str
    triggered_by: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    duration: Optional[int] = None
    total_cases: int = 0
    passed_count: int = 0
    failed_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    notes: Optional[str] = None
    created_at: datetime
    plan_id: Optional[str] = None


class ExecutionStatusResponse(BaseModel):
    """执行状态响应"""
    batch_id: str
    status: str
    progress: float = Field(0.0, description="进度百分比")
    current_case: Optional[str] = None
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    total: int = 0


# ---- 测试结果 Schema ----

class TestResultResponse(BaseModel):
    """测试结果响应"""
    model_config = ConfigDict(from_attributes=True)

    id: int
    execution_id: int
    test_case_id: int
    status: str
    step_name: Optional[str] = None
    duration: Optional[float] = None
    error_message: Optional[str] = None
    screenshot_path: Optional[str] = None
    step_index: Optional[int] = None
    actual_result: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    created_at: datetime
    # 关联用例上下文（由后端 join test_case 填充，便于前端表格横向对比）
    case_id: Optional[str] = None
    case_name: Optional[str] = None
    module: Optional[str] = None

    @staticmethod
    def from_result(r) -> "TestResultResponse":
        """从 TestResult ORM 构造响应，附带关联用例上下文。

        要求调用方预加载 r.test_case（selectinload）；未预加载时这三字段为 None。
        """
        tc = getattr(r, "test_case", None)
        return TestResultResponse(
            id=r.id,
            execution_id=r.execution_id,
            test_case_id=r.test_case_id,
            status=r.status.value if r.status else None,
            step_name=r.step_name,
            duration=r.duration,
            error_message=r.error_message,
            screenshot_path=r.screenshot_path,
            step_index=r.step_index,
            actual_result=r.actual_result,
            start_time=r.start_time,
            end_time=r.end_time,
            created_at=r.created_at,
            case_id=tc.case_id if tc else None,
            case_name=tc.case_name if tc else None,
            module=tc.module.value if tc and tc.module else None,
        )


class TestResultPageData(PageData[TestResultResponse]):
    """测试结果分页 data（GET /api/test/results/{id} 与 /api/report/results/{id}）"""


class ResultStatusCounts(BaseModel):
    """按结果状态计数（ResultStatus 6 种状态恒存在；保留额外状态键）"""
    model_config = ConfigDict(extra="allow")

    passed: int = 0
    failed: int = 0
    error: int = 0
    skipped: int = 0
    inconclusive: int = 0
    timeout: int = 0


class ModuleResultCounts(BaseModel):
    """按模块分组的结果计数（字段对齐 TestResultRepository.summary_by_execution）"""
    model_config = ConfigDict(extra="allow")

    module: str
    total: int = 0
    passed: int = 0
    failed: int = 0
    error: int = 0
    skipped: int = 0
    inconclusive: int = 0
    timeout: int = 0


class ExecutionResultsSummaryData(BaseModel):
    """执行结果聚合摘要 data（/api/test|report/results/{id}/summary）"""
    model_config = ConfigDict(extra="allow")

    execution_id: int
    total: int
    status_counts: ResultStatusCounts
    test_case_count: int
    module_counts: list[ModuleResultCounts] = Field(default_factory=list)


class ResultEvidenceResponse(BaseModel):
    """判据证据响应。"""
    model_config = ConfigDict(from_attributes=True)

    id: int
    result_id: Optional[int] = None
    execution_id: int
    test_case_id: int
    assertion_id: str
    assertion_type: str
    status: str
    source: Optional[str] = None
    payload: Optional[dict[str, Any]] = None
    digest: Optional[str] = None
    step_index: Optional[int] = None
    created_at: datetime


# ---- 设备 Schema ----

class DeviceCreate(BaseModel):
    """创建设备"""
    name: str = Field(..., min_length=1, max_length=100, description="设备名称")
    device_type: str = Field(..., description="设备类型")
    ip_address: str = Field(..., description="IP 地址")
    port: int = Field(default=5060, description="SIP 端口")
    sip_user: Optional[str] = Field(None, description="SIP 账号")
    sip_password: Optional[str] = Field(None, description="SIP 密码")
    sip_extension: Optional[str] = Field(None, description="分机号")
    web_url: Optional[str] = Field(None, description="Web 管理地址")
    web_user: Optional[str] = Field(None, description="Web 账号")
    web_password: Optional[str] = Field(None, description="Web 密码")
    ssh_user: Optional[str] = Field(None, max_length=50, description="SSH 账号（主控检查配置生效）")
    ssh_port: Optional[int] = Field(None, ge=1, le=65535, description="SSH 端口，默认 22")
    ssh_password: Optional[str] = Field(None, description="SSH 密码（服务端加密存储，不回显）")
    db_user: Optional[str] = Field(None, max_length=50, description="设备 MySQL 账号（ippbx 库生效判据）")
    db_port: Optional[int] = Field(None, ge=1, le=65535, description="设备 MySQL 端口，默认 3306")
    db_password: Optional[str] = Field(None, description="设备 MySQL 密码（服务端加密存储，不回显）")
    description: Optional[str] = Field(None, description="设备描述")
    location: Optional[str] = Field(None, description="设备位置")


class DeviceUpdate(BaseModel):
    """更新设备"""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    device_type: Optional[str] = None
    ip_address: Optional[str] = None
    port: Optional[int] = None
    sip_user: Optional[str] = None
    sip_password: Optional[str] = None
    sip_extension: Optional[str] = None
    web_url: Optional[str] = None
    web_user: Optional[str] = None
    web_password: Optional[str] = None
    ssh_user: Optional[str] = Field(None, max_length=50)
    ssh_port: Optional[int] = Field(None, ge=1, le=65535)
    ssh_password: Optional[str] = Field(None, description="SSH 密码（服务端加密存储，不回显）")
    db_user: Optional[str] = Field(None, max_length=50)
    db_port: Optional[int] = Field(None, ge=1, le=65535)
    db_password: Optional[str] = Field(None, description="设备 MySQL 密码（服务端加密存储，不回显）")
    description: Optional[str] = None
    location: Optional[str] = None
    status: Optional[str] = None


class DeviceResponse(BaseModel):
    """设备响应"""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    device_type: str
    ip_address: str
    port: int
    status: str
    sip_user: Optional[str] = None
    sip_extension: Optional[str] = None
    web_url: Optional[str] = None
    web_user: Optional[str] = None
    ssh_user: Optional[str] = None
    ssh_port: Optional[int] = None
    db_user: Optional[str] = None
    db_port: Optional[int] = None
    has_secret: bool = False
    description: Optional[str] = None
    location: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class DeviceHealthCheck(BaseModel):
    """设备健康检查"""
    device_id: int
    name: str
    ip_address: str
    sip_status: str = "unknown"
    web_status: str = "unknown"
    response_time: Optional[float] = None
    # T-G-FUNC-10 真实健康检查扩展字段
    ping_status: Optional[str] = None
    sip_code: Optional[int] = None
    web_code: Optional[int] = None


# ---- 报告 Schema ----

class ReportSummary(BaseModel):
    """报告摘要"""
    execution_id: int
    batch_id: str
    status: str
    total_cases: int
    passed: int
    failed: int
    errors: int
    skipped: int = 0
    pass_rate: float
    duration: Optional[float] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None


class TrendData(BaseModel):
    """趋势数据"""
    date: str
    total: int
    passed: int
    failed: int
    skipped: int = 0
    pass_rate: float


class DomainStats(BaseModel):
    """功能域（模块）统计；domain 字段存放模块名，沿用旧字段名以兼容前端"""
    domain: str
    total: int
    passed: int
    failed: int
    errors: int = 0
    skipped: int = 0
    pass_rate: float


class ReportDetail(BaseModel):
    """报告详情"""
    summary: ReportSummary
    results: list[TestResultResponse] = []
    domain_stats: list[DomainStats] = []
    trend: list[TrendData] = []


# ---------------------------------------------------------------------------
# 测试方案（TestPlan）——用例包 / 回归方案层
# 设计文档: docs/design/test-plan-design.md
# ---------------------------------------------------------------------------

class TestPlanCaseItem(BaseModel):
    """方案静态用例项：case_id（业务串）或 test_case_id（DB int）二选一"""
    case_id: Optional[str] = Field(None, description="用例业务 ID（TC-xxx）")
    test_case_id: Optional[int] = Field(None, description="用例 DB ID")
    note: Optional[str] = Field(None, max_length=200, description="本方案内备注")


class TestPlanCreate(BaseModel):
    """创建测试方案"""
    name: str = Field(..., min_length=1, max_length=200, description="方案名称")
    plan_id: Optional[str] = Field(None, max_length=50, description="方案ID（缺省自动生成 TP-日期-序号）")
    objective: Optional[str] = Field(None, description="测试目标")
    dynamic_filter: Optional[dict] = Field(None, description="动态筛选 {modules/priorities/case_types/keyword/statuses}")
    device_id: Optional[int] = Field(None, ge=1, description="默认执行设备 ID")
    execution_config: Optional[dict] = Field(None, description="执行配置（v1 预留）")
    status: Optional[str] = Field(None, description="方案状态（默认草稿）")
    designer: Optional[str] = Field(None, max_length=100)
    remark: Optional[str] = Field(None, description="备注")
    case_items: Optional[list[TestPlanCaseItem]] = Field(None, description="静态用例包（有序）")


class TestPlanUpdate(BaseModel):
    """更新测试方案（元数据/筛选/状态；静态用例包走 PUT /cases/{plan_id}）"""
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    objective: Optional[str] = None
    dynamic_filter: Optional[dict] = None
    device_id: Optional[int] = Field(None, ge=1)
    execution_config: Optional[dict] = None
    status: Optional[str] = None
    designer: Optional[str] = Field(None, max_length=100)
    remark: Optional[str] = None


class TestPlanCasesRequest(BaseModel):
    """全量替换方案静态用例包"""
    case_items: list[TestPlanCaseItem] = Field(..., description="静态用例包（按提交顺序编 seq，重复拒绝）")


class TestPlanPreviewRequest(BaseModel):
    """方案解析干跑"""
    plan_id: str = Field(..., min_length=1, description="方案 ID")


class TestPlanRunRequest(BaseModel):
    """执行测试方案"""
    plan_id: str = Field(..., min_length=1, description="方案 ID")
    device_id: Optional[int] = Field(None, ge=1, description="执行设备（缺省用方案默认设备）")
    notes: Optional[str] = Field(None, description="执行备注")
    triggered_by: Optional[str] = Field(None, max_length=50, description="触发人")


# ---- flow-v1 流程图（三视图同名同步） ----

class FlowSaveRequest(BaseModel):
    """保存流程图（草稿）。compiled 由服务端重算，请求中的快照被忽略。"""
    flow: dict[str, Any] = Field(..., description="flow-v1 IR")
    base_digest: Optional[str] = Field(None, description="乐观锁：打开流程时的 compiled.ir_digest")
    apply_auto: bool = Field(True, description="是否应用 auto 级规则补全（不改变语义）")


class FlowValidateRequest(BaseModel):
    """校验/干跑请求。"""
    flow: dict[str, Any] = Field(..., description="flow-v1 IR")


class FlowTextSyncRequest(BaseModel):
    """NL 文本增量同步请求。"""
    text: str = Field(..., description="新的编号文本（test_steps 视图）")
    base_digest: Optional[str] = Field(None, description="乐观锁摘要")


class FlowRevertRequest(BaseModel):
    """回滚到保存点。"""
    index: int = Field(0, ge=0, le=50, description="0 = 最近一次保存前")


class FlowReviewRequest(BaseModel):
    """评审动作。"""
    action: str = Field(..., pattern="^(submit|approve|reject)$", description="submit/approve/reject")
    note: Optional[str] = Field(None, max_length=500)
    by: Optional[str] = Field(None, max_length=50)


class FlowRenderRequest(BaseModel):
    """IR → 文本。"""
    flow: Optional[dict[str, Any]] = Field(None, description="缺省时使用已存 flow")


class FlowApplyRulesRequest(BaseModel):
    """应用规则建议。"""
    flow: dict[str, Any] = Field(..., description="flow-v1 IR")
    suggestion: Optional[dict[str, Any]] = Field(None, description="指定一条 suggest 建议；空则只应用 auto")


# ---- 用例工作台（case-authoring v3） ----

class AuthoringCaseIdsRequest(BaseModel):
    """工作台批量操作：目标用例 DB ID 列表。"""
    case_ids: list[int] = Field(..., min_length=1, description="用例 DB 主键列表")


class AuthoringDeriveRequest(AuthoringCaseIdsRequest):
    """批量补断言：apply=False 为干跑，不落库。"""
    apply: bool = Field(False, description="False=仅预览；True=落库为 ai_draft 草稿")


class FlowDeriveAssertionsRequest(BaseModel):
    """单条补断言：默认落库（仍为 ai_draft，不自动批准）。"""
    apply: bool = Field(True, description="False=仅预览；True=落库为 ai_draft 草稿")


# ---------------------------------------------------------------------------
# F-08 typed API 扩展：测试方案 / 设备 / 用例工作台 / 通知
# 字段与各路由响应构造器逐一对应；可选字段保持 Optional 以不改变运行时 JSON。
# ---------------------------------------------------------------------------

class PlanSummary(BaseModel):
    """方案摘要（对齐 plan_api._plan_to_dict）"""
    id: int
    plan_id: str
    name: str
    objective: Optional[str] = None
    dynamic_filter: Optional[dict[str, Any]] = None
    device_id: Optional[int] = None
    execution_config: Optional[dict[str, Any]] = None
    status: Optional[str] = None
    designer: Optional[str] = None
    remark: Optional[str] = None
    static_case_count: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PlanListData(PageData[PlanSummary]):
    """方案分页列表 data（/api/plan/list）"""


class PlanCase(BaseModel):
    """方案静态用例项视图（对齐 plan_api._case_view）"""
    seq: int
    note: Optional[str] = None
    test_case_id: Optional[int] = None
    case_id: Optional[str] = None
    case_name: Optional[str] = None
    module: Optional[str] = None
    priority: Optional[str] = None
    status: Optional[str] = None
    caller_number: Optional[str] = None
    callee_number: Optional[str] = None


class PlanDetailSummary(BaseModel):
    """方案详情分布摘要"""
    static_count: int
    by_module: dict[str, int]
    by_priority: dict[str, int]
    warnings: list[str]


class PlanDetail(BaseModel):
    """方案详情 data（GET /api/plan/detail/{plan_id}）"""
    plan: PlanSummary
    cases: list[PlanCase]
    summary: PlanDetailSummary


class PlanPreviewData(BaseModel):
    """方案干跑解析 data（POST /api/plan/preview）"""
    plan_id: str
    total: int
    static_count: int
    dynamic_count: int
    by_module: dict[str, int]
    by_priority: dict[str, int]
    warnings: list[str]
    case_ids: list[int]


class PlanCasesUpdatedData(BaseModel):
    """方案静态用例包替换结果"""
    plan_id: str
    static_case_count: int


class PlanRunData(BaseModel):
    """方案执行提交结果"""
    batch_id: str
    execution_id: int
    total_cases: int
    plan_id: str


class DevicePageData(PageData[DeviceResponse]):
    """设备分页列表 data（GET /api/device/list）"""


class DeviceCreatedData(BaseModel):
    """创建设备结果（仅返回标识与是否已配置凭据）"""
    id: int
    name: str
    has_secret: bool


class DeviceUpdatedData(BaseModel):
    """更新设备结果"""
    id: int
    has_secret: bool


class AuthoringCounts(BaseModel):
    """用例工作台全量分桶计数"""
    total: int
    needs_migration: int
    manual: int
    needs_assertion: int
    blocked: int
    ready: int
    active: int
    deprecated: int


class AuthoringQueueItem(BaseModel):
    """用例工作台队列条目（对齐 case_authoring_service._queue_item）"""
    id: int
    case_id: Optional[str] = None
    case_name: Optional[str] = None
    format: str
    status: str
    review_status: Optional[str] = None
    assertion_count: int
    block_count: int
    warn_count: int
    verify_method: Optional[str] = None
    approvable: bool
    blocked_reason: str


class AuthoringBucket(BaseModel):
    """未指定 bucket 时的桶结构"""
    count: int
    filtered_count: int
    items: list[AuthoringQueueItem]


class AuthoringPagedBucket(AuthoringBucket):
    """指定 bucket 时的分页桶结构（额外含 page/page_size/total_pages）"""
    page: int
    page_size: int
    total_pages: int


class AuthoringSummaryData(BaseModel):
    """用例工作台作者队列 data（GET /api/case/authoring/summary）"""
    model_config = ConfigDict(extra="allow")

    counts: AuthoringCounts
    buckets: dict[str, AuthoringPagedBucket | AuthoringBucket]
    limit_per_bucket: int
    bucket: Optional[str] = None
    keyword: str
    page: int
    page_size: int
    filtered_count: Optional[int] = None


class AuthoringIssue(BaseModel):
    """flow 校验问题（block/warn）"""
    rule: str
    level: str
    message: str
    node_id: Optional[str] = None
    fix: Optional[str] = None


class AuthoringSkippedMethod(BaseModel):
    """自动补断言时跳过的验证方式及原因"""
    method: str
    reason: str


class AuthoringErrorItem(BaseModel):
    """批量操作失败/未找到条目（保留 case_id/block 等可选扩展键）"""
    model_config = ConfigDict(extra="allow")

    id: int
    ok: bool
    error: str


class AuthoringDeriveSuccessItem(BaseModel):
    """批量补断言成功条目"""
    id: int
    case_id: Optional[str] = None
    ok: bool
    applied: bool
    added: list[str]
    added_count: int
    block_count: int
    warn_count: int
    skipped: list[AuthoringSkippedMethod]


class AuthoringDeriveSummary(BaseModel):
    """批量补断言汇总"""
    total: int = 0
    ok: int = 0
    failed: int = 0
    added: int = 0


class AuthoringDeriveData(BaseModel):
    """批量补断言 data（POST /api/case/authoring/derive-assertions）"""
    model_config = ConfigDict(extra="allow")

    applied: bool
    results: list[AuthoringDeriveSuccessItem | AuthoringErrorItem]
    summary: AuthoringDeriveSummary


class AuthoringMachineCheckSuccessItem(BaseModel):
    """机器检查成功条目"""
    id: int
    case_id: Optional[str] = None
    ok: bool
    format: str
    assertion_count: int
    block_count: int
    warn_count: int
    approvable: bool
    reason: str
    block: list[AuthoringIssue]
    warn: list[AuthoringIssue]


class AuthoringMachineCheckSummary(BaseModel):
    """机器检查汇总"""
    total: int = 0
    approvable: int = 0
    blocked: int = 0


class AuthoringMachineCheckData(BaseModel):
    """批量机器检查 data（POST /api/case/authoring/machine-check）"""
    model_config = ConfigDict(extra="allow")

    results: list[AuthoringMachineCheckSuccessItem | AuthoringErrorItem]
    summary: AuthoringMachineCheckSummary


class AuthoringApproveSuccessItem(BaseModel):
    """批量批准成功条目"""
    id: int
    case_id: Optional[str] = None
    ok: bool
    status: str
    review_status: Optional[str] = None
    case_status: str


class AuthoringApproveSummary(BaseModel):
    """批量批准汇总"""
    total: int = 0
    approved: int = 0
    rejected: int = 0


class AuthoringApproveData(BaseModel):
    """批量批准 data（POST /api/case/authoring/approve）"""
    model_config = ConfigDict(extra="allow")

    results: list[AuthoringApproveSuccessItem | AuthoringErrorItem]
    summary: AuthoringApproveSummary


class NotificationEmailResult(BaseModel):
    """邮件发送结果 data（POST /api/notification/email）"""
    recipients: int
    subject: str


# ---------------------------------------------------------------------------
# F-08 typed API 收尾：测试执行 / 用例 / case-spec / flow / 设备 / 报告 / 矩阵
# 约定：必需字段必须与路由实际输出对齐（含 null 但始终存在的键用无默认 Optional）；
# 条件出现或未来扩展的字段用 ConfigDict(extra="allow") 保留，避免校验丢键或补 null。
# ---------------------------------------------------------------------------


# ---- 测试执行 ----

class TestRunData(BaseModel):
    """POST /api/test/run 的 data"""
    batch_id: str
    execution_id: int
    total_cases: int
    status: str = "pending"


class ExecutionPageData(PageData[ExecutionResponse]):
    """执行记录分页 data（GET /api/test/list）"""


class ExecutionDetailData(BaseModel):
    """执行详情 data（GET /api/test/detail/{execution_id}）"""
    execution: ExecutionResponse
    results: list[TestResultResponse]


class ExecutionControlData(BaseModel):
    """暂停/继续结果 data（POST /api/test/pause|resume/{batch_id}）"""
    batch_id: str
    execution_id: int
    status: str
    last_step_index: int
    changed: bool


class TestRetryData(BaseModel):
    """重试提交结果 data（POST /api/test/retry/{batch_id}）"""
    batch_id: str
    execution_id: int
    total_cases: int


class ExecutionDeletedData(BaseModel):
    """删除执行记录结果 data（DELETE /api/test/delete/{batch_id}）"""
    batch_id: str
    deleted_results: int
    deleted_execution: bool


class SippRunData(BaseModel):
    """SIPp 场景启动结果 data（POST /api/test/sipp/run）"""
    scenario_id: str
    target: str
    status: str


class SippStopData(BaseModel):
    """SIPp 场景停止结果 data（POST /api/test/sipp/stop/{scenario_id}）"""
    scenario_id: str
    success: bool
    message: str


# ---- 用例 CRUD ----

class CaseItem(BaseModel):
    """测试用例视图（对齐 case_service.case_to_dict，全部键恒存在）"""
    model_config = ConfigDict(extra="allow")

    id: Optional[int]
    case_id: Optional[str]
    case_name: Optional[str]
    module: Optional[str]
    sub_function: Optional[str]
    req_product_id: Optional[str]
    req_test_id: Optional[str]
    priority: Optional[str]
    case_type: Optional[str]
    device_model: Optional[str]
    board_type: Optional[str]
    caller_interface: Optional[str]
    callee_interface: Optional[str]
    trunk_direction: Optional[str]
    protocol: Optional[str]
    access_mode: Optional[str]
    dtmf_mode: Optional[str]
    caller_number: Optional[str]
    callee_number: Optional[str]
    caller_device_id: Optional[int]
    callee_device_id: Optional[int]
    precondition: Optional[str]
    test_steps: Optional[str]
    expected_result: Optional[str]
    verify_points: Optional[str]
    verify_method: Optional[str]
    steps_format: str
    scenario_id: Optional[str]
    scenario_version: Optional[int]
    spec_review_status: Optional[str]
    timeout_sec: Optional[int]
    retry_count: Optional[int]
    is_concurrent: Optional[str]
    need_capture: Optional[str]
    status: Optional[str]
    designer: Optional[str]
    create_date: Optional[str]
    update_date: Optional[str]
    remark: Optional[str]
    exception_scenarios: Optional[list[dict[str, Any]]]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]


class CasePageData(PageData[CaseItem]):
    """测试用例分页 data（GET /api/case/list）"""


class CaseCreateSuccessData(BaseModel):
    """创建用例成功 data（step_warnings 为条件扩展键，保留在 extra 中）"""
    model_config = ConfigDict(extra="allow")

    case_id: str
    id: int


class CaseValidationErrorsData(BaseModel):
    """校验失败 data（create/update/import/validate 共用 errors 列表）"""
    errors: list[ValidationError]


class CaseStepWarningItem(BaseModel):
    """步骤预检 warn 条目"""
    model_config = ConfigDict(extra="allow")

    index: Optional[int]
    code: str
    severity: str
    message: str


class CaseStepWarningsData(BaseModel):
    """创建/更新响应中的步骤预检提示"""
    warnings: list[CaseStepWarningItem]
    summary: dict[str, Any]


class CaseBatchStatusSuccessData(BaseModel):
    """批量更新状态成功 data"""
    updated: int


class CaseBatchStatusBlockedData(BaseModel):
    """批量激活被门禁阻断 data"""
    blocked_case_ids: list[str]


class AutoFillChange(BaseModel):
    """自动填充字段变更前后值"""
    before: Optional[Any]
    after: Optional[Any]


class AutoFillFilled(BaseModel):
    """自动填充成功条目"""
    model_config = ConfigDict(extra="allow")

    case_id: int
    case_id_str: Optional[str]
    caller_number: Optional[str]
    callee_number: Optional[str]
    prefix: str
    changes: dict[str, AutoFillChange]


class AutoFillSkipped(BaseModel):
    """自动填充跳过条目（case_id_str 条件出现，保留在 extra 中）"""
    model_config = ConfigDict(extra="allow")

    case_id: int
    reason: str


class CaseAutoFillData(BaseModel):
    """POST /api/case/auto-fill-numbers 的 data"""
    filled: list[AutoFillFilled]
    skipped: list[AutoFillSkipped]
    device_id: Optional[int]


# ---- 用例导入/校验 ----

class ImportRowError(BaseModel):
    """导入落库阶段单行失败条目"""
    row: int
    message: str


class ImportValidationFailureData(BaseModel):
    """导入校验失败 data"""
    errors: list[ValidationError]


class ImportDryRunData(BaseModel):
    """导入 dry-run 校验通过 data"""
    valid: int


class ImportResultData(BaseModel):
    """导入落库结果 data"""
    success_count: int
    failed_count: int
    errors: list[ImportRowError]


class StepPreviewIssue(BaseModel):
    """步骤预检单个问题"""
    model_config = ConfigDict(extra="allow")

    code: str
    severity: str
    message: str


class StepPreviewStep(BaseModel):
    """步骤预检条目"""
    model_config = ConfigDict(extra="allow")

    index: int
    action: str
    plugin: Optional[str]
    exec_action: Optional[str]
    description: Optional[str]
    ok: bool
    issues: list[StepPreviewIssue]


class StepPreviewData(BaseModel):
    """POST /api/case/validate JSON 步骤预检 data"""
    model_config = ConfigDict(extra="allow")

    mode: str
    steps: list[StepPreviewStep]
    summary: dict[str, Any]
    warnings: list[CaseStepWarningItem]


class CaseValidateFileData(BaseModel):
    """POST /api/case/validate 文件校验 data"""
    valid_count: int
    invalid_count: int
    errors: list[ValidationError]


# ---- case-spec-v2 ----

class ScenarioTemplateSummary(BaseModel):
    """场景模板清单条目（GET /api/case/plan/templates）"""
    model_config = ConfigDict(extra="allow")

    id: str
    version: int
    category: str
    display_name: str
    applicability: dict[str, Any]
    slots: list[dict[str, Any]]


class SpecValidationData(BaseModel):
    """Plan/spec 校验失败 data"""
    model_config = ConfigDict(extra="allow")

    valid: bool
    errors: list[str]


class SpecResultData(SpecValidationData):
    """Plan/spec 预览/应用成功 data"""
    spec: dict[str, Any]
    verify_method: str


class SpecApproveData(BaseModel):
    """POST /api/case/{case_id}/plan/approve 的 data"""
    model_config = ConfigDict(extra="allow")

    spec_review_status: Optional[str]
    status: str
    note: Optional[str]
    spec: dict[str, Any]
    verify_method: str


class SpecApplyData(SpecResultData):
    """POST /api/case/{case_id}/spec/apply 的 data"""
    template: Optional[dict[str, Any]]
    scenario_id: Optional[str]
    scenario_version: Optional[int]
    spec_review_status: Optional[str]
    status: str


class SpecDetailData(BaseModel):
    """GET /api/case/{case_id}/spec 的 data"""
    model_config = ConfigDict(extra="allow")

    spec: dict[str, Any]
    verify_method: str
    template: Optional[dict[str, Any]]
    scenario_id: Optional[str]
    scenario_version: Optional[int]
    spec_review_status: Optional[str]
    status: str


# ---- flow-v1 ----

class FlowIssueItem(BaseModel):
    """flow 校验/规则条目（node_id/fix/suggestion/source 等按 presence 保留）"""
    model_config = ConfigDict(extra="allow")

    rule: str
    level: str
    message: str


class FlowIssuesData(BaseModel):
    """flow 问题分组（issues_payload）"""
    model_config = ConfigDict(extra="allow")

    block: list[FlowIssueItem]
    warn: list[FlowIssueItem]
    suggest: list[FlowIssueItem]
    total: int
    blocking: int


class FlowStats(BaseModel):
    """flow 节点统计"""
    nodes: int
    actions: int
    assertions: int
    conditions: int
    unmapped: int


class FlowPayload(BaseModel):
    """flow_payload 统一响应体（GET/PUT/derive/revert 等共用核心字段）"""
    model_config = ConfigDict(extra="allow")

    flow: dict[str, Any]
    text: str = ""
    issues: Optional[FlowIssuesData] = None
    rules: list[FlowIssueItem] = Field(default_factory=list)
    stats: Optional[FlowStats] = None
    read_only: bool = False
    spec_review_status: Optional[str] = None
    status: Optional[str] = None
    case_id: Optional[str] = None


class FlowGetData(FlowPayload):
    """GET /api/case/{case_id}/flow 的 data（附加 flow_created）"""
    flow_created: bool


class FlowSaveData(FlowPayload):
    """PUT /api/case/{case_id}/flow 的 data（附加 saved）"""
    saved: bool


class FlowDeriveData(FlowPayload):
    """POST /api/case/{case_id}/flow/derive 的 data"""
    derived: bool
    derived_from: Optional[dict[str, Any]]


class FlowSkippedMethod(BaseModel):
    """自动补断言时跳过的验证方式"""
    method: str
    reason: str


class FlowDeriveAssertionsData(FlowPayload):
    """POST /api/case/{case_id}/flow/derive-assertions 的 data"""
    added: list[str]
    added_count: int
    skipped: list[FlowSkippedMethod]
    applied: bool


class FlowValidateData(BaseModel):
    """POST /api/case/{case_id}/flow/validate 成功 data"""
    model_config = ConfigDict(extra="allow")

    issues: FlowIssuesData
    flow: dict[str, Any]
    text: str


class FlowValidateFailureData(BaseModel):
    """flow 校验/编译失败 data"""
    model_config = ConfigDict(extra="allow")

    issues: FlowIssuesData


class FlowPreviewStep(BaseModel):
    """干跑步骤条目"""
    model_config = ConfigDict(extra="allow")

    name: Optional[str]
    description: Optional[str]
    action: Optional[str]
    params: dict[str, Any]


class FlowPreviewData(BaseModel):
    """POST /api/case/{case_id}/flow/preview 成功 data"""
    model_config = ConfigDict(extra="allow")

    steps: list[FlowPreviewStep]
    warnings: list[dict[str, Any]]
    errors: list[str]
    text: str


class FlowPreviewFailureData(BaseModel):
    """flow 干跑失败 data"""
    model_config = ConfigDict(extra="allow")

    errors: list[str]
    steps: list[FlowPreviewStep]


class FlowSyncItem(BaseModel):
    """NL 同步变更条目"""
    model_config = ConfigDict(extra="allow")

    kind: str
    node_id: Optional[str]
    description: Optional[str]


class FlowSyncSummary(BaseModel):
    """NL 同步变更计数"""
    added: int
    modified: int
    removed: int


class FlowSyncData(BaseModel):
    """POST /api/case/{case_id}/flow/sync-text 的 data"""
    model_config = ConfigDict(extra="allow")

    flow: dict[str, Any]
    text: str
    items: list[FlowSyncItem]
    summary: FlowSyncSummary
    errors: list[str]


class FlowApplySyncData(FlowSyncData):
    """POST /api/case/{case_id}/flow/apply-sync 成功 data（附加 issues）"""
    issues: FlowIssuesData


class FlowErrorData(BaseModel):
    """通用错误 data（errors 列表）"""
    model_config = ConfigDict(extra="allow")

    errors: list[str]


class FlowReviewData(BaseModel):
    """POST /api/case/{case_id}/flow/review 的 data"""
    model_config = ConfigDict(extra="allow")

    flow: dict[str, Any]
    spec_review_status: Optional[str]
    status: str


class FlowRenderData(BaseModel):
    """POST /api/case/{case_id}/flow/render 的 data"""
    text: str


class FlowResultStep(BaseModel):
    """执行结果步骤映射条目"""
    model_config = ConfigDict(extra="allow")

    step_name: str
    node_id: Optional[str]
    description: Optional[str]
    status: Optional[str]
    duration: Optional[float]
    error_message: Optional[str]


class FlowResultsData(BaseModel):
    """GET /api/case/{case_id}/flow/results 的 data"""
    execution_id: Optional[int]
    steps: list[FlowResultStep]


# ---- 设备能力检查 / 测试床 ----

class DeviceDbCheckSuccessData(BaseModel):
    """POST /api/device/check/db 成功 data"""
    model_config = ConfigDict(extra="allow")

    ok: bool
    host: str
    num_list_count: int
    route_list_count: int
    num_business_count: int
    latency_ms: float


class DeviceDbCheckFailureData(BaseModel):
    """POST /api/device/check/db 失败 data"""
    model_config = ConfigDict(extra="allow")

    ok: bool
    host: str
    error: str
    latency_ms: float


class DeviceSshCheckSuccessData(BaseModel):
    """POST /api/device/check/ssh 成功 data（stderr 条件出现，保留在 extra）"""
    model_config = ConfigDict(extra="allow")

    ok: bool
    host: str
    command: str
    exit_code: int
    output: str
    latency_ms: float


class DeviceSshCheckFailureData(BaseModel):
    """POST /api/device/check/ssh 失败 data"""
    model_config = ConfigDict(extra="allow")

    ok: bool
    host: str
    command: str
    error: str
    latency_ms: float


class DeviceNumbersData(BaseModel):
    """GET /api/device/db/numbers/{device_id} 的 data"""
    items: list[str]
    total: int


class DevicePrefixItem(BaseModel):
    """出局路由/字冠条目"""
    model_config = ConfigDict(extra="allow")

    route_id: Optional[int]
    route_name: Optional[str]
    dial_rule: Optional[str]
    prefix: str


class DevicePrefixesData(BaseModel):
    """GET /api/device/db/prefixes/{device_id} 的 data"""
    items: list[DevicePrefixItem]
    total: int


class DeviceBusinessVerifyData(BaseModel):
    """POST /api/device/db/verify-business/{device_id} 的 data"""
    model_config = ConfigDict(extra="allow")

    ok: bool
    number: str
    business_id: int
    actual_enable: bool
    actual_value: str
    expected_enable: bool
    expected_value: Optional[str]


class TestbedDevice(BaseModel):
    """测试床内设备条目"""
    id: int
    name: str
    type: Optional[str]


class TestbedCreatedData(BaseModel):
    """POST /api/device/testbed/create 的 data"""
    name: str
    devices: list[TestbedDevice]


# ---- 固定场景矩阵 ----

class ScenarioMatrixSummary(BaseModel):
    """场景矩阵摘要"""
    version: int
    endpoint_types: int
    observations: int
    call_paths: int
    call_flows: int
    call_cells: int
    signaling_scenarios: int
    routing_scenarios: int


class ScenarioMatrixData(BaseModel):
    """GET /api/scenario/matrix 的 data"""
    matrix: dict[str, Any]
    summary: ScenarioMatrixSummary
    digest: str


class ScenarioCell(BaseModel):
    """调用路径 × 流程单元"""
    model_config = ConfigDict(extra="allow")

    path_id: str
    flow_id: str
    required_observations: list[str]
    recommended_observations: list[str]


class ScenarioMapData(BaseModel):
    """POST /api/scenario/map 的 data"""
    model_config = ConfigDict(extra="allow")

    matrix_version: int
    matrix_digest: str
    case_id: Optional[str]
    family: str
    paths: list[str]
    flows: list[str]
    cells: list[ScenarioCell]
    observations: list[str]
    signaling: list[str]
    routing: list[str]
    needs_review: bool
    needs_split: bool
    reasons: list[str]


class ScenarioCoverageSummary(BaseModel):
    """场景覆盖率摘要"""
    cases: int
    mapped_cases: int
    unmapped_cases: int
    bundled_cases: int
    call_cells_expected: int
    call_cells_covered: int
    call_coverage: float
    signaling_expected: int
    signaling_covered: int
    routing_expected: int
    routing_covered: int


class ScenarioCoverageData(BaseModel):
    """POST /api/scenario/coverage 的 data（include_mappings=false 时无 mappings 键）"""
    model_config = ConfigDict(extra="allow")

    matrix_version: int
    matrix_digest: str
    summary: ScenarioCoverageSummary
    missing_call_cells: list[ScenarioCell]
    missing_signaling: list[str]
    missing_routing: list[str]


class ScenarioCoverageWithMappingsData(ScenarioCoverageData):
    """POST /api/scenario/coverage 含 mappings 的 data"""
    mappings: list[ScenarioMapData]


# ---- 报告 ----

class DomainStatsPageData(PageData[DomainStats]):
    """功能域统计分页 data（GET /api/report/domain-stats）"""


class ReportHistoryPageData(PageData[ReportSummary]):
    """历史报告分页 data（GET /api/report/history）"""


class ExecutionCompareItem(BaseModel):
    """执行对比条目"""
    id: int
    batch_id: str
    status: str
    passed: int
    failed: int
    results_count: int


class CompareExecutionsData(BaseModel):
    """GET /api/report/compare 的 data"""
    executions: list[ExecutionCompareItem]
    count: int
