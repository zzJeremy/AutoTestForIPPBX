"""
测试用例模型 — 对齐 32 字段模板
"""

import enum
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Index, Integer, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.test_result import TestResult

# ---- 枚举定义 ----

class Priority(str, enum.Enum):
    """优先级"""
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class Module(str, enum.Enum):
    """所属模块（12 项中文枚举）"""
    BASIC_CALL = "基本呼叫"
    SUPPLEMENTARY = "补充业务"
    TRUNK = "中继对接"
    ROUTE = "路由呼叫"
    NUMBER_TRANSFORM = "号码变换"
    DEVICE_MGMT = "设备管理"
    ALARM = "告警验证"
    SECURITY = "安全配置"
    AUTO_ATTENDANT = "自动总机"
    SYSTEM = "系统工具"
    REPORT = "结果报告"
    AUXILIARY = "辅助功能"
    VAS = "增值功能"


class CaseType(str, enum.Enum):
    """用例类型"""
    FUNCTION = "功能测试"
    PERFORMANCE = "性能测试"
    RELIABILITY = "可靠性测试"
    EXCEPTION = "异常测试"
    REGRESSION = "回归测试"
    COMPATIBILITY = "兼容性测试"


class DeviceModel(str, enum.Enum):
    """被测设备型号"""
    IPPBX100 = "IPPBX100"
    IPPBX200 = "IPPBX200"
    IPPBX600 = "IPPBX600"
    IPPBX1200 = "IPPBX1200"
    PBX_2U = "IPPBX-2U统一网关"
    PBX_3U = "IPPBX-3U统一网关"
    PBX_4U = "IPPBX-4U统一网关"
    ALL = "全系列"
    OTHER = "其他"


class BoardType(str, enum.Enum):
    """被测单板"""
    CSU = "CSU"
    TEU = "TEU"
    SIU = "SIU"
    MIU = "MIU"
    DTU = "DTU"
    MULTI = "多板"


class InterfaceType(str, enum.Enum):
    """接口类型"""
    FXS = "FXS模拟用户"
    IP_SIP = "IP用户(SIP)"
    FXO = "FXO环路中继"
    E1 = "E1数字中继"
    SIP_TRUNK = "SIP中继"
    NONE = "无"


class TrunkDirection(str, enum.Enum):
    """中继方向"""
    LOCAL = "本局"
    OUTBOUND = "出局"
    INBOUND = "入局"
    TRANSIT = "汇接"
    NONE = "无"


class ProtocolType(str, enum.Enum):
    """协议类型"""
    SIP = "SIP"
    SS7 = "SS7(ISUP/TUP)"
    PRI = "PRI(DSS1)"
    CHINA1 = "中国1号"
    RTP = "RTP"
    DTMF = "DTMF"
    MULTI = "多协议"
    NA = "不适用"  # 非呼叫类用例(设备管理/告警/系统工具)无信令协议


class AccessMode(str, enum.Enum):
    """接入方式"""
    SIP_REG = "SIP终端注册"
    SIP_TRUNK = "SIP中继对接"
    SSH = "带外管理(SSH)"
    WEB = "带外管理(Web)"
    MIXED = "混合"


class DtmfMode(str, enum.Enum):
    """DTMF模式"""
    INBAND = "带内"
    RFC2833 = "RFC2833"
    SIP_INFO = "SIP INFO"
    NA = "不适用"


class YesNo(str, enum.Enum):
    """是否"""
    YES = "是"
    NO = "否"


class CaseStatus(str, enum.Enum):
    """用例状态"""
    DRAFT = "草稿"
    REVIEW = "评审中"
    ACTIVE = "已激活"
    DEPRECATED = "已废弃"


# ---- 兼容旧枚举 ----

# 旧 TestDomain 保留用于迁移期间兼容
class TestDomain(str, enum.Enum):
    """功能域（旧枚举，迁移后废弃）"""
    BASIC_CALL = "basic_call"
    SUPPLEMENTARY = "supplementary"
    TRUNK = "trunk"
    DEVICE_MGMT = "device_mgmt"
    ALARM = "alarm"
    SECURITY = "security"
    AUTO_ATTENDANT = "auto_attendant"
    STATUS = "status"
    SYSTEM = "system"
    REPORT = "report"
    AUXILIARY = "auxiliary"


# 旧 domain → 新 module 映射
DOMAIN_TO_MODULE = {
    "basic_call": "基本呼叫",
    "supplementary": "补充业务",
    "trunk": "中继对接",
    "device_mgmt": "设备管理",
    "alarm": "告警验证",
    "security": "安全配置",
    "auto_attendant": "自动总机",
    "status": "设备管理",  # 无直接对应，归入设备管理
    "system": "系统工具",
    "report": "结果报告",
    "auxiliary": "辅助功能",
    "vas": "增值功能",
}

# 新 module → 旧 domain 反向映射
MODULE_TO_DOMAIN = {v: k for k, v in DOMAIN_TO_MODULE.items()}
MODULE_TO_DOMAIN["增值功能"] = "vas"

# 旧 Priority → 新 Priority 映射
PRIORITY_COMPAT = {
    "P0_CRITICAL": "P0",
    "P1_HIGH": "P1",
    "P2_MEDIUM": "P2",
    "P3_LOW": "P3",
    "P0": "P0",
    "P1": "P1",
    "P2": "P2",
    "P3": "P3",
}


class TestCase(Base, TimestampMixin):
    """测试用例表 — 32 字段模板对齐"""
    __tablename__ = "test_cases"
    __table_args__ = (
        Index("ix_test_cases_scenario", "scenario_id", "scenario_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ---- 基本信息 ----
    case_id: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, comment="用例ID TC-模块-序号")
    case_name: Mapped[str] = mapped_column(String(200), nullable=False, comment="用例名称")
    module: Mapped[Module] = mapped_column(SAEnum(Module), nullable=False, comment="所属模块")
    sub_function: Mapped[str | None] = mapped_column(String(200), comment="子功能")
    priority: Mapped[Priority] = mapped_column(SAEnum(Priority), default=Priority.P2, comment="优先级")
    case_type: Mapped[CaseType] = mapped_column(SAEnum(CaseType), default=CaseType.FUNCTION, comment="用例类型")

    # ---- 需求追溯 ----
    req_product_id: Mapped[str | None] = mapped_column(String(200), comment="产品需求ID")
    req_test_id: Mapped[str | None] = mapped_column(String(200), comment="测试需求ID")

    # ---- 分类标签 ----
    device_model: Mapped[DeviceModel] = mapped_column(SAEnum(DeviceModel), default=DeviceModel.ALL, comment="被测设备型号")
    board_type: Mapped[BoardType | None] = mapped_column(SAEnum(BoardType), comment="被测单板")

    # ---- 接口协议 ----
    caller_interface: Mapped[InterfaceType] = mapped_column(SAEnum(InterfaceType), default=InterfaceType.NONE, comment="主叫接口类型")
    callee_interface: Mapped[InterfaceType] = mapped_column(SAEnum(InterfaceType), default=InterfaceType.NONE, comment="被叫接口类型")
    trunk_direction: Mapped[TrunkDirection | None] = mapped_column(SAEnum(TrunkDirection), comment="中继方向")
    protocol: Mapped[ProtocolType] = mapped_column(SAEnum(ProtocolType), default=ProtocolType.SIP, comment="协议类型")
    access_mode: Mapped[AccessMode] = mapped_column(SAEnum(AccessMode), default=AccessMode.SIP_REG, comment="接入方式")
    dtmf_mode: Mapped[DtmfMode | None] = mapped_column(SAEnum(DtmfMode), comment="DTMF模式")

    # ---- 号码 ----
    caller_number: Mapped[str | None] = mapped_column(String(50), comment="主叫号码")
    callee_number: Mapped[str | None] = mapped_column(String(50), comment="被叫号码")

    # ---- 多设备绑定（对呼对测） ----
    # 用例级绑定优先于执行级 device_id；被叫设备为空或等于主叫设备 = 本机对呼。
    caller_device_id: Mapped[int | None] = mapped_column(Integer, comment="主叫侧被测设备 ID（devices.id）；空=执行级设备/唯一设备")
    callee_device_id: Mapped[int | None] = mapped_column(Integer, comment="被叫侧被测设备 ID；空或等于主叫设备=本机对呼")

    # ---- 流程内容 ----
    precondition: Mapped[str | None] = mapped_column(Text, comment="前置条件（编号文本）")
    test_steps: Mapped[str | None] = mapped_column(Text, comment="测试步骤（编号文本）")
    expected_result: Mapped[str | None] = mapped_column(Text, comment="预期结果")
    verify_points: Mapped[str | None] = mapped_column(Text, comment="验证点")
    verify_method: Mapped[str | None] = mapped_column(String(500), comment="验证方式（逗号分隔多选）")

    # ---- 执行配置 ----
    timeout_sec: Mapped[int] = mapped_column(Integer, default=30, comment="超时时间(秒)")
    retry_count: Mapped[int] = mapped_column(Integer, default=1, comment="重试次数")
    is_concurrent: Mapped[YesNo] = mapped_column(SAEnum(YesNo), default=YesNo.NO, comment="是否并发")
    need_capture: Mapped[YesNo] = mapped_column(SAEnum(YesNo), default=YesNo.NO, comment="关联抓包")

    # ---- 场景化实例（case-spec-v2） ----
    # steps 列存 {"format":"case-spec-v2", ...}；这三列用于索引与评审流转。
    scenario_id: Mapped[str | None] = mapped_column(String(80))
    scenario_version: Mapped[int | None] = mapped_column(Integer)
    spec_review_status: Mapped[str | None] = mapped_column(
        String(20)
    )

    # ---- 元数据 ----
    status: Mapped[CaseStatus] = mapped_column(SAEnum(CaseStatus), default=CaseStatus.DRAFT, comment="用例状态")
    designer: Mapped[str | None] = mapped_column(String(100), comment="设计者")
    create_date: Mapped[str | None] = mapped_column(String(10), comment="创建日期 YYYY-MM-DD")
    update_date: Mapped[str | None] = mapped_column(String(10), comment="最后修改 YYYY-MM-DD")
    remark: Mapped[str | None] = mapped_column(Text, comment="备注")

    # ---- 异常场景(可选) ----
    # 父用例对应的异常测试场景列表，JSON 数组；与独立异常用例 TC-SUP-1xx 形成 1:N 映射。
    # 不参与执行，仅供设计评审与覆盖度分析。None 表示无预设异常场景。
    exception_scenarios: Mapped[list | None] = mapped_column(JSON, comment="异常场景列表(设计参考，不参与执行)")

    # ---- 兼容旧字段（保留但不再使用） ----
    # 旧字段通过迁移脚本映射到新字段后可逐步移除
    name: Mapped[str | None] = mapped_column(String(200), comment="[旧] 用例名称 → case_name")
    domain: Mapped[str | None] = mapped_column(String(50), comment="[旧] 功能域 → module")
    description: Mapped[str | None] = mapped_column(Text, comment="[旧] 描述")
    preconditions: Mapped[str | None] = mapped_column(Text, comment="[旧] 前置条件 → precondition")
    steps: Mapped[dict | None] = mapped_column(JSON, comment="[旧] 测试步骤JSON → test_steps")
    tags: Mapped[dict | None] = mapped_column(JSON, comment="[旧] 标签JSON")
    feature: Mapped[str | None] = mapped_column(String(100), comment="[旧] 关联功能 → sub_function")
    timeout: Mapped[int | None] = mapped_column(Integer, comment="[旧] 超时 → timeout_sec")
    parameters: Mapped[dict | None] = mapped_column(JSON, comment="[旧] 参数JSON → caller_number/callee_number")

    # ---- 关联 ----
    results: Mapped[list["TestResult"]] = relationship("TestResult", back_populates="test_case")

    def __repr__(self) -> str:
        return f"<TestCase(id={self.id}, case_id={self.case_id}, case_name={self.case_name})>"
