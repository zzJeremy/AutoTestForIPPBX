# -*- coding: utf-8 -*-
"""
IPPBX 自动化回归测试系统 - 测试用例 Excel 模板生成与导入导出工具
================================================================
功能：
  1. generate  - 生成标准 Excel 测试用例模板（含字段说明/下拉校验/示例用例）
  2. import    - 从 Excel 导入测试用例为 JSON（供自动化系统加载）
  3. export    - 将 JSON 用例导出为 Excel（供人工评审/备份）
  4. validate  - 校验 Excel/JSON 用例的完整性与合法性

设计依据：
  - 《需求文档.md》F004~F007（用例管理）、F101~FB03（功能覆盖）
  - 《IPPBX产品需求规格说明书》CL202012-RD-XXX（产品需求映射）
  - 《flowchart-steps-design.md》§7.5（flow-v1 导入导出同步适配）
  - 被测设备：IPPBX100/200/600/1200 统一网关系列

flow-v1 适配要点：
  - 导出：``include_spec``（含结构化扩展列）打开时，flow 用例额外写 ``flow_json``
    列（不含 position/compiled/review_log）；未导出该列时用
    ``flow_downgrade_warnings()`` 给调用方逐条降级提示；
  - 导入：含 ``flow_json`` 的行由服务器重编译并重算 ``test_steps``，评审状态置
    ai_draft、状态强制评审中；纯文本行覆盖既有 flow 用例会被拦截，调用
    ``validate_cases(cases, existing=...)`` 时生效。

用法：
  python testcase_io.py generate  -o IPPBX测试用例模板.xlsx
  python testcase_io.py import    -i IPPBX测试用例模板.xlsx -o cases.json
  python testcase_io.py export    -i cases.json -o 导出用例.xlsx
  python testcase_io.py validate  -i IPPBX测试用例模板.xlsx
"""

import argparse
import copy
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

try:
    from app.scenario_templates import CATALOG
    from app.services.case_plan_service import plan_preview
    from app.services.case_spec_service import CASE_SPEC_FORMAT, assertions_to_verify_method
except ImportError:  # 独立脚本运行且 app 不在 path 时，旧 32 字段功能仍可用
    CATALOG = None
    plan_preview = None
    CASE_SPEC_FORMAT = "case-spec-v2"
    assertions_to_verify_method = None

try:
    # M6：与执行侧（VerifyService / VerificationRunner）使用同一套分隔规则；
    # 验证方式白名单统一由 verify_methods.VERIFY_METHODS 提供（F-01 收敛）。
    from app.services.verify_methods import VERIFY_METHODS, split_verify_methods
except ImportError:  # 作为独立脚本运行（python testcase_io.py ...）且 app 不在路径上
    VERIFY_METHODS = frozenset({
        "SIP信令", "CDR话单", "SSH命令", "Web网管", "RTP媒体",
        "话机状态", "告警日志", "设备配置", "PBX日志", "模拟线路",
    })

    def split_verify_methods(value):
        return [x.strip() for x in re.split(r"[,;、/，；]", value or "") if x.strip()]


try:
    # flow-v1 导入导出适配（设计 §7.5）：校验/编译/文本投影一律复用 flow_graph。
    from app.services.flow_graph import (
        FLOW_FORMAT,
        FlowError,
        blocking_issues,
        compile_flow,
        is_flow,
        render_text,
        validate_flow,
    )
except ImportError:  # 独立脚本运行且 app 不在 path 时，旧 32 字段功能仍可用
    FLOW_FORMAT = "flow-v1"
    blocking_issues = None
    compile_flow = None
    render_text = None
    validate_flow = None

    class FlowError(ValueError):
        """flow_graph 不可用时的占位异常（仅用于 except 子句）。"""

    def is_flow(value):
        return isinstance(value, dict) and value.get("format") == FLOW_FORMAT


try:
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
except ImportError:
    print("[ERROR] 缺少 openpyxl，请执行: pip install openpyxl", file=sys.stderr)
    sys.exit(1)


# =========================================================================
# 一、字段定义
# 字段元组: (显示列名, 字段key, 是否必填, 列宽, 下拉选项组名或None, 字段说明)
# =========================================================================
FIELDS = [
    ("用例ID",       "case_id",          True,  16, None,          "唯一标识。格式 TC-模块缩写-序号，如 TC-CALL-001。全库不可重复。"),
    ("用例名称",     "case_name",        True,  28, None,          "简洁描述测试目的，不超过40字。"),
    ("所属模块",     "module",           True,  14, "module",      "F007规定的大类：基本呼叫/补充业务/中继对接/路由呼叫/号码变换/设备管理/告警验证/安全配置/自动总机/系统工具/增值功能/辅助功能。"),
    ("子功能",       "sub_function",     True,  20, None,          "具体功能点，如 本局用户互拨、无条件前转、SIP中继出局 等。建议标注需求ID如 F101。"),
    ("产品需求ID",   "req_product_id",   False, 20, None,          "映射《IPPBX产品需求库》的 CL202012-RD-XXX，用于追溯产品需求覆盖度。多个用分号分隔。"),
    ("测试需求ID",   "req_test_id",      True,  16, None,          "映射《需求文档.md》的 F001~FB03 / N001~N018，用于追溯测试系统需求覆盖度。"),
    ("优先级",       "priority",         True,  10, "priority",    "P0=冒烟核心; P1=主功能; P2=补充/边界; P3=异常/长周期。"),
    ("用例类型",     "case_type",        True,  14, "case_type",   "功能测试/性能测试/可靠性测试/异常测试/回归测试/兼容性测试。"),
    ("被测设备型号", "device_model",     True,  16, "device_model","IPPBX100/200/600/1200 或 IPPBX-2U/3U/4U统一网关 或 全系列/其他。"),
    ("被测单板",     "board_type",       False, 14, "board_type",  "CSU/TEU/SIU/MIU/DTU/多板，涉及硬件单板时填写。"),
    ("主叫接口类型", "caller_interface", True,  16, "interface",   "主叫侧接口：FXS模拟用户/IP用户(SIP)/FXO环路中继/E1数字中继/SIP中继/无。"),
    ("被叫接口类型", "callee_interface", True,  16, "interface",   "被叫侧接口：同主叫接口类型。"),
    ("中继方向",     "trunk_direction",  False, 12, "trunk_direction","本局/出局/入局/汇接/无。中继类用例必填。"),
    ("协议类型",     "protocol",         True,  16, "protocol",    "SIP/SS7(ISUP/TUP)/PRI(DSS1)/中国1号/RTP/DTMF/多协议。"),
    ("接入方式",     "access_mode",      True,  18, "access_mode", "F001三种方式：SIP终端注册/SIP中继对接/带外管理(SSH)/带外管理(Web)/混合。"),
    ("DTMF模式",     "dtmf_mode",        False, 14, "dtmf_mode",   "带内/RFC2833/SIP INFO/不适用。涉及DTMF的用例必填（会议要求RFC2833或SIP INFO）。"),
    ("主叫号码",     "caller_number",    False, 16, None,          "主叫号码（6位分机号），如 631000。非呼叫类用例可留空。注意：号码≠账号，SIP注册认证用账号(6311000)，拨号呼叫用号码(631000)。"),
    ("被叫号码",     "callee_number",    False, 16, None,          "被叫号码或字冠（6位分机号），如 631001 / 9xxxxxx。注意：号码≠账号，SIP注册认证用账号(6311000)，拨号呼叫用号码(631000)。"),
    ("主叫设备",     "caller_device_name", False, 16, None,        "主叫侧被测设备名称（设备管理中配置的名称）。留空=执行时使用默认设备；多设备对呼对测时必填。"),
    ("被叫设备",     "callee_device_name", False, 16, None,        "被叫侧被测设备名称。留空=与主叫同设备（本机对呼）。跨机对呼时填写对端设备名称。"),
    ("前置条件",     "precondition",     True,  40, None,          "执行前必须满足的条件，编号列出，如：1.两话机已注册;2.号码已配置启用。"),
    ("测试步骤",     "test_steps",       True,  50, None,          "动作序列，编号列出每一步操作，如：1.主叫摘机;2.拨号xxx;3.被叫应答。"),
    ("预期结果",     "expected_result",  True,  40, None,          "每个步骤对应的预期现象，如：1.听拨号音;2.被叫振铃主叫听回铃音;3.通话建立。"),
    ("验证点",       "verify_points",    True,  45, None,          "自动化判定依据，精确可校验，如：SIP信令INVITE→200OK→ACK完整;CDR.EndReason=1;RTP双向。"),
    ("验证方式",     "verify_method",    True,  24, None,          "可多选，以逗号/分号/顿号/斜杠分隔：SIP信令,CDR话单,SSH命令,Web网管,RTP媒体,话机状态,告警日志,设备配置,PBX日志。"),
    ("超时时间(秒)", "timeout_sec",      False, 12, None,          "单次执行超时阈值，默认30。涉及久叫不应/闹钟等场景需调大。"),
    ("重试次数",     "retry_count",      False, 10, None,          "失败后重试次数，默认1。可靠性/假阴性敏感场景建议3。"),
    ("是否并发",     "is_concurrent",    False, 10, "yesno",       "是/否。性能/压力测试选是。"),
    ("关联抓包",     "need_capture",     False, 10, "yesno",       "是/否。需信令分析/问题定位时选是（FB01）。"),
    ("用例状态",     "status",           True,  12, "status",      "草稿/评审中/已激活/已废弃。仅已激活用例参与执行。"),
    ("设计者",       "designer",         False, 12, None,          "用例设计人员。"),
    ("创建日期",     "create_date",      False, 14, None,          "YYYY-MM-DD。"),
    ("最后修改",     "update_date",      False, 14, None,          "YYYY-MM-DD。"),
    ("备注",         "remark",           False, 30, None,          "其他说明，如依赖用例、已知缺陷、环境特殊要求等。"),
]

# case-spec-v2 导出扩展列。默认模板/导出仍使用上面的旧 32 列；只有显式
# include_spec=True 时才追加以下四列，避免破坏依赖固定列序的下游脚本。
SPEC_FIELDS = [
    ("场景ID", "scenario_id", False, 24, None, "case-spec-v2 场景模板 ID。"),
    ("场景版本", "scenario_version", False, 12, None, "case-spec-v2 场景模板版本。"),
    ("Spec评审状态", "spec_review_status", False, 16, None, "ai_draft/confirmed/approved。"),
    ("case-spec JSON", "case_spec", False, 80, None, "完整 case-spec-v2 JSON，含 slots/assertions/compiled 与覆盖率信息。"),
]

# flow-v1 导出扩展列：完整 IR（不含 position/compiled 等视图与派生状态），
# 回导时由服务端重编译。仍受 include_spec（“包含结构化扩展列”）开关控制。
FLOW_FIELDS = [
    ("flow JSON", "flow_json", False, 80, None, "完整 flow-v1 IR（不含 position/compiled），用于无损回导"),
]
ALL_FIELDS = FIELDS + SPEC_FIELDS + FLOW_FIELDS
FIELD_KEYS = [f[1] for f in FIELDS]
SPEC_FIELD_KEYS = [f[1] for f in SPEC_FIELDS]
FLOW_FIELD_KEYS = [f[1] for f in FLOW_FIELDS]
REQUIRED_KEYS = [f[1] for f in FIELDS if f[2]]
FIELD_DISPLAY = {f[1]: f[0] for f in FIELDS}


# =========================================================================
# 二、下拉选项字典
# =========================================================================
DROPDOWN_GROUPS = {
    "module": [
        "基本呼叫", "补充业务", "中继对接", "路由呼叫", "号码变换",
        "设备管理", "告警验证", "安全配置", "自动总机", "系统工具", "增值功能",
        "结果报告", "辅助功能",
    ],
    "priority": ["P0", "P1", "P2", "P3"],
    "case_type": ["功能测试", "性能测试", "可靠性测试", "异常测试", "回归测试", "兼容性测试"],
    "device_model": [
        "IPPBX100", "IPPBX200", "IPPBX600", "IPPBX1200",
        "IPPBX-2U统一网关", "IPPBX-3U统一网关", "IPPBX-4U统一网关",
        "全系列", "其他",
    ],
    "board_type": ["CSU", "TEU", "SIU", "MIU", "DTU", "多板"],
    "interface": [
        "FXS模拟用户", "IP用户(SIP)", "FXO环路中继", "E1数字中继", "SIP中继", "无",
    ],
    "trunk_direction": ["本局", "出局", "入局", "汇接", "无"],
    "protocol": ["SIP", "SS7(ISUP/TUP)", "PRI(DSS1)", "中国1号", "RTP", "DTMF", "多协议", "不适用"],
    "access_mode": [
        "SIP终端注册", "SIP中继对接", "带外管理(SSH)", "带外管理(Web)", "混合",
    ],
    "dtmf_mode": ["带内", "RFC2833", "SIP INFO", "不适用"],
    "yesno": ["是", "否"],
    "status": ["草稿", "评审中", "已激活", "已废弃"],
}

# 验证方式允许值（多选，非下拉，仅校验）。规范集合在 app.services.verify_methods，
# 此处保留模块级别名以兼容既有导入与测试。



# =========================================================================
# 三、示例用例（覆盖典型模块，体现 IPPBX 测试特点）
# =========================================================================
_TODAY = datetime.now().strftime("%Y-%m-%d")

SAMPLE_CASES = [
    {
        "case_id": "TC-CALL-001",
        "case_name": "本局FXS模拟用户互拨基本通话",
        "module": "基本呼叫",
        "sub_function": "本局用户互拨(F101)",
        "req_product_id": "CL202012-RD-001",
        "req_test_id": "F101",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "board_type": "CSU",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "trunk_direction": "本局",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "dtmf_mode": "不适用",
        "caller_number": "631000",
        "callee_number": "631001",
        "precondition": "1.两台FXS话机已接入IPPBX并注册正常(账号6311000/6311001,号码631000/631001);\n2.号码631000/631001已配置且状态为启用;\n3.主被叫具备基本呼叫权限。",
        "test_steps": "1.主叫631000摘机;\n2.拨号631001;\n3.被叫631001振铃后摘机应答;\n4.双方通话5秒;\n5.主叫挂机。",
        "expected_result": "1.主叫听到拨号音;\n2.被叫振铃，主叫听回铃音;\n3.通话建立，RTP媒体双向通畅;\n4.主叫挂机后双方均释放，被叫听忙音或静音。",
        "verify_points": "1.SIP信令完整:INVITE→100Trying→180Ringing→200OK→ACK→BYE→200OK;\n2.RTP媒体双向流通(可检测RTP包计数>0);\n3.CDR记录正确:主叫631000,被叫631001,通话时长≈5s,EndReason=1(被叫挂机)。",
        "verify_method": "SIP信令,CDR话单,RTP媒体",
        "timeout_sec": "30",
        "retry_count": "1",
        "is_concurrent": "否",
        "need_capture": "是",
        "status": "已激活",
        "designer": "自动化测试组",
        "create_date": _TODAY,
        "update_date": _TODAY,
        "remark": "基础冒烟用例，所有补充业务/中继测试的前置验证。注意：号码(631xxx)用于拨号，账号(6311xxx)用于SIP注册认证。",
    },
    {
        "case_id": "TC-SUP-001",
        "case_name": "无条件前转登记与撤销验证",
        "module": "补充业务",
        "sub_function": "无条件前转(F206)",
        "req_product_id": "CL202012-RD-038",
        "req_test_id": "F206",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "board_type": "CSU",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "trunk_direction": "本局",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "dtmf_mode": "带内",
        "caller_number": "631002",
        "callee_number": "631000",
        "precondition": "1.用户A(账号6311000,号码631000)/B(账号6311002,号码631002)/C(账号6311001,号码631001)均已注册;\n2.A具备无条件前转权限;\n3.A当前未登记任何前转。",
        "test_steps": "1.A(631000)摘机拨 *57*631001# 登记无条件前转至C;\n2.听登记成功提示音后挂机;\n3.B(631002)呼叫A(631000);\n4.C(631001)振铃后摘机接听;\n5.通话3秒后C挂机;\n6.A摘机拨 #57# 撤销前转;\n7.B再次呼叫A。",
        "expected_result": "1.A听登记成功提示音;\n2.B呼叫A后，C振铃(非A振铃);\n3.B与C通话正常;\n4.撤销后B呼叫A，A正常振铃。",
        "verify_points": "1.登记*57*后IPPBX返回成功响应(如播放确认音或SIP 200OK);\n2.B→A的INVITE被IPPBX改发至C(631001)，被叫号码变换可见;\n3.CDR中A为原被叫，C为实际接通被叫，前转标识正确;\n4.撤销#57#后B→A正常振铃，CDR被叫为A。",
        "verify_method": "SIP信令,CDR话单,话机状态",
        "timeout_sec": "60",
        "retry_count": "1",
        "is_concurrent": "否",
        "need_capture": "是",
        "status": "已激活",
        "designer": "自动化测试组",
        "create_date": _TODAY,
        "update_date": _TODAY,
        "remark": "注意F208遇忙前转与呼叫等待的优先级关系，需独立用例验证。",
    },
    {
        "case_id": "TC-TRK-001",
        "case_name": "SIP中继出局呼叫(注册模式)",
        "module": "中继对接",
        "sub_function": "SIP中继测试(F301)",
        "req_product_id": "CL202012-RD-020",
        "req_test_id": "F301;F102",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "board_type": "CSU",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "SIP中继",
        "trunk_direction": "出局",
        "protocol": "SIP",
        "access_mode": "SIP中继对接",
        "dtmf_mode": "RFC2833",
        "caller_number": "631000",
        "callee_number": "9633888",
        "precondition": "1.IPPBX WAN口SIP中继已对接测试系统(对等中继模式,端口5080);\n2.出局路由已配置:字冠9→SIP中继,号码变换去9;\n3.主叫631000(账号6311000)具备出局权限;\n4.测试系统模拟被叫633888就绪。",
        "test_steps": "1.主叫631000摘机拨 9633888;\n2.IPPBX经SIP中继向测试系统发起INVITE(被叫变换为633888);\n3.测试系统模拟被叫振铃并应答;\n4.通话5秒;\n5.主叫挂机。",
        "expected_result": "1.主叫听拨号音、回铃音;\n2.出局INVITE经WAN口5080发出,被叫号码为633888(已去9);\n3.双方通话正常;\n4.挂机后SIP BYE完整,中继释放。",
        "verify_points": "1.WAN口抓包:INVITE Request-URI被叫=633888(号码变换生效);\n2.RTP经IPPBX转发正常(主叫侧与中继侧均存在RTP流);\n3.CDR:主叫631000,被叫633888,中继方向=出局,EndReason=1;\n4.中继资源释放,无僵尸通道。",
        "verify_method": "SIP信令,CDR话单,RTP媒体",
        "timeout_sec": "30",
        "retry_count": "1",
        "is_concurrent": "否",
        "need_capture": "是",
        "status": "已激活",
        "designer": "自动化测试组",
        "create_date": _TODAY,
        "update_date": _TODAY,
        "remark": "对等中继与注册中继模式需分别覆盖;E1/FXO出局另建用例。",
    },
    {
        "case_id": "TC-MGT-001",
        "case_name": "Web网管登录与注销验证",
        "module": "设备管理",
        "sub_function": "Web网管基本功能(F401)",
        "req_product_id": "CL202012-RD-070",
        "req_test_id": "F401",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "board_type": "CSU",
        "caller_interface": "无",
        "callee_interface": "无",
        "trunk_direction": "无",
        "protocol": "不适用",
        "access_mode": "带外管理(Web)",
        "dtmf_mode": "不适用",
        "caller_number": "",
        "callee_number": "",
        "precondition": "1.IPPBX已启动,Web网管服务正常(HTTP 80/HTTPS 443);\n2.测试主机可达设备OAM/LAN口IP;\n3.默认账号 admin / ExampleProvisionPass01 可用。",
        "test_steps": "1.浏览器访问 https://<设备IP>;\n2.输入用户名admin、密码ExampleProvisionPass01登录;\n3.验证主界面加载、菜单导航可用;\n4.点击注销按钮。",
        "expected_result": "1.登录成功跳转主界面;\n2.菜单树完整加载;\n3.注销后返回登录页。",
        "verify_points": "1.HTTP响应码200,登录后存在有效Session/Cookie;\n2.主页关键DOM元素存在(菜单、状态栏);\n3.注销请求返回成功,Session失效;\n4.F503操作日志记录本次登录/注销。",
        "verify_method": "Web网管,SSH命令",
        "timeout_sec": "20",
        "retry_count": "1",
        "is_concurrent": "否",
        "need_capture": "否",
        "status": "已激活",
        "designer": "自动化测试组",
        "create_date": _TODAY,
        "update_date": _TODAY,
        "remark": "Chrome 62+兼容;HTTPS证书告警需预处理。配合F603远程管理端口配置用例。",
    },
    {
        "case_id": "TC-ALM-001",
        "case_name": "E1数字中继LOS告警上报与恢复验证",
        "module": "告警验证",
        "sub_function": "E1接口告警(F501)",
        "req_product_id": "CL202012-RD-085",
        "req_test_id": "F501;F502",
        "priority": "P1",
        "case_type": "异常测试",
        "device_model": "全系列",
        "board_type": "TEU",
        "caller_interface": "E1数字中继",
        "callee_interface": "无",
        "trunk_direction": "无",
        "protocol": "SS7(ISUP/TUP)",
        "access_mode": "带外管理(SSH)",
        "dtmf_mode": "不适用",
        "caller_number": "",
        "callee_number": "",
        "precondition": "1.TEU单板已配置E1中继,链路当前正常(无告警);\n2.SSH可登录CSU执行告警查询命令;\n3.E1物理线缆可拔插(或通过远端Shutdown端口模拟)。",
        "test_steps": "1.SSH登录查询当前E1告警状态(应无LOS);\n2.拔除E1对端线缆(或远端shutdown)注入LOS故障;\n3.等待10秒后查询告警;\n4.恢复E1线缆;\n5.等待15秒后查询告警状态。",
        "expected_result": "1.初始无LOS告警;\n2.拔线后10秒内上报LOS告警;\n3.恢复后15秒内告警自动清除;\n4.Web网管告警列表同步显示并需确认(F502)。",
        "verify_points": "1.SSH命令输出含LOS告警关键字(LFA/LOS);\n2.Web告警API/页面出现LOS告警,级别=严重;\n3.恢复后告警状态变为已恢复/清除;\n4.告警时间戳与操作时间偏差<30秒。",
        "verify_method": "SSH命令,Web网管,告警日志",
        "timeout_sec": "60",
        "retry_count": "2",
        "is_concurrent": "否",
        "need_capture": "否",
        "status": "已激活",
        "designer": "自动化测试组",
        "create_date": _TODAY,
        "update_date": _TODAY,
        "remark": "RAI/AIS/LOCK等其他E1告警类型可复用此结构,仅改注入方式与关键字。多轮验证消除假阴性。",
    },
]


# =========================================================================
# 四、样式定义
# =========================================================================
HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
HEADER_FONT = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)

CELL_FONT = Font(name="微软雅黑", size=10)
CELL_ALIGN = Alignment(horizontal="left", vertical="top", wrap_text=True)

SAMPLE_FILL = PatternFill("solid", fgColor="EAF1F8")
REQUIRED_FILL = PatternFill("solid", fgColor="FDE9D9")  # 必填列底色(字段说明sheet)

THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

TITLE_FONT = Font(name="微软雅黑", size=14, bold=True, color="1F4E79")


# =========================================================================
# 五、模板生成
# =========================================================================
def _header_cell(ws, row: int, col: int, value):
    """表头单元格统一样式。"""
    cell = ws.cell(row=row, column=col, value=value)
    cell.font = HEADER_FONT
    cell.fill = HEADER_FILL
    cell.alignment = HEADER_ALIGN
    cell.border = BORDER
    return cell


def _data_cell(ws, row: int, col: int, value=None, *, fill=None):
    """数据单元格统一样式（可选底色）。"""
    cell = ws.cell(row=row, column=col, value=value)
    cell.font = CELL_FONT
    cell.alignment = CELL_ALIGN
    cell.border = BORDER
    if fill is not None:
        cell.fill = fill
    return cell


def _write_dropdown_sheet(wb):
    """写入选项字典sheet，返回 {组名: (列字母, 起始行, 结束行)}"""
    ws = wb.create_sheet("选项字典", 2)
    ws.sheet_state = "visible"
    group_meta = {}
    for col_idx, (gname, options) in enumerate(DROPDOWN_GROUPS.items(), start=1):
        col = get_column_letter(col_idx)
        ws.cell(row=1, column=col_idx, value=gname).font = HEADER_FONT
        ws.cell(row=1, column=col_idx).fill = HEADER_FILL
        ws.cell(row=1, column=col_idx).alignment = HEADER_ALIGN
        for r, opt in enumerate(options, start=2):
            ws.cell(row=r, column=col_idx, value=opt).font = CELL_FONT
        group_meta[gname] = (col, 2, 1 + len(options))
        ws.column_dimensions[col].width = 18
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"
    return group_meta


def generate_template(path):
    """生成完整的 Excel 测试用例模板"""
    wb = openpyxl.Workbook()

    # ---------- Sheet1: 测试用例 ----------
    ws = wb.active
    ws.title = "测试用例"

    # 标题行(第1行)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(FIELDS))
    title_cell = ws.cell(row=1, column=1, value="IPPBX自动化回归测试 - 测试用例模板")
    title_cell.font = TITLE_FONT
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    # 表头(第2行)
    for col_idx, (display, key, req, width, grp, desc) in enumerate(FIELDS, start=1):
        cell = _header_cell(ws, 2, col_idx, display)
        # 批注: 字段说明 + 是否必填
        req_tag = "【必填】" if req else "【选填】"
        cmt = Comment(f"{req_tag}{desc}", "模板工具")
        cmt.width = 320
        cmt.height = 90
        cell.comment = cmt
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.row_dimensions[2].height = 32

    # 示例用例(第3行起)
    for r_offset, case in enumerate(SAMPLE_CASES):
        r = 3 + r_offset
        for col_idx, (display, key, req, width, grp, desc) in enumerate(FIELDS, start=1):
            _data_cell(ws, r, col_idx, case.get(key, ""), fill=SAMPLE_FILL)
        ws.row_dimensions[r].height = 80

    # 留空行供填写(示例后空10行,带边框)
    for r in range(3 + len(SAMPLE_CASES), 3 + len(SAMPLE_CASES) + 10):
        for col_idx in range(1, len(FIELDS) + 1):
            _data_cell(ws, r, col_idx)

    ws.freeze_panes = "C3"  # 冻结表头+前两列(ID/名称)

    # ---------- Sheet2: 字段说明 ----------
    ws2 = wb.create_sheet("字段说明", 1)
    headers2 = ["列", "字段名", "字段key", "是否必填", "下拉选项", "说明"]
    for c, h in enumerate(headers2, start=1):
        _header_cell(ws2, 1, c, h)
    for r, (display, key, req, width, grp, desc) in enumerate(FIELDS, start=2):
        row_vals = [
            get_column_letter(r - 1),
            display, key,
            "必填" if req else "选填",
            "、".join(DROPDOWN_GROUPS[grp]) if grp else "—",
            desc,
        ]
        for c, v in enumerate(row_vals, start=1):
            cell = _data_cell(ws2, r, c, v)
            if req and c == 4:
                cell.fill = REQUIRED_FILL
    ws2.column_dimensions["A"].width = 6
    ws2.column_dimensions["B"].width = 16
    ws2.column_dimensions["C"].width = 18
    ws2.column_dimensions["D"].width = 10
    ws2.column_dimensions["E"].width = 40
    ws2.column_dimensions["F"].width = 60
    ws2.freeze_panes = "A2"
    ws2.row_dimensions[1].height = 24

    # ---------- Sheet3: 选项字典 ----------
    group_meta = _write_dropdown_sheet(wb)

    # ---------- 给测试用例sheet添加数据校验(下拉) ----------
    for col_idx, (display, key, req, width, grp, desc) in enumerate(FIELDS, start=1):
        if not grp:
            continue
        col_letter = get_column_letter(col_idx)
        gcol, gstart, gend = group_meta[grp]
        formula = f"=选项字典!${gcol}${gstart}:${gcol}${gend}"
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        dv.error = f"请从下拉列表选择有效的{display}"
        dv.errorTitle = "输入无效"
        dv.prompt = f"选择{display}"
        dv.promptTitle = display
        # 应用到第3行至第1000行
        dv.add(f"{col_letter}3:{col_letter}1000")
        ws.add_data_validation(dv)

    # ---------- Sheet0: 使用说明 ----------
    ws0 = wb.create_sheet("使用说明", 0)
    usage_lines = [
        ("IPPBX自动化测试用例模板 - 使用说明", TITLE_FONT, True),
        ("", None, False),
        ("一、模板结构", Font(name="微软雅黑", size=11, bold=True, color="1F4E79"), False),
        ("  1. 测试用例：主录入页，每行一个用例。第3~7行为示例用例(蓝色底)，可直接参考后覆盖。", CELL_FONT, False),
        ("  2. 字段说明：全部字段的含义、是否必填、下拉选项清单。", CELL_FONT, False),
        ("  3. 选项字典：所有下拉选项的源数据，修改此处可扩展枚举值。", CELL_FONT, False),
        ("", None, False),
        ("二、录入规范", Font(name="微软雅黑", size=11, bold=True, color="1F4E79"), False),
        ("  · 用例ID全局唯一，格式 TC-模块缩写-序号，如 TC-CALL-001、TC-SUP-001。", CELL_FONT, False),
        ("  · 多值字段(产品需求ID/测试需求ID)用分号 ; 分隔；验证方式用逗号 , 分隔。", CELL_FONT, False),
        ("  · 前置条件/测试步骤/预期结果/验证点：用换行(Alt+Enter)编号列出，保持可读性。", CELL_FONT, False),
        ("  · 带下划线红色标记的字段为必填，导入时缺失将校验失败。", CELL_FONT, False),
        ("", None, False),
        ("三、需求映射(双追溯)", Font(name="微软雅黑", size=11, bold=True, color="1F4E79"), False),
        ("  · 产品需求ID → CL202012-RD-XXX：《IPPBX产品需求库》，追溯产品功能覆盖。", CELL_FONT, False),
        ("  · 测试需求ID → F001~FB03：《需求文档.md》，追溯测试系统功能覆盖。", CELL_FONT, False),
        ("  · 两者形成双向追溯矩阵，确保不遗漏。", CELL_FONT, False),
        ("", None, False),
        ("四、导入导出", Font(name="微软雅黑", size=11, bold=True, color="1F4E79"), False),
        ("  命令行工具 testcase_io.py：", CELL_FONT, False),
        ("    生成模板: python testcase_io.py generate -o 模板.xlsx", Font(name="Consolas", size=10), False),
        ("    导入用例: python testcase_io.py import -i 模板.xlsx -o cases.json", Font(name="Consolas", size=10), False),
        ("    导出用例: python testcase_io.py export -i cases.json -o 导出.xlsx", Font(name="Consolas", size=10), False),
        ("    校验用例: python testcase_io.py validate -i 模板.xlsx", Font(name="Consolas", size=10), False),
        ("", None, False),
        ("五、模块编号建议", Font(name="微软雅黑", size=11, bold=True, color="1F4E79"), False),
        ("  CALL=基本呼叫  SUP=补充业务  TRK=中继对接  RT=路由呼叫  NUM=号码变换", CELL_FONT, False),
        ("  MGT=设备管理  ALM=告警验证  SEC=安全配置  AA=自动总机  TOOL=系统工具", CELL_FONT, False),
    ]
    for r, (text, font, is_title) in enumerate(usage_lines, start=1):
        cell = ws0.cell(row=r, column=1, value=text)
        if font:
            cell.font = font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
        if is_title:
            ws0.row_dimensions[r].height = 28
    ws0.column_dimensions["A"].width = 95
    ws0.sheet_view.showGridLines = False

    # 保存
    out = Path(path)
    wb.save(out)
    return out


# =========================================================================
# 六、导入
# =========================================================================
def import_excel(path):
    """从 Excel 导入测试用例，返回 list[dict]。自动跳过标题行与空行。"""
    wb = openpyxl.load_workbook(path, data_only=True)
    if "测试用例" not in wb.sheetnames:
        raise ValueError(f"工作簿缺少'测试用例'sheet，现有: {wb.sheetnames}")
    ws = wb["测试用例"]

    # 定位表头行：模板为第 2 行（第 1 行是说明），export_excel 导出为第 1 行。
    # 以「用例ID」表头为准自动识别，保证导出文件可回读导入。
    id_header = FIELDS[0][0]
    header_row = 2
    for r in range(1, min(4, ws.max_row) + 1):
        row_vals = [
            str(ws.cell(row=r, column=c).value or "").strip()
            for c in range(1, ws.max_column + 1)
        ]
        if id_header in row_vals:
            header_row = r
            break
    headers = {}
    for c in range(1, ws.max_column + 1):
        v = ws.cell(row=header_row, column=c).value
        if v:
            headers[str(v).strip()] = c

    # 建立列名->key映射；兼容旧 32 列文件与末尾追加 case-spec 的扩展文件。
    col_to_key = {}
    for display, key, *_ in ALL_FIELDS:
        if display in headers:
            col_to_key[headers[display]] = key

    cases = []
    for r in range(header_row + 1, ws.max_row + 1):
        row_has_data = any(
            ws.cell(row=r, column=c).value not in (None, "")
            for c in col_to_key
        )
        if not row_has_data:
            continue
        case = {}
        for c, key in col_to_key.items():
            val = ws.cell(row=r, column=c).value
            if val is None:
                val = ""
            elif isinstance(val, datetime):
                val = val.strftime("%Y-%m-%d")
            else:
                val = str(val).strip()
            case[key] = val
        cases.append(case)
    return cases


# =========================================================================
# 七、导出
# =========================================================================
def _case_spec_for_export(case: dict) -> dict | None:
    """优先读取独立 case_spec 字段，再兼容模型 steps 中的 case-spec-v2。"""
    value = case.get("case_spec")
    if value in (None, ""):
        value = case.get("steps")
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    if isinstance(value, dict) and value.get("format") == CASE_SPEC_FORMAT:
        return value
    return None


def _flow_from_any(value) -> dict | None:
    """把 dict / JSON 字符串统一成 flow-v1 IR；不是 flow 返回 None。"""
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    return value if is_flow(value) else None


def _case_flow_for_export(case: dict) -> dict | None:
    """按 flow_json → steps → case_spec 的顺序取 flow-v1 IR。

    API 导出路径把 ``item.steps`` 塞进 ``case_spec``，因此这里同时兼容两者；
    真正的 case-spec-v2 不会被误判为 flow。
    """
    for key in ("flow_json", "flow_json_str", "flow_json_text", "steps", "case_spec"):
        flow = _flow_from_any(case.get(key))
        if flow is not None:
            return flow
    return None


# 导出时必须剥离的视图/派生状态：position（节点视图坐标）、compiled（编译快照）、
# history/review_log（审计数据）。回导由服务端重编译，派生状态不得往返。
_FLOW_EXPORT_DROP_KEYS = ("compiled", "test_steps", "history", "review_log")
_FLOW_NODE_VIEW_KEYS = ("position", "selected", "collapsed", "width", "height")


def _strip_flow_for_export(flow: dict) -> dict:
    """返回去掉视图/派生状态后的 IR 副本（供 flow_json 列）。"""
    result = {
        key: copy.deepcopy(value)
        for key, value in flow.items()
        if key not in _FLOW_EXPORT_DROP_KEYS
    }
    nodes = result.get("nodes")
    if isinstance(nodes, list):
        result["nodes"] = [
            {k: copy.deepcopy(v) for k, v in node.items() if k not in _FLOW_NODE_VIEW_KEYS}
            if isinstance(node, dict) else node
            for node in nodes
        ]
    return result


def _export_field_specs(cases, *, include_spec: bool, include_flow: bool | None):
    """本次导出的列定义。

    旧 32 列永远在前且顺序不变；case-spec 扩展列由 ``include_spec`` 控制；
    flow JSON 列默认跟随 ``include_spec``（可用 ``include_flow`` 单独覆盖），
    且仅当批次里确有 flow 用例时才追加，避免给纯文本用例加无效列。
    """
    fields = FIELDS + SPEC_FIELDS if include_spec else FIELDS
    flow_enabled = include_spec if include_flow is None else include_flow
    if flow_enabled and any(_case_flow_for_export(case) is not None for case in cases):
        fields = fields + FLOW_FIELDS
    return fields


def flow_downgrade_warnings(cases, *, include_flow: bool) -> list[str]:
    """未导出 flow JSON 时，逐条提示回导会降级为纯文本用例。"""
    if include_flow:
        return []
    warnings: list[str] = []
    for case in cases:
        if _case_flow_for_export(case) is None:
            continue
        case_id = str(case.get("case_id") or "?").strip() or "?"
        warnings.append(f"{case_id}: 导出未包含 flow JSON，回导将降级为文本用例")
    return warnings


def serialize_cases(
    cases,
    *,
    include_spec: bool = False,
    include_flow: bool | None = None,
) -> list[dict]:
    """生成可回导的行数据。

    - ``include_spec``：UI/API 现有开关，语义为“包含结构化扩展列”（case-spec）；
    - ``include_flow``：flow JSON 列开关，缺省跟随 ``include_spec``；
    - JSON 导出保留 case_spec / flow_json 对象，Excel 单元格再序列化。
    """
    fields = _export_field_specs(cases, include_spec=include_spec, include_flow=include_flow)
    rows: list[dict] = []
    for case in cases:
        row = {}
        for _display, key, _req, _width, _grp, _desc in fields:
            if key == "case_spec":
                row[key] = _case_spec_for_export(case)
            elif key == "flow_json":
                flow = _case_flow_for_export(case)
                row[key] = _strip_flow_for_export(flow) if flow is not None else None
            else:
                row[key] = case.get(key, "")
        rows.append(row)
    return rows


def export_excel(cases, path, *, include_spec: bool = False, include_flow: bool | None = None):
    """将用例列表导出为 Excel；默认保持旧 32 列，扩展列显式追加到末尾。"""
    fields = _export_field_specs(cases, include_spec=include_spec, include_flow=include_flow)
    rows = serialize_cases(cases, include_spec=include_spec, include_flow=include_flow)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "测试用例"

    # 表头
    for col_idx, (display, key, req, width, grp, desc) in enumerate(fields, start=1):
        _header_cell(ws, 1, col_idx, display)
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.row_dimensions[1].height = 32

    # 数据
    for r_offset, row in enumerate(rows):
        r = 2 + r_offset
        for col_idx, (display, key, req, width, grp, desc) in enumerate(fields, start=1):
            val = row.get(key, "")
            if isinstance(val, (dict, list)):
                val = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
            _data_cell(ws, r, col_idx, val)
        ws.row_dimensions[r].height = 70

    ws.freeze_panes = "C2"

    # 选项字典sheet(供下拉)
    _write_dropdown_sheet(wb)

    out = Path(path)
    wb.save(out)
    return out


def export_json(cases, path, *, include_spec: bool = False, include_flow: bool | None = None):
    """导出可再次导入的 JSON 列表；默认保持旧 32 字段。"""
    out = Path(path)
    out.write_text(
        json.dumps(
            serialize_cases(cases, include_spec=include_spec, include_flow=include_flow),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return out


# =========================================================================
# 八、校验
# =========================================================================
ID_PATTERN = re.compile(r"^TC-[A-Z]+-\d{3,}$")
_VALID_SPEC_REVIEW_STATUSES = {"ai_draft", "confirmed", "approved"}


def _is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _split_source_sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[。；;\n]", text or "") if part.strip()]


def _looks_like_case_spec(value) -> bool:
    if not isinstance(value, dict):
        return False
    return value.get("format") == CASE_SPEC_FORMAT or (
        "scenario_id" in value and ("slots" in value or "compiled" in value)
    ) or all(key in value for key in ("slots", "assertions", "compiled"))


# flow JSON 列名（含兼容别名）；Excel 单元格文本同样是合法来源。
_FLOW_RAW_KEYS = ("flow_json", "flow_json_str", "flow_json_text")
# 导入时必须忽略的派生/审计状态：编译快照由服务端重算，历史与评审日志不跨用例搬运。
_FLOW_IMPORT_DROP_KEYS = ("compiled", "test_steps", "history", "review_log")


def _raw_flow_payload(case: dict):
    """取行内的 flow 载荷（原样，可能是 dict 或 JSON 字符串）；没有返回 None。"""
    for key in _FLOW_RAW_KEYS:
        value = case.get(key)
        if not _is_blank(value):
            return value
    for key in ("steps", "case_spec"):
        flow = _flow_from_any(case.get(key))
        if flow is not None:
            return flow
    return None


def _flow_status_value(case: dict) -> str:
    value = case.get("status")
    return str(getattr(value, "value", value) or "").strip()


def _existing_steps(existing) -> dict | None:
    """既有用例（dict 或模型）的 steps；JSON 字符串也解析。"""
    if existing is None:
        return None
    steps = existing.get("steps") if isinstance(existing, dict) else getattr(existing, "steps", None)
    if isinstance(steps, str) and steps.strip():
        try:
            steps = json.loads(steps)
        except (ValueError, TypeError):
            return None
    return steps if isinstance(steps, dict) else None


def flow_text_import_blocked(case: dict, existing) -> bool:
    """导入更新路径的门禁：目标已是 flow-v1 时，纯文本行不得覆盖 IR。

    设计 §7.5：只含文本列、目标用例是 flow → 按 NL 编辑走 sync-text，由用户
    确认变更摘要；这里只负责拦住静默覆盖。
    """
    if existing is None or _raw_flow_payload(case) is not None:
        return False
    if not is_flow(_existing_steps(existing)):
        return False
    return not _is_blank(case.get("test_steps"))


def _normalize_case_flow(case: dict, tag: str) -> list[str]:
    """解析导入的 flow-v1 IR，服务端重编译并重算 ``test_steps``（设计 §7.5）。

    - 忽略导入文件里的 ``compiled``（防篡改快照），一律以服务端编译结果为准；
    - ``test_steps`` 只由渲染器写入（C3：文本恒等渲染文本），不落库导入的文本；
    - 评审状态固定 ``ai_draft``，状态强制 ``评审中``（除非行内明确 已废弃），
      绝不允许导入直接激活。
    """
    raw = _raw_flow_payload(case)
    if raw is None:
        return []
    if _looks_like_case_spec(case.get("case_spec")):
        return [f"{tag} flow_conflict: 不能同时导入 case-spec 与 flow"]
    if compile_flow is None or validate_flow is None or render_text is None:
        return [f"{tag} flow_import_unavailable: 缺少 flow_graph 模块，无法校验导入的 flow"]

    errors: list[str] = []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return [f"{tag} flow_invalid: flow JSON 解析失败"]
    if not isinstance(raw, dict):
        return [f"{tag} flow_invalid: flow 必须是对象或合法 JSON 字符串"]
    if raw.get("format") != FLOW_FORMAT:
        errors.append(f"{tag} flow_invalid: format 必须为 {FLOW_FORMAT}")

    nodes = raw.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        errors.append(f"{tag} flow_invalid: nodes 必须是非空数组")
    elif any(not isinstance(node, dict) for node in nodes):
        errors.append(f"{tag} flow_invalid: nodes 元素必须是对象")
    else:
        seen: set[str] = set()
        for node in nodes:
            node_id = str(node.get("id") or "")
            if node_id in seen:
                errors.append(f"{tag} flow_invalid: 节点 id 重复: {node_id}")
            seen.add(node_id)
    if not isinstance(raw.get("edges"), list):
        errors.append(f"{tag} flow_invalid: edges 必须是数组")
    if errors:
        return errors

    flow = copy.deepcopy(raw)
    for key in _FLOW_IMPORT_DROP_KEYS:
        flow.pop(key, None)
    flow["format"] = FLOW_FORMAT
    if not isinstance(flow.get("snapshot"), dict):
        flow["snapshot"] = {}
    if not isinstance(flow.get("ignored_sentences"), list):
        flow["ignored_sentences"] = []
    if not isinstance(flow.get("review_log"), list):
        flow["review_log"] = []

    # 服务端重编译：忽略任何导入的 compiled，变量取行内主被叫与 parameters。
    parameters = case.get("parameters")
    variables = {
        "caller": case.get("caller_number"),
        "callee": case.get("callee_number"),
        **(parameters if isinstance(parameters, dict) else {}),
    }
    try:
        flow["compiled"] = compile_flow(flow, variables)
    except (FlowError, KeyError, TypeError, ValueError) as exc:
        return [f"{tag} flow_invalid: 编译失败: {exc}"]

    case["test_steps"] = render_text(flow, case=case)
    case["steps"] = flow
    case.pop("steps_structured", None)
    if _flow_status_value(case) != "已废弃":
        case["status"] = "评审中"
    case["spec_review_status"] = "ai_draft"
    if not _looks_like_case_spec(case.get("case_spec")):
        case.pop("case_spec", None)

    issues = validate_flow(
        flow,
        case=case,
        test_steps=case["test_steps"],
        check_compiled=True,
        rendered=case["test_steps"],
    )
    # 导入是"进入草稿编辑"，不是激活：缺判据/存在 unmapped/未定义变量都属草稿态，
    # 落库后仍会被激活门禁拦住。只拒绝结构/编译级问题，否则存量 flow 用例导出后
    # 无法回导（违反 §7.5 往返不降级）。
    draft_level_rules = {"C8", "C10"}
    blocking = []
    for issue in issues:
        if issue.get("level") != "block":
            continue
        rule = str(issue.get("rule") or "")
        message = str(issue.get("message") or "")
        if rule in draft_level_rules or rule.startswith("C9"):
            continue
        if rule == "C11" and "未定义" in message:
            continue
        blocking.append(issue)
    return [
        f"{tag} flow_invalid: [{issue.get('rule')}] {issue.get('message')}"
        for issue in blocking
    ]


def _normalize_case_spec(case: dict, tag: str) -> list[str]:
    """解析并重新编译导入的 case-spec，拒绝只有场景元数据的半成品。

    校验复用 Plan/spec 唯一信任边界；通过后把规范化的 spec 写回 ``steps``，
    供 repository 落库。旧 32 字段文件没有场景字段，行为保持不变。
    """
    if _raw_flow_payload(case) is not None:
        return []  # flow 行由 _normalize_case_flow 负责（含 spec/flow 冲突判定）

    raw_spec = case.get("case_spec")
    if _is_blank(raw_spec):
        raw_spec = case.get("case_spec_json")
    if _is_blank(raw_spec):
        steps = case.get("steps")
        raw_spec = steps if _looks_like_case_spec(steps) else None

    metadata_present = any(
        not _is_blank(case.get(key))
        for key in ("scenario_id", "scenario_version", "spec_review_status")
    )
    if raw_spec is None:
        if metadata_present:
            return [f"{tag} case_spec_missing: 提供场景元数据时必须同时提供完整合法 case-spec"]
        return []

    if isinstance(raw_spec, str):
        try:
            raw_spec = json.loads(raw_spec)
        except (ValueError, TypeError):
            return [f"{tag} case_spec_invalid: case-spec JSON 解析失败"]
    if not isinstance(raw_spec, dict):
        return [f"{tag} case_spec_invalid: case-spec 必须是对象或合法 JSON 字符串"]

    # 允许 case-spec 列只保存 slots/assertions/compiled 核心载荷，场景 ID/版本
    # 由同一行的元数据列补齐；两者都有时必须一致。
    spec_source = dict(raw_spec)
    errors: list[str] = []
    column_scenario_id = str(case.get("scenario_id") or "").strip()
    column_version = case.get("scenario_version")
    parsed_column_version = None
    if not _is_blank(column_version):
        try:
            parsed_column_version = int(column_version)
        except (ValueError, TypeError):
            errors.append(f"{tag} case_spec_invalid: scenario_version 列必须是正整数")
        else:
            if isinstance(column_version, bool) or parsed_column_version <= 0:
                errors.append(f"{tag} case_spec_invalid: scenario_version 列必须是正整数")

    has_core_payload = all(key in spec_source for key in ("slots", "assertions", "compiled"))
    if "format" not in spec_source and has_core_payload:
        spec_source["format"] = CASE_SPEC_FORMAT
    if spec_source.get("format") != CASE_SPEC_FORMAT:
        errors.append(f"{tag} case_spec_invalid: format 必须为 {CASE_SPEC_FORMAT}")

    scenario_id = spec_source.get("scenario_id") or column_scenario_id
    if not isinstance(scenario_id, str) or not scenario_id.strip():
        errors.append(f"{tag} case_spec_invalid: scenario_id 必须是非空字符串")
    if column_scenario_id and column_scenario_id != scenario_id:
        errors.append(f"{tag} case_spec_mismatch: scenario_id 列与 case-spec 不一致")

    raw_version = spec_source.get("scenario_version", parsed_column_version)
    if isinstance(raw_version, bool):
        errors.append(f"{tag} case_spec_invalid: scenario_version 必须是正整数")
        scenario_version = None
    else:
        try:
            scenario_version = int(raw_version)
        except (ValueError, TypeError):
            scenario_version = None
            errors.append(f"{tag} case_spec_invalid: scenario_version 必须是正整数")
        else:
            if scenario_version <= 0 or str(raw_version).strip() != str(scenario_version):
                errors.append(f"{tag} case_spec_invalid: scenario_version 必须是正整数")
    if parsed_column_version is not None and parsed_column_version != scenario_version:
        errors.append(f"{tag} case_spec_mismatch: scenario_version 列与 case-spec 不一致")

    if not isinstance(spec_source.get("slots"), dict):
        errors.append(f"{tag} case_spec_invalid: slots 必须是对象")
    if not isinstance(spec_source.get("assertions"), list):
        errors.append(f"{tag} case_spec_invalid: assertions 必须是数组")
    compiled = spec_source.get("compiled")
    compiled_steps = compiled.get("steps") if isinstance(compiled, dict) else None
    if not isinstance(compiled_steps, list) or not compiled_steps:
        errors.append(f"{tag} case_spec_invalid: compiled.steps 必须是非空数组")
    elif any(not isinstance(step, dict) for step in compiled_steps):
        errors.append(f"{tag} case_spec_invalid: compiled.steps 元素必须是对象")
    if "needs_review" in spec_source and not isinstance(spec_source.get("needs_review"), bool):
        errors.append(f"{tag} case_spec_invalid: needs_review 必须是布尔值")

    spec_case_id = str(raw_spec.get("case_id") or "").strip()
    case_id = str(case.get("case_id") or "").strip()
    if spec_case_id and case_id and spec_case_id != case_id:
        errors.append(f"{tag} case_spec_mismatch: case_id 与用例列不一致")

    column_review = str(case.get("spec_review_status") or "").strip()
    spec_review = str(raw_spec.get("review_status") or "").strip()
    if column_review and spec_review and column_review != spec_review:
        errors.append(f"{tag} case_spec_mismatch: spec_review_status 列与 case-spec 不一致")
    review_status = column_review or spec_review or "ai_draft"
    if review_status not in _VALID_SPEC_REVIEW_STATUSES:
        errors.append(
            f"{tag} spec_review_invalid: 合法状态为 {', '.join(sorted(_VALID_SPEC_REVIEW_STATUSES))}"
        )
    status = getattr(case.get("status"), "value", case.get("status"))
    if status == "已激活" and review_status != "approved":
        errors.append(f"{tag} spec_not_approved: 已激活用例必须导入 approved case-spec")

    if errors:
        return errors
    if plan_preview is None:
        return [f"{tag} case_spec_validation_unavailable: 缺少 case-spec 校验模块"]

    source_text = str(case.get("test_steps") or "")
    if "coverage" not in raw_spec and "uncovered" not in raw_spec:
        # compile_spec 的原始产物没有 coverage；不虚构覆盖，声明全部原句待复核。
        uncovered = _split_source_sentences(source_text)
    else:
        uncovered = raw_spec.get("uncovered", [])
    case_kind = "capacity" if raw_spec.get("category") == "capacity" else "functional"
    if CATALOG is not None:
        try:
            category = CATALOG.get(scenario_id, scenario_version).get("category")
            case_kind = "capacity" if category == "capacity" else "functional"
        except KeyError:
            pass  # 统一由 plan_preview 返回 scenario_unknown
    plan = {
        "case_id": case.get("case_id"),
        "case_kind": case_kind,
        "scenario_id": scenario_id,
        "scenario_version": scenario_version,
        "slots": raw_spec.get("slots") or {},
        "assertions": raw_spec.get("assertions"),
        "coverage": raw_spec.get("coverage", []),
        "uncovered": uncovered,
        "confidence": raw_spec.get("confidence", 0.0),
        "needs_review": raw_spec.get("needs_review", False),
    }
    try:
        spec, plan_errors = plan_preview(SimpleNamespace(**case), plan)
    except (KeyError, TypeError, ValueError) as exc:
        return [f"{tag} case_spec_invalid: {exc}"]
    if plan_errors or spec is None:
        return [f"{tag} case_spec_invalid: {error}" for error in (plan_errors or ["compile_invalid"])]

    input_digest = compiled.get("template_digest") if isinstance(compiled, dict) else None
    current_digest = spec["compiled"]["template_digest"]
    historical_snapshot = bool(input_digest and input_digest != current_digest)
    if not historical_snapshot:
        if compiled_steps != spec["compiled"]["steps"]:
            errors.append(f"{tag} case_spec_mismatch: compiled.steps 与当前模板编译结果不一致")
        if input_digest and input_digest != current_digest:
            errors.append(f"{tag} case_spec_mismatch: compiled.template_digest 与当前模板不一致")
        for key in ("category", "evidence"):
            if key in raw_spec and raw_spec[key] != spec[key]:
                errors.append(f"{tag} case_spec_mismatch: {key} 与当前模板不一致")
    if errors:
        return errors

    if historical_snapshot:
        # 设计契约：执行只读 compiled 快照，模板升级只影响新用例。历史 digest
        # 不同的合法 spec 必须原样保留，不能因当前模板漂移而拒绝或重编译。
        spec["compiled"] = compiled
        spec["template_drift"] = True
        if review_status != "approved":
            spec["needs_review"] = True
    elif isinstance(compiled.get("compiled_at"), str):
        # 当前模板强校验通过后保留审计时间戳，其余执行字段以确定性编译结果为准。
        spec["compiled"]["compiled_at"] = compiled["compiled_at"]
    spec["review_status"] = review_status
    spec["needs_review"] = False if review_status == "approved" else bool(spec.get("needs_review"))
    case["case_spec"] = spec
    case["steps"] = spec
    case["scenario_id"] = spec["scenario_id"]
    case["scenario_version"] = spec["scenario_version"]
    case["spec_review_status"] = review_status
    if assertions_to_verify_method is not None:
        case["verify_method"] = assertions_to_verify_method(spec)
    return []


def validate_case(case, idx=None, *, existing=None):
    """校验单个用例，返回错误信息列表；合法 case-spec / flow 会就地规范化。

    ``existing`` 为该 case_id 在库中的既有用例（dict 或模型），用于导入更新
    路径的门禁：目标已是 flow-v1 时，纯文本行不得覆盖 IR。
    """
    if not isinstance(case, dict):
        return [f"[行{idx}] 用例必须是对象"]
    errors = []
    tag = f"[行{idx} {case.get('case_id','?')}]" if idx else f"[{case.get('case_id','?')}]"

    # 必填
    for key in REQUIRED_KEYS:
        if not str(case.get(key, "")).strip():
            errors.append(f"{tag} 必填字段缺失: {FIELD_DISPLAY[key]}({key})")

    # ID格式
    cid = str(case.get("case_id", "")).strip()
    if cid and not ID_PATTERN.match(cid):
        errors.append(f"{tag} 用例ID格式不符，应为 TC-模块缩写-序号(如TC-CALL-001)，当前: {cid}")

    # ID唯一性由调用方检查(此处仅单条)

    # 枚举值校验
    for display, key, req, width, grp, desc in FIELDS:
        if not grp:
            continue
        val = str(case.get(key, "")).strip()
        if not val:
            continue
        allowed = DROPDOWN_GROUPS[grp]
        if val not in allowed:
            errors.append(f"{tag} {display}值'{val}'不在允许范围: {'/'.join(allowed)}")

    # 验证方式(多选)
    vm = str(case.get("verify_method", "")).strip()
    if vm:
        for item in split_verify_methods(vm):
            if item not in VERIFY_METHODS:
                errors.append(f"{tag} 验证方式'{item}'无效，允许: {'/'.join(sorted(VERIFY_METHODS))}")

    # 日期格式
    for dk in ("create_date", "update_date"):
        dv = str(case.get(dk, "")).strip()
        if dv and not re.match(r"^\d{4}-\d{2}-\d{2}$", dv):
            errors.append(f"{tag} {dk}格式应为YYYY-MM-DD，当前: {dv}")

    # 数字字段
    for nk in ("timeout_sec", "retry_count"):
        nv = str(case.get(nk, "")).strip()
        if nv and not nv.isdigit():
            errors.append(f"{tag} {nk}应为数字，当前: {nv}")

    errors.extend(_normalize_case_spec(case, tag))
    errors.extend(_normalize_case_flow(case, tag))
    if flow_text_import_blocked(case, existing):
        errors.append(
            f"{tag} flow_text_import_blocked: 目标用例已是 flow-v1，不能用文本列覆盖 IR，"
            "请先在编辑器用 NL 同步（sync-text）确认变更"
        )
    return errors


def _existing_lookup(existing) -> dict:
    """把既有用例集合规整为 {case_id: case}；None 返回空表。"""
    if existing is None:
        return {}
    if isinstance(existing, dict):
        return existing
    lookup = {}
    for item in existing:
        cid = item.get("case_id") if isinstance(item, dict) else getattr(item, "case_id", None)
        if cid:
            lookup[str(cid).strip()] = item
    return lookup


def validate_cases_detailed(cases, *, existing=None) -> list[dict]:
    """校验用例列表，返回带行号的统一错误结构（供 API/dry-run 使用）。

    ``existing`` 传入库里既有用例（iterable 或 {case_id: case}）时，会拦截
    “纯文本行覆盖既有 flow 用例”的导入（设计 §7.5）；不传则保持旧行为。
    """
    all_errors: list[dict] = []
    seen_ids = {}
    lookup = _existing_lookup(existing)
    for i, case in enumerate(cases, start=1):
        cid = str(case.get("case_id", "")).strip() if isinstance(case, dict) else ""
        for message in validate_case(case, idx=i, existing=lookup.get(cid) if cid else None):
            all_errors.append({"row": i, "field": "", "message": message})
        if cid:
            if cid in seen_ids:
                all_errors.append({
                    "row": i,
                    "field": "case_id",
                    "message": f"[行{i}] 用例ID重复: {cid} (首次出现在行{seen_ids[cid]})",
                })
            else:
                seen_ids[cid] = i
    return all_errors


def validate_cases(cases, *, existing=None):
    """校验用例列表(含ID唯一性)，返回错误字符串列表。"""
    return [error["message"] for error in validate_cases_detailed(cases, existing=existing)]


# =========================================================================
# 九、CLI
# =========================================================================
def _cmd_generate(args):
    out = generate_template(args.output)
    print(f"[OK] 模板已生成: {out}")
    print(f"     字段数: {len(FIELDS)} | 示例用例: {len(SAMPLE_CASES)} | 下拉组: {len(DROPDOWN_GROUPS)}")


def _cmd_import(args):
    cases = import_excel(args.input)
    print(f"[OK] 导入完成: {args.input}")
    print(f"     用例数: {len(cases)}")
    # 可选校验
    errors = validate_cases(cases)
    if errors:
        print(f"[WARN] 发现 {len(errors)} 处校验问题:")
        for e in errors[:20]:
            print(f"  - {e}")
        if len(errors) > 20:
            print(f"  ... 还有 {len(errors)-20} 处")
    else:
        print("[OK] 校验通过，无错误")
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(cases, f, ensure_ascii=False, indent=2)
        print(f"[OK] 已保存JSON: {args.output}")


def _cmd_export(args):
    with open(args.input, "r", encoding="utf-8") as f:
        cases = json.load(f)
    include_flow = args.include_flow if args.include_flow is not None else args.include_spec
    if args.format == "json":
        out = export_json(
            cases, args.output, include_spec=args.include_spec, include_flow=include_flow
        )
    else:
        out = export_excel(
            cases, args.output, include_spec=args.include_spec, include_flow=include_flow
        )
    print(f"[OK] 导出完成: {out}")
    print(f"     用例数: {len(cases)} | case-spec 扩展列: {'是' if args.include_spec else '否'}")
    for warning in flow_downgrade_warnings(cases, include_flow=include_flow):
        print(f"[WARN] {warning}")


def _cmd_validate(args):
    cases = import_excel(args.input)
    errors = validate_cases(cases)
    print(f"[INFO] 用例数: {len(cases)}")
    if not errors:
        print("[OK] 全部校验通过")
    else:
        print(f"[FAIL] 发现 {len(errors)} 处错误:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="IPPBX测试用例Excel模板工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate", help="生成Excel模板")
    p_gen.add_argument("-o", "--output", default="IPPBX测试用例模板.xlsx", help="输出文件路径")
    p_gen.set_defaults(func=_cmd_generate)

    p_imp = sub.add_parser("import", help="从Excel导入用例")
    p_imp.add_argument("-i", "--input", required=True, help="Excel文件路径")
    p_imp.add_argument("-o", "--output", help="输出JSON路径(可选)")
    p_imp.set_defaults(func=_cmd_import)

    p_exp = sub.add_parser("export", help="导出用例为 Excel 或 JSON")
    p_exp.add_argument("-i", "--input", required=True, help="JSON文件路径")
    p_exp.add_argument("-o", "--output", required=True, help="输出文件路径")
    p_exp.add_argument("--format", choices=["excel", "json"], default="excel", help="输出格式，默认 excel")
    p_exp.add_argument("--include-spec", action="store_true", help="末尾追加场景元数据与完整 case-spec")
    p_exp.add_argument(
        "--include-flow",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="是否追加 flow JSON 扩展列（缺省跟随 --include-spec）",
    )
    p_exp.set_defaults(func=_cmd_export)

    p_val = sub.add_parser("validate", help="校验Excel用例")
    p_val.add_argument("-i", "--input", required=True, help="Excel文件路径")
    p_val.set_defaults(func=_cmd_validate)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
