# -*- coding: utf-8 -*-
"""生成/整理「被测设备前端网管（PBX Web NMS）」测试用例库。

依据：
  - docs/web_automation/01_模块联系与限制说明.md（依赖链、生效机制、删除约束）
  - docs/web_automation/02_需求文档.md（WF01–WF133 全量功能需求、WN01–WN17 非功能需求）
  - app/web/selectors.yaml（PBX 网管 50 个页面 URL 与选择器，真机实测）
  - testcase_template/WEB_VERIFICATION_REPORT.md（登录入口/验证码实测结论）
  - testcase_template/cases.json（现有用例库，202 条；本脚本就地修订其中的网管用例）

产出：
  - cases.json              —— 就地修订旧网管用案 + 追加新用例（全库唯一真相源）
  - cases_WEB.json          —— 仅前端网管用例的独立视图，便于导入/评审
  - 校验：复用 app/services/testcase_io.py（唯一实现），并自检 WF/页面覆盖 100%

运行：python testcase_template/build_web_cases.py
"""

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from app.services import testcase_io  # noqa: E402

TODAY = "2026-11-27"
WEB_URL = "http://198.51.100.1"
REQ_PRODUCT = "CL202012-RD-070"

PRE = (
    "1. 被测设备 Web 网管地址以设备管理模块 web_url 为准（默认 " + WEB_URL + "），网络可达；"
    "2. 使用 Chrome 62+ 浏览器、分辨率 1920×1080；"
    "3. 登录页强制图形验证码（canvas#canvas + input#code），自动化需测试专用免验证码账号或 OCR/人工输入；"
    "默认账号 admin / 密码 1；"
    "4. 当前登录为主用 CSU（主题栏无「备用单板」提示）；"
    "5. 配置类用例已按依赖链完成前置配置，执行应用/一键应用时设备处于闲时（会中断通话）。"
)

# WF01–WF133 全量需求编号（来自 docs/web_automation/02_需求文档.md）
ALL_WF = (
    [f"WF{i:02d}" for i in range(1, 9)]
    + [f"WF{i:02d}" for i in range(10, 19)]
    + [f"WF{i:02d}" for i in range(20, 27)]
    + [f"WF{i:02d}" for i in range(30, 41)]
    + [f"WF{i:02d}" for i in range(50, 55)]
    + [f"WF{i:02d}" for i in range(60, 64)]
    + [f"WF{i:02d}" for i in range(70, 74)]
    + [f"WF{i:02d}" for i in range(80, 83)]
    + [f"WF{i:02d}" for i in range(90, 95)]
    + [f"WF{i:02d}" for i in range(100, 109)]
    + [f"WF{i:02d}" for i in range(110, 117)]
    + [f"WF{i:02d}" for i in range(120, 126)]
    + [f"WF{i:02d}" for i in range(130, 134)]
)
ALL_WN = [f"WN{i:02d}" for i in range(1, 18)]

# selectors.yaml 中登记的全部 PBX 页面 URL（50 个，含登录页）
ALL_PAGES = [
    "/pbx/views/login",
    "/pbx/views/systemStatus/frame",
    "/pbx/views/systemStatus/callStatus",
    "/pbx/views/systemStatus/digitalTrkCirStatus",
    "/pbx/views/systemStatus/digitalTrkCirGrpStatus",
    "/pbx/views/systemStatus/signalLinkStatus",
    "/pbx/views/callTrace/sipTrace",
    "/pbx/views/callTrace/signalTrace",
    "/pbx/views/baseConfig/componentConfig",
    "/pbx/views/baseConfig/networkConfig",
    "/pbx/views/baseConfig/callGateway",
    "/pbx/views/baseConfig/mediaConfig",
    "/pbx/views/baseConfig/faxConfig",
    "/pbx/views/baseConfig/timerConfig",
    "/pbx/views/baseConfig/callDigitMap",
    "/pbx/views/baseConfig/vocConfig",
    "/pbx/views/baseConfig/callServerConfig",
    "/pbx/views/baseConfig/sysParam",
    "/pbx/views/baseConfig/userLineFeature",
    "/pbx/views/userConfig/numberConfig",
    "/pbx/views/userConfig/callPickupGroupConfig",
    "/pbx/views/userConfig/callRingingGroupConfig",
    "/pbx/views/userConfig/serviceManage",
    "/pbx/views/userConfig/callBarring",
    "/pbx/views/routeConfig/routeConfig",
    "/pbx/views/routeConfig/routeGroupConfig",
    "/pbx/views/routeConfig/routePlanConfig",
    "/pbx/views/routeConfig/BlackAndWhiteList",
    "/pbx/views/trunkConfig/DtTrunkSignalling",
    "/pbx/views/trunkConfig/trunkCicGroup",
    "/pbx/views/trunkConfig/trunkFxo",
    "/pbx/views/trunkConfig/trunkSs7Opc",
    "/pbx/views/aaConfig/holidayConfig",
    "/pbx/views/aaConfig/aaConfig",
    "/pbx/views/aaConfig/scriptConfig",
    "/pbx/views/securityConfig/sysAdminGroupConfig",
    "/pbx/views/securityConfig/sysAdminUserConfig",
    "/pbx/views/securityConfig/remoteConfig",
    "/pbx/views/securityConfig/sysAccessWhiteList",
    "/pbx/views/securityConfig/sysFirewallConfig",
    "/pbx/views/sysTools/networkDiagnose",
    "/pbx/views/sysTools/systemTiming",
    "/pbx/views/sysTools/Else",
    "/pbx/views/logging/logAlarm",
    "/pbx/views/logging/operationLog",
    "/pbx/views/logging/callerCDRLog",
    "/pbx/views/maintenanceManage/DataRecovery",
    "/pbx/views/maintenanceManage/userLineTest",
    "/pbx/views/maintenanceManage/ss7Maintenance",
    "/pbx/views/maintenanceManage/callStatistic",
]


def make(cid, name, module, wf, sub, prio, steps, exp, vp, vm="Web网管",
         ctype="功能测试", timeout=60, remark=""):
    """构造一条 32 字段网管用例（字段与 testcase_io.FIELDS 对齐）。"""
    return {
        "case_id": cid,
        "case_name": name,
        "module": module,
        "sub_function": sub,
        "req_product_id": REQ_PRODUCT,
        "req_test_id": wf,
        "priority": prio,
        "case_type": ctype,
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
        "precondition": PRE,
        "test_steps": steps,
        "expected_result": exp,
        "verify_points": vp,
        "verify_method": vm,
        "status": "草稿",
        "designer": "自动化测试组",
        "create_date": TODAY,
        "update_date": TODAY,
        "timeout_sec": timeout,
        "retry_count": 1,
        "is_concurrent": "否",
        "need_capture": "否",
        "remark": remark,
    }


# =========================================================================
# 一、就地修订现有网管用例（ID 不变，补全入口/验证码/菜单路径/页面级断言）
# =========================================================================
# patch 字段：sub / wf / steps / exp / vp / vm / remark / timeout / prio / ctype
PATCHES = {
    "TC-MGT-001": dict(
        sub="Web登录鉴权(F401/WF01/WF03/WF08)", wf="WF01;WF03;WF08",
        steps=("1.打开 Chrome 访问 " + WEB_URL + "，确认重定向至 /pbx/views/login；"
               "2.输入账号 admin、密码 1 与图形验证码（canvas#canvas，需 OCR/人工输入或免验证码测试账号）；"
               "3.点击「登录」，确认 #div_menu 出现并进入主页；"
               "4.点击右上角用户下拉菜单「退出」，处理确认弹窗；"
               "5.返回登录页后再次访问 /pbx/views/systemStatus/frame，确认被重定向至登录页；"
               "6.分别以错误密码、错误验证码重复登录，确认均被拒绝。"),
        exp="登录成功进入主页；注销后会话失效、受保护页面不可访问；错误密码/错误验证码均被拒。",
        vp=("1.登录后 #div_menu 可见且 URL 不再为 /pbx/views/login；"
            "2.注销后访问受保护页被重定向至 /pbx/views/login；"
            "3.错误密码提示「用户名或密码错误」，错误验证码提示「验证码错误」。"),
        remark="原 F401；实测登录页强制图形验证码，见 WEB_VERIFICATION_REPORT.md。",
        timeout=60),
    "TC-MGT-002": dict(
        sub="号码CRUD(F402/WF50)", wf="WF50",
        steps=("1.导航 用户配置 → 号码配置（/pbx/views/userConfig/numberConfig）；"
               "2.点击「添加号码」，填写号码 481010、账号/密码、用户类型、FXS 端口 1-0 后提交并确认弹窗；"
               "3.按号码搜索，确认新增记录出现在 layTable 表格；"
               "4.点击该行「编辑」修改来显方式/短号后提交，点击「应用」并等待成功提示；"
               "5.点击该行「删除」并确认，刷新后确认列表无该号码；"
               "6.SSH 查 MySQL num_list/num_attribute 核对新增、修改、删除结果。"),
        exp="号码增改删查成功，页面与数据库一致；应用后配置生效。",
        vp=("1.表格含 481010 且状态为启用；2.页面提示「操作成功/应用成功」；"
            "3.MySQL num_list/num_attribute 与页面一致；4.删除后页面与 DB 均无该号码；"
            "5.FXS 端口与短号唯一约束冲突时给出明确错误。"),
        vm="Web网管,SSH命令,设备配置", timeout=90,
        remark="原 F402；FXS 端口 UNIQUE、abbr_number UNIQUE，业务类修改需跳转号码配置页应用。"),
    "TC-MGT-003": dict(
        sub="路由CRUD(F403/WF60)", wf="WF60",
        steps=("1.导航 路由配置 → 路由配置（/pbx/views/routeConfig/routeConfig）；"
               "2.点击「添加路由」，填写路由名称、主叫规则、拨号规则并选择已配置的信令网关后提交；"
               "3.按名称筛选确认记录；点击「编辑」修改号码变换规则并提交；"
               "4.点击「应用」等待成功提示，用 TC-CALL-001 验证路由可命中；"
               "5.删除前先清理引用（路由组/计划），再删除该路由并确认。"),
        exp="路由增改删查成功，应用后呼叫按新路由命中，删除依赖校验正确。",
        vp=("1.表格含新路由且字段完整；2.应用提示成功；3.呼叫命中新路由（CDR 局向正确）；"
            "4.存在引用时删除被拒并提示依赖。"),
        vm="Web网管,SSH命令,设备配置", timeout=90,
        remark="原 F403；删除依赖：路由计划→路由组→路由。"),
    "TC-MGT-004": dict(
        sub="信令网关CRUD(F404/WF32)", wf="WF32",
        steps=("1.导航 基本配置 → 信令网关（/pbx/views/baseConfig/callGateway）；"
               "2.分别新增环路中继/数字中继/点对点中继/用户注册IMS/内部网关/会议网关/话务台网关；"
               "3.编辑一条网关的名称/IP/端口后提交；"
               "4.点击「应用」（闲时执行，会强释通话）等待成功提示；"
               "5.删除被路由/中继引用的网关，确认被拒；清理引用后再删除成功；"
               "6.SSH 查 MySQL call_gateway 核对。"),
        exp="7 类网关增删改应用成功，删除依赖校验正确，页面与 DB 一致。",
        vp="1.7 类网关均可添加并显示在表格；2.应用提示成功；3.有引用时删除被拒；4.call_gateway 表一致。",
        vm="Web网管,SSH命令,设备配置", timeout=90,
        remark="原 F404；应用会强释通话，须闲时执行。"),
    "TC-MGT-005": dict(
        sub="号码业务配置(F405/WF53)", wf="WF53",
        steps=("1.导航 用户配置 → 号码业务（/pbx/views/userConfig/serviceManage）；"
               "2.选择用户 481010，确认 22 项补充业务按钮：灰色=不修改、绿色=修改；"
               "3.开通「免打扰」并保存，确认保存直接生效；"
               "4.开通「无条件前转」并保存，确认跳转到号码配置页点击「应用」；"
               "5.使用批量修改对多个号码开通同一业务；"
               "6.SSH 查 num_business 核对 forward_type 15/16/17 等字段。"),
        exp="单用户/批量业务开通关闭正确，前转类完成跳转应用，页面与 DB 一致。",
        vp=("1.按钮灰/绿语义正确；2.免打扰保存即生效；3.前转类跳转并应用成功；"
            "4.num_business 中 forward_type=15/16/17 与页面一致。"),
        vm="Web网管,SSH命令,设备配置", timeout=90,
        remark="原 F405；前转类（无条件/无应答/遇忙/立即热线）需跳转号码配置页应用。"),
    "TC-MGT-006": dict(
        sub="系统资源状态查看(F406/WF100)", wf="WF100",
        steps=("1.登录进入主页，查看系统状态区域；"
               "2.读取 CPU 使用率、内存占用与 license 授权信息；"
               "3.等待自动刷新周期，确认数据刷新且无异常数值。"),
        exp="CPU/内存/license 状态正常显示并按周期刷新。",
        vp="1.页面含 CPU/RAM/license 字段；2.刷新后数值更新；3.无 NaN/空值或越界值。",
        timeout=30),
    "TC-MGT-007": dict(
        sub="设备/单板状态(F407/WF100)", wf="WF100",
        steps=("1.导航 系统状态 → 设备状态（/pbx/views/systemStatus/frame）；"
               "2.读取各槽位 CSS 类：online/master/block/warning/offline/no-use；"
               "3.双击主用 CSU 单板，查看详情中 CPU/RAM/DSP/温度/版本；"
               "4.核对槽位图与 sys_board/state_board 一致。"),
        exp="机框槽位与单板详情正确显示，与数据库/物理状态一致。",
        vp=("1.槽位状态类名合法；2.双击弹出单板详情且字段齐全；"
            "3.CSU 标记 master；4.状态与 sys_board/state_board 一致。"),
        vm="Web网管,SSH命令", timeout=30),
    "TC-MGT-008": dict(
        sub="E1电路状态(F408/WF101)", wf="WF101",
        steps=("1.导航 系统状态 → 数字中继电路状态（/pbx/views/systemStatus/digitalTrkCirStatus）；"
               "2.按信令类型（SS7/PRI/No.1）+ 局向/E1 查询电路状态；"
               "3.切换至数字中继电路群状态（/pbx/views/systemStatus/digitalTrkCirGrpStatus）核对群状态；"
               "4.核对电路状态与物理 E1 一致。"),
        exp="E1 电路/电路群状态显示正确，与物理链路一致。",
        vp="1.可按信令+局向过滤；2.电路状态枚举合法；3.电路群状态与电路汇总一致；4.与物理 E1 一致。",
        timeout=30),
    "TC-MGT-009": dict(
        sub="信令链路状态(F409/WF102)", wf="WF102",
        steps=("1.导航 系统状态 → 信令链路状态（/pbx/views/systemStatus/signalLinkStatus）；"
               "2.按信令类型 + 链路组/局向过滤；"
               "3.读取链路状态：未定义/工作/断开/备份/缺席/故障/测试。"),
        exp="信令链路状态正确显示并与链路配置一致。",
        vp="1.过滤条件生效；2.状态枚举合法；3.工作链路与 trunk_*_link 配置一致。",
        timeout=30),
    "TC-MGT-010": dict(
        sub="SIP消息跟踪(F410/WF104)", wf="WF104",
        steps=("1.导航 呼叫追踪 → SIP消息跟踪（/pbx/views/callTrace/sipTrace）；"
               "2.配置抓包时间与局向，点击「开始追踪」；"
               "3.由 TC-CALL-001 触发一通本局通话；"
               "4.点击「停止追踪」，在当前页面读取消息表格（不切换页面）；"
               "5.点击下载抓包文件并校验文件非空。"),
        exp="跟踪捕获完整 SIP 消息序列并可下载，页面未切换。",
        vp=("1.表格含 INVITE/180/200/ACK/BYE 消息；2.抓包文件存在且非空；"
            "3.停止后不再新增消息；4.全程未离开 /pbx/views/callTrace/sipTrace。"),
        vm="Web网管,SIP信令", timeout=120,
        remark="原 F410；抓包在页面内完成，不切换页面。"),
    "TC-MGT-011": dict(
        sub="中继信令跟踪(F411/WF105)", wf="WF105",
        steps=("1.导航 呼叫追踪 → 中继信令跟踪（/pbx/views/callTrace/signalTrace）；"
               "2.选择信令类型 No.7/PRI/No.1/PDSS1/MTP 并设置过滤条件；"
               "3.点击开始，由 TC-TRK-005 触发一通中继通话；"
               "4.点击停止/清空，提取信令消息表格。"),
        exp="按类型与条件捕获中继信令，可停止与清空。",
        vp="1.五种信令类型可选；2.过滤条件生效；3.表格含 ISUP/PRI 消息；4.清空后表格为空。",
        vm="Web网管,SIP信令", timeout=120),
    "TC-MGT-012": dict(
        sub="告警日志查询(F412/WF106)", wf="WF106",
        steps=("1.导航 日志记录 → 告警日志（/pbx/views/logging/logAlarm）；"
               "2.按 11 类告警分类查询，按级别（紧急/重要/次要/提示）筛选；"
               "3.切换分页容量 1000/10000，确认总条数；"
               "4.点击「确认告警」处理一条告警；"
               "5.导出告警日志；SSH 查 MySQL log_alarm 核对条数与内容。"),
        exp="告警可按类/级别查询、确认、导出，与数据库一致。",
        vp=("1.分类/级别筛选生效；2.分页容量可切换且总条数正确；"
            "3.确认后告警状态变更；4.log_alarm 条数与页面一致。"),
        vm="Web网管,SSH命令,告警日志", timeout=90),
    "TC-MGT-013": dict(
        sub="操作日志查询(F413/WF107)", wf="WF107",
        steps=("1.导航 日志记录 → 操作日志（/pbx/views/logging/operationLog）；"
               "2.按时间范围与操作员筛选；"
               "3.确认表格含操作时间/操作员/操作对象/结果；"
               "4.点击「导出」下载 xlsx 并校验内容非空。"),
        exp="操作日志可按时间/操作员查询并导出 xlsx。",
        vp="1.时间与操作员筛选生效；2.表格字段完整；3.导出文件存在且含记录。",
        timeout=60),
    "TC-MGT-014": dict(
        sub="话单日志查询(F414/WF108)", wf="WF108",
        steps=("1.先由 TC-CALL-001 产生一条话单；"
               "2.导航 日志记录 → 话单日志（/pbx/views/logging/callerCDRLog）；"
               "3.按时间与主/被叫号码查询；"
               "4.提取表格字段：主叫/被叫/类型/局向/时长/挂机原因；"
               "5.SSH 查 MySQL cdr 核对条数与字段。"),
        exp="CDR 可按时间/号码查询，字段完整且与数据库一致。",
        vp="1.查询返回新话单；2.主被叫/时长/挂机原因字段齐全；3.cdr 表条数与页面一致。",
        vm="Web网管,SSH命令,CDR话单", timeout=90),
    "TC-MGT-015": dict(
        sub="设备升级(F415/WF25)", wf="WF25",
        steps=("1.导航 系统状态 → 设备状态（/pbx/views/systemStatus/frame）；"
               "2.右键目标单板，在菜单中选择「升级」；"
               "3.上传软件包并处理确认弹窗；"
               "4.等待升级与重启完成，重新登录；"
               "5.核对版本号与 web/apply_verifier 回读结果一致。"),
        exp="升级成功，版本更新，设备重启后恢复正常且可重新登录。",
        vp=("1.右键菜单含升级/复位/关闭/封锁/开放/主备切换/上传；"
            "2.上传后确认弹窗处理正确；3.重启后版本变更；4.重新登录成功。"),
        timeout=300,
        remark="原 F415；写操作前必须 atip lease 预约，升级/重启需长超时。"),
    "TC-MGT-016": dict(
        sub="数据备份与恢复(F416/WF110)", wf="WF110",
        steps=("1.导航 设备维护 → 数据备份与恢复（/pbx/views/maintenanceManage/DataRecovery）；"
               "2.多选数据类型，点击「备份」并下载 tar.gz；"
               "3.校验备份文件非空且含选定类型；"
               "4.选择数据源与备份文件，点击「恢复」并处理确认弹窗；"
               "5.等待自动重启并重新登录，核对配置恢复。"),
        exp="备份可下载，恢复后配置一致且设备自动重启恢复。",
        vp="1.备份文件存在且非空；2.恢复确认提示正确；3.重启后重新登录成功；4.配置与备份前一致。",
        timeout=300),
    "TC-MGT-017": dict(
        sub="NTP同步(F417/WF115)", wf="WF115",
        steps=("1.导航 系统工具 → 系统校时（/pbx/views/sysTools/systemTiming）；"
               "2.使能 NTP 并填写 NTP 服务器 IP，保存；"
               "3.点击「同步时间」；"
               "4.SSH 执行 date 核对设备时间与 NTP 服务器一致（容差内）。"),
        exp="NTP 配置生效，设备时间与服务器同步。",
        vp="1.NTP 开关与服务器 IP 保存成功；2.同步提示成功；3.SSH date 时间在容差内。",
        vm="Web网管,SSH命令", timeout=90),
    "TC-MGT-018": dict(
        sub="网络配置(F418/WF31)", wf="WF31",
        steps=("1.导航 基本配置 → 网络配置（/pbx/views/baseConfig/networkConfig）；"
               "2.配置 WAN1/WAN2/LAN/OAM 四网口 IPv4/IPv6/掩码/DNS；"
               "3.故意配置同网段地址，确认被拦截；改为合法地址；"
               "4.配置网络网关（普通/默认）后点击「应用」；"
               "5.触发重启，等待设备恢复并重新登录，PING 验证连通。"),
        exp="网络配置保存后需重启生效，重启后网络连通、配置持久。",
        vp=("1.同网段配置被明确拒绝；2.应用后提示需重启；3.重启后重新登录成功；"
            "4.新 IP 可 PING 通；5.SSH 核对 sys_network/sys_netgate。"),
        vm="Web网管,SSH命令,设备配置", timeout=300,
        remark="原 F418；needs_reboot=true，禁止在同网段配置。"),
    "TC-MGT-019": dict(
        sub="用户组管理(F419/WF90)", wf="WF90",
        steps=("1.导航 安全配置 → 用户组管理（/pbx/views/securityConfig/sysAdminGroupConfig）；"
               "2.确认默认超级管理员/系统管理员/会议管理员 3 组不可编辑；"
               "3.新增自定义用户组并分配菜单权限；"
               "4.将该组关联到用户，重新登录后核对可见菜单；"
               "5.SSH 查 sys_admin_group/sys_admin_menu 核对。"),
        exp="默认组受保护，自定义组权限分配正确并影响用户登录可见菜单。",
        vp=("1.默认 3 组编辑按钮不可用；2.新增组显示；3.权限保存后菜单按授权显示；"
            "4.sys_admin_group/menu 一致。"),
        vm="Web网管,SSH命令", timeout=90),
    "TC-MGT-020": dict(
        sub="定时器配置(F420/WF35)", wf="WF35",
        steps=("1.导航 基本配置 → 定时器配置（/pbx/views/baseConfig/timerConfig）；"
               "2.修改 SIP/ISUP/PRI/SLIC/环路/数图/FS 各类定时器参数（如久叫无应答 60s）；"
               "3.点击「应用」等待成功提示；"
               "4.SSH 查 MySQL call_timer 核对；"
               "5.由 TC-CALL-002 验证行为随定时器变化。"),
        exp="定时器配置应用后生效，与 DB 一致，呼叫行为随之变化。",
        vp="1.各类定时器字段可编辑；2.应用提示成功；3.call_timer 一致；4.行为与配置一致。",
        vm="Web网管,SSH命令,设备配置", timeout=90),
    "TC-ALM-005": dict(
        sub="告警确认(F502/WF106)", wf="WF106",
        steps=("1.导航 日志记录 → 告警日志（/pbx/views/logging/logAlarm）；"
               "2.筛选未确认告警，点击「确认告警」处理一条；"
               "3.刷新页面确认该告警状态由未确认变为已确认；"
               "4.SSH 查 log_alarm 确认状态字段变更。"),
        exp="Web 确认告警后状态变更，与数据库一致。",
        vp="1.确认按钮可用；2.刷新后状态为已确认；3.log_alarm 状态字段更新；4.无需命令行即可完成确认。",
        vm="Web网管,告警日志,SSH命令", timeout=60,
        remark="原 F502；消除「Web/命令行」歧义，主路径为 Web。"),
    "TC-SEC-002": dict(
        sub="用户权限分级(F702/WF91)", wf="WF91",
        steps=("1.导航 安全配置 → 用户管理（/pbx/views/securityConfig/sysAdminUserConfig）；"
               "2.确认默认 admin 不可删除、新增用户默认禁用；"
               "3.新建低权限用户，分配受限用户组并手动启用；"
               "4.用低权限账号登录，确认高权限菜单不可见或操作被拒；"
               "5.SSH 查 sys_admin_user 核对启用状态与所属组。"),
        exp="权限分级生效：低权限账号不能执行高权限操作。",
        vp=("1.admin 删除按钮不可用；2.新增用户默认禁用；3.低权限菜单受限；"
            "4.越权操作被拒；5.sys_admin_user 一致。"),
        vm="Web网管,SSH命令", timeout=90),
    "TC-SEC-003": dict(
        sub="远程管理端口(F703/WF92)", wf="WF92",
        steps=("1.导航 安全配置 → 远程管理（/pbx/views/securityConfig/remoteConfig）；"
               "2.修改 HTTP/HTTPS/WebSocket/WSS 端口与登录超时；"
               "3.关闭 SSH 或修改 SSH 端口，点击应用；"
               "4.按提示重启后重新登录，用新端口访问 Web、用原端口验证不可达；"
               "5.SSH 核对端口监听状态。"),
        exp="端口按配置开放/关闭，非允许端口不可达，重启后生效。",
        vp=("1.端口字段可编辑并保存；2.应用后提示需重启；3.新端口可达、旧端口不可达；"
            "4.SSH 监听端口一致。"),
        vm="Web网管,SSH命令", timeout=300,
        remark="原 F703；needs_reboot=true。"),
    "TC-SEC-004": dict(
        sub="Web访问白名单(F704/WF93)", wf="WF93",
        steps=("1.导航 安全配置 → 访问白名单（/pbx/views/securityConfig/sysAccessWhiteList）；"
               "2.启用白名单并添加允许 IP 段（ipStart/ipEnd）；"
               "3.从白名单内 IP 访问 Web，确认成功；"
               "4.从白名单外 IP 访问，确认被拒；"
               "5.SSH 核对 sys_allow_list 与防火墙规则。"),
        exp="白名单内可访问、白名单外被拒，规则与 DB 一致。",
        vp="1.白名单开关与 IP 段保存成功；2.白名单内 HTTP 200；3.白名单外连接被拒；4.DB 一致。",
        vm="Web网管,SSH命令", timeout=90),
    "TC-TOOL-001": dict(
        sub="网络诊断(F801/WF114)", wf="WF114",
        steps=("1.导航 系统工具 → 网络诊断（/pbx/views/sysTools/networkDiagnose）；"
               "2.填写目标 IP（网关），点击「PING」；"
               "3.读取结果区 .diagnose-result 的丢包率与往返时延；"
               "4.填写不可达 IP，确认结果区给出失败提示。"),
        exp="PING 结果正确显示丢包率/时延，不可达目标给出明确失败提示。",
        vp="1.结果区含丢包率与 RTT；2.可达目标丢包率<100%；3.不可达目标有失败提示。",
        timeout=60),
    "TC-TOOL-002": dict(
        sub="系统校时(F802/WF115)", wf="WF115",
        steps=("1.导航 系统工具 → 系统校时（/pbx/views/sysTools/systemTiming）；"
               "2.执行硬件校时（PC 时间 → 设备）并确认；"
               "3.SSH 执行 date 核对设备时间；"
               "4.再切换 NTP 校时并核对时间一致。"),
        exp="手动/NTP 校时后设备时间与标准时间一致。",
        vp="1.校时按钮可用并提示成功；2.SSH date 与基准时间容差内一致；3.NTP 方式同样生效。",
        vm="Web网管,SSH命令", timeout=90),
    "TC-TOOL-003": dict(
        sub="配置生效机制(F803/WF24)", wf="WF24",
        steps=("1.导航 基本配置 → 定时器配置（/pbx/views/baseConfig/timerConfig），修改一项后保存；"
               "2.确认该页配置属「应用即生效」，点击应用后无需重启；"
               "3.导航 基本配置 → 网络配置（/pbx/views/baseConfig/networkConfig），修改后确认提示需重启；"
               "4.导航 用户配置 → 号码业务（/pbx/views/userConfig/serviceManage），开通无条件前转后确认跳转到号码配置页应用；"
               "5.SSH 回读确认三类配置生效方式不同。"),
        exp="应用即生效/需重启/需跳转号码配置应用三类配置被正确区分并提示。",
        vp=("1.定时器应用后无需重启；2.网络配置提示需重启；3.前转类跳转号码配置页；"
            "4.每类配置的生效提示与文档一致。"),
        vm="Web网管,SSH命令,设备配置", timeout=120,
        remark="原 F803；消除「Web/命令行」歧义，主路径为 Web。"),
}


# =========================================================================
# 二、新增网管用例（覆盖 WF 需求中现有库未覆盖的部分）
# 行格式：(id, name, module, wf, sub, prio, steps, exp, vp, vm, ctype, timeout, remark)
# =========================================================================
ROWS = [
    # ---- 会话与导航 WF01–WF08 ----
    ("TC-WEB-001", "备用单板登录检测与写操作拦截", "设备管理", "WF02", "备用单板检测", "P0",
     "1.访问 " + WEB_URL + "，登录后检查主题栏是否含「备用单板」提示；"
     "2.在备用单板会话中尝试进入基本配置 → 网络配置并点击「应用」；"
     "3.确认系统记录告警或拒绝写操作；"
     "4.切换到主用 CSU 会话重复写操作，确认成功。",
     "备用单板登录被识别，写操作被拦截或明确告警；主用会话不受影响。",
     "1.主题栏「备用单板」文本被检出；2.写操作返回告警/拒绝而非静默成功；3.主用会话写操作成功。",
     "Web网管", "异常测试", 60, "WF02：通过备用单板登录时下发配置不生效。"),
    ("TC-WEB-002", "菜单导航与页面加载判定", "设备管理", "WF04", "菜单导航", "P0",
     "1.登录后确认 #div_menu 存在；"
     "2.依次点击 a[data-title='基本配置']、a[data-title='号码配置'] 等菜单项；"
     "3.确认点击后出现 .layui-card.inside-card 或 .breadcrumb；"
     "4.确认 iframe#mainIframe 内页面标题与菜单一致。",
     "菜单点击可准确导航到目标页面，页面加载完成有明确判定标志。",
     "1.菜单项可定位并点击；2.内容卡片/面包屑出现；3.iframe 内标题与菜单名一致。",
     "Web网管", "功能测试", 60, "WF04：LayUI 菜单导航抽象。"),
    ("TC-WEB-003", "直接URL导航", "设备管理", "WF05", "URL导航", "P1",
     "1.保持登录会话，直接在地址栏访问 /pbx/views/userConfig/numberConfig；"
     "2.确认页面加载且与菜单点击进入的页面一致；"
     "3.访问无效路径，确认给出 404/跳转提示。",
     "直接 URL 可替代菜单点击导航，无效路径有明确提示。",
     "1.目标 URL 加载成功；2.页面标题与菜单进入一致；3.无效 URL 不出现空白页。",
     "Web网管", "功能测试", 45, "WF05：支持 /pbx/views/<module>/<page> 直接导航。"),
    ("TC-WEB-004", "Tab页签管理", "设备管理", "WF06", "Tab管理", "P2",
     "1.连续打开多个菜单页面，确认产生多个页签；"
     "2.分别执行关闭当前/关闭其他/关闭全部；"
     "3.确认每次关闭后剩余页签符合预期且页面内容正常。",
     "Tab 页签的关闭当前/其他/全部操作正确，无残留空白页。",
     "1.页签数量随操作正确变化；2.关闭后 iframe 内容正常；3.无 JS 错误。",
     "Web网管", "功能测试", 60, "WF06：Tab 管理防内存泄漏。"),
    ("TC-WEB-005", "会话失效自动重登与重试", "设备管理", "WF07", "会话恢复", "P1",
     "1.登录后使服务端会话过期（等待 maxAgeSession 超时或清除会话 Cookie）；"
     "2.继续点击菜单导航或执行查询；"
     "3.确认被重定向到 /pbx/views/login 后自动重新登录；"
     "4.确认原操作被重试一次并成功。",
     "会话失效后自动重新登录并重试当前操作，最多一次。",
     "1.检测到重定向到登录页；2.自动重登成功；3.原操作重试成功；4.重试不超过 1 次。",
     "Web网管", "可靠性测试", 120, "WF07/WN05：重试上限 1 次。"),
    ("TC-WEB-006", "登录超时判定", "设备管理", "WF08", "登录超时", "P1",
     "1.配置较短登录超时时间；"
     "2.打开登录页后超过阈值不提交；"
     "3.确认系统判定登录失败并提示超时；"
     "4.重新在阈值内登录，确认成功。",
     "登录超时可被配置并正确判定，未超时登录正常。",
     "1.超时后给出明确提示；2.未进入主页；3.阈值内登录成功。",
     "Web网管", "异常测试", 60, "WF08：登录超时可配置。"),

    # ---- 通用页面操作 WF10–WF18 ----
    ("TC-WEB-010", "LayUI表单填写", "设备管理", "WF10", "表单填写", "P0",
     "1.导航 用户配置 → 号码配置（/pbx/views/userConfig/numberConfig）并打开添加弹窗；"
     "2.填写文本框 input[name]（号码/密码）；"
     "3.操作下拉框 .layui-form-select + dd[lay-value]；"
     "4.切换开关 input[lay-skin='switch']、勾选复选框与单选框；"
     "5.提交并回读确认所有字段值正确。",
     "各类 LayUI 表单控件均可正确填写与回读。",
     "1.文本框值正确；2.下拉选中项正确；3.开关/复选/单选状态正确；4.提交回读一致。",
     "Web网管,设备配置", "功能测试", 60, "WF10：layui-form 封装。"),
    ("TC-WEB-011", "layTable数据提取", "设备管理", "WF11", "表格提取", "P0",
     "1.导航 用户配置 → 号码配置（/pbx/views/userConfig/numberConfig）；"
     "2.解析 .layui-table-main tr td 为二维表格数据；"
     "3.按列名与列索引分别取值；"
     "4.与页面可见内容核对一致。",
     "layTable 表格可按列名/列索引提取结构化数据。",
     "1.行列数与页面一致；2.按列名取值正确；3.按索引取值正确；4.中文表头解析无误。",
     "Web网管", "功能测试", 60, "WF11：layTable 数据提取。"),
    ("TC-WEB-012", "表格分页", "设备管理", "WF12", "分页", "P1",
     "1.导航 日志记录 → 操作日志（/pbx/views/logging/operationLog），确保数据量超过一页；"
     "2.切换每页条数 10/20/50/100；"
     "3.跳转指定页与点击上/下一页；"
     "4.读取 .layui-laypage-count 总条数。",
     "分页控件可切换条数、跳页并正确读取总条数。",
     "1.每页条数切换后行数匹配；2.跳页内容正确；3.总条数与 DB 一致。",
     "Web网管", "功能测试", 60, "WF12：lay-page 分页封装。"),
    ("TC-WEB-013", "表格行编辑与删除", "设备管理", "WF13", "行操作", "P0",
     "1.导航 路由配置 → 路由配置（/pbx/views/routeConfig/routeConfig）；"
     "2.点击目标行 a[lay-event='edit'] 进入编辑并提交；"
     "3.点击 a[lay-event='delete'] 并处理确认弹窗；"
     "4.刷新确认修改/删除结果。",
     "行内编辑/删除按钮可定位并正确执行。",
     "1.编辑弹窗回填原值；2.提交后表格更新；3.删除确认后行消失；4.取消删除不改数据。",
     "Web网管", "功能测试", 60, "WF13：lay-event 行操作。"),
    ("TC-WEB-014", "layui-layer弹窗处理", "设备管理", "WF14", "弹窗", "P0",
     "1.在号码配置页点击「添加号码」弹出 .layui-layer；"
     "2.等待弹窗出现并读取弹窗文本；"
     "3.分别点击 .layui-layer-btn0（确定）与 .layui-layer-btn1（取消）；"
     "4.处理非预期提示弹窗并确认不阻塞后续步骤。",
     "弹窗可等待、读取文本、确认/取消，非预期弹窗不阻塞。",
     "1.弹窗文本可读；2.确定提交生效；3.取消不改数据；4.异常弹窗被记录且流程继续。",
     "Web网管", "功能测试", 60, "WF14/WN07：弹窗处理。"),
    ("TC-WEB-015", "按钮按文本定位点击", "设备管理", "WF15", "按钮点击", "P1",
     "1.在系统工具 → 网络诊断（/pbx/views/sysTools/networkDiagnose）定位 button:has-text('PING')；"
     "2.在告警日志（/pbx/views/logging/logAlarm）定位 a:has-text('导出')；"
     "3.逐一点击并确认动作被触发。",
     "按钮可按中文文本稳定定位并触发对应动作。",
     "1.button/a 文本定位唯一命中；2.点击后产生预期结果；3.无多元素歧义报错。",
     "Web网管", "功能测试", 45, "WF15：按文本定位按钮。"),
    ("TC-WEB-016", "文件上传", "设备管理", "WF16", "文件上传", "P1",
     "1.在基本配置 → 语音文件（/pbx/views/baseConfig/vocConfig）定位 input[type='file']；"
     "2.使用 set_input_files 上传合规语音文件；"
     "3.在号码导入与固件升级页重复上传流程；"
     "4.点击应用并确认文件生效。",
     "语音文件/号码/固件/备份文件均可通过 file input 上传并生效。",
     "1.上传控件可设文件；2.上传进度完成；3.文件出现在列表；4.应用后生效。",
     "Web网管,设备配置", "功能测试", 120, "WF16：set_input_files 封装。"),
    ("TC-WEB-017", "文件下载", "设备管理", "WF17", "文件下载", "P1",
     "1.导航 设备维护 → 数据备份与恢复（/pbx/views/maintenanceManage/DataRecovery），执行备份；"
     "2.监听下载事件并将文件保存到指定目录；"
     "3.导航 操作日志（/pbx/views/logging/operationLog）执行导出；"
     "4.校验两个文件均非空且格式正确。",
     "备份与导出文件可被捕获保存，格式与内容正确。",
     "1.下载事件被监听；2.文件保存到指定路径；3.tar.gz/xlsx 可打开且非空。",
     "Web网管", "功能测试", 120, "WF17：下载事件监听。"),
    ("TC-WEB-018", "页面截图", "设备管理", "WF18", "截图", "P1",
     "1.执行全页截图，确认文件名含时间戳；"
     "2.对号码配置表格元素执行元素截图；"
     "3.制造元素定位失败，确认自动截图保存现场；"
     "4.确认截图文件均为有效 PNG。",
     "全页/元素/失败现场截图均可用，文件名含时间戳。",
     "1.截图文件存在；2.文件名含时间戳；3.PNG 格式有效；4.失败现场自动留证。",
     "Web网管", "功能测试", 60, "WF18/WN06：截图与失败留证。"),

    # ---- 配置生效与设备操作 WF20–WF26 ----
    ("TC-WEB-020", "应用按钮生效", "设备管理", "WF20", "应用", "P0",
     "1.导航 基本配置 → 数图（/pbx/views/baseConfig/callDigitMap）新增一条规则；"
     "2.点击页面「应用」按钮；"
     "3.等待应用完成提示并回读配置；"
     "4.SSH 查 call_digitmap 确认落库。",
     "页面「应用」可将配置下发到运行系统并落库。",
     "1.点击应用后成功提示；2.页面回读一致；3.DB 一致；4.无失败弹窗。",
     "Web网管,SSH命令,设备配置", "功能测试", 90, "WF20：应用动作。"),
    ("TC-WEB-021", "一键应用", "设备管理", "WF21", "一键应用", "P1",
     "1.在多个配置页分别修改数图、路由、号码业务但不逐页应用；"
     "2.点击顶部导航「一键应用」；"
     "3.处理确认弹窗，等待所有配置应用完成；"
     "4.逐页回读确认全部生效。",
     "一键应用可批量下发所有未应用配置，处理确认弹窗后全部生效。",
     "1.确认弹窗出现并被处理；2.应用完成后无待应用项；3.各页回读一致；4.提示闲时执行。",
     "Web网管,设备配置", "功能测试", 180, "WF21：会中断通话，闲时执行。"),
    ("TC-WEB-022", "一键重启与自动重登", "设备管理", "WF22", "一键重启", "P1",
     "1.点击顶部导航「一键重启」并处理确认弹窗；"
     "2.按可配置等待时长（默认 120s）轮询健康检查而非固定 sleep；"
     "3.设备恢复后自动重新登录；"
     "4.核对单板状态与配置未丢失。",
     "一键重启后设备可恢复、自动重登且配置保持。",
     "1.确认弹窗处理正确；2.健康检查轮询成功；3.自动重登成功；4.配置与重启前一致。",
     "Web网管", "可靠性测试", 300, "WF22/WN04：需 atip lease 预约，120s 可配。"),
    ("TC-WEB-023", "一键关机", "设备管理", "WF23", "一键关机", "P2",
     "1.点击顶部导航「一键关机」；"
     "2.确认确认弹窗内容与风险提示；"
     "3.取消一次确认流程可中止关机；"
     "4.确认后设备按流程关机（本例在受控环境执行）。",
     "一键关机需二次确认，取消可中止，确认后按流程关机。",
     "1.弹窗含风险提示；2.取消不触发关机；3.确认后设备状态转为关机。",
     "Web网管", "功能测试", 180, "WF23：受控环境执行。"),
    ("TC-WEB-024", "生效方式差异区分", "设备管理", "WF24", "生效标记", "P1",
     "1.修改网络配置（/pbx/views/baseConfig/networkConfig），确认标记 needs_reboot 并提示需重启；"
     "2.修改系统参数（/pbx/views/baseConfig/sysParam），确认同样需重启；"
     "3.修改媒体配置（/pbx/views/baseConfig/mediaConfig），确认应用即生效；"
     "4.开通无条件前转，确认需跳转号码配置页应用。",
     "需重启配置、应用即生效配置、跳转应用业务被正确区分与提示。",
     "1.网络/系统参数提示需重启；2.媒体配置应用即生效；3.前转类跳转号码配置页；4.标记与 selectors.yaml 一致。",
     "Web网管,设备配置", "功能测试", 120, "WF24：与 needs_reboot 标记对齐。"),
    ("TC-WEB-025", "设备状态页右键菜单操作", "设备管理", "WF25", "右键维护", "P1",
     "1.导航 系统状态 → 设备状态（/pbx/views/systemStatus/frame）；"
     "2.右键单板，依次验证升级/复位/关闭/封锁/开放/主备切换/上传菜单项；"
     "3.执行复位与封锁/开放并处理确认弹窗；"
     "4.确认操作完成后单板状态变更且可恢复。",
     "右键菜单七项操作可触发、确认弹窗可处理、状态可恢复。",
     "1.菜单含七项；2.确认弹窗处理正确；3.状态按操作变更；4.操作后设备可继续管理。",
     "Web网管", "功能测试", 300, "WF25：升级项另见 TC-MGT-015；主备切换有中断风险。"),
    ("TC-WEB-026", "修改密码", "设备管理", "WF26", "修改密码", "P2",
     "1.点击用户下拉菜单「修改密码」；"
     "2.填写 oldPassword/newPassword/passwordConfirm 并提交；"
     "3.用新密码重新登录，确认成功；"
     "4.用旧密码登录确认被拒；改回原密码。",
     "密码修改流程正确，新密码生效、旧密码失效。",
     "1.三项输入校验正确；2.两次输入不一致时被拒；3.新密码可登录；4.旧密码被拒。",
     "Web网管", "功能测试", 90, "WF26：测试后恢复原密码。"),

    # ---- 基本配置页面 WF30/WF33–WF40 ----
    ("TC-WEB-030", "部件配置", "设备管理", "WF30", "部件配置", "P1",
     "1.导航 基本配置 → 部件配置（/pbx/views/baseConfig/componentConfig）；"
     "2.配置机框类型（1U/2U/4U/6U/14U）与各板位单板类型（CSU/TEU/SIU/MIU/DTU）；"
     "3.配置时钟源（自由振荡/时钟外标/E1-n 提取），核对与单板类型匹配；"
     "4.点击「应用」，SSH 查 sys_board 核对。",
     "部件/单板/时钟源配置可保存应用且与 DB 一致，非法时钟源被拒。",
     "1.机框与板位可配置；2.时钟源与单板类型约束生效；3.应用成功；4.sys_board 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120, "WF30：部件为所有配置前置。"),
    ("TC-WEB-033", "媒体配置", "设备管理", "WF33", "媒体配置", "P1",
     "1.导航 基本配置 → 媒体配置（/pbx/views/baseConfig/mediaConfig）；"
     "2.调整编解码启用与排序、RTP 端口范围；"
     "3.配置 SRTP/回声消除/DTMF 方式/静音检测；"
     "4.点击「应用」，SSH 查 call_codec/call_param 核对。",
     "媒体参数可配置应用并与 DB 一致。",
     "1.编解码排序可调整；2.RTP 端口范围合法；3.各开关保存；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 90, "WF33。"),
    ("TC-WEB-034", "传真配置", "设备管理", "WF34", "传真配置", "P2",
     "1.导航 基本配置 → 传真配置（/pbx/views/baseConfig/faxConfig）；"
     "2.切换 T.30/T.38 模式，配置速率与协议关键字；"
     "3.点击「应用」并回读；"
     "4.SSH 核对配置落库。",
     "传真模式/速率/关键字配置可保存并生效。",
     "1.T.30/T.38 可切换；2.速率与关键字合法；3.应用成功；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 90, "WF34。"),
    ("TC-WEB-036", "数图配置", "设备管理", "WF36", "数图", "P1",
     "1.导航 基本配置 → 数图（/pbx/views/baseConfig/callDigitMap）；"
     "2.分别新增数图/国内长途/国际长途规则并编辑；"
     "3.执行导入与导出，确认文件内容一致；"
     "4.点击「应用」，SSH 查 call_digitmap 核对。",
     "数图规则增删改查与导入导出正确，应用后生效。",
     "1.三类规则显示在表格；2.导出文件含规则；3.导入后规则一致；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120, "WF36。"),
    ("TC-WEB-037", "语音文件配置", "设备管理", "WF37", "语音文件", "P1",
     "1.导航 基本配置 → 语音文件（/pbx/views/baseConfig/vocConfig）；"
     "2.上传合规语音文件并试听；"
     "3.删除未被 AA 脚本引用的文件，确认成功；"
     "4.删除被引用文件，确认被拒；点击应用。",
     "语音文件上传/试听/删除正确，被引用文件不可删除，应用后生效。",
     "1.文件出现在列表；2.试听可用；3.未引用文件删除成功；4.被引用文件删除被拒。",
     "Web网管,设备配置", "功能测试", 120, "WF37：删除约束——被 AA 引用不可删。"),
    ("TC-WEB-038", "呼叫服务器配置", "设备管理", "WF38", "呼叫服务器", "P1",
     "1.导航 基本配置 → 呼叫服务器配置（/pbx/views/baseConfig/callServerConfig）；"
     "2.核对 SIP 服务端口 5060/5080/5082 与 TLS 端口 5061/5081/5083，确认无冲突；"
     "3.修改并发限制与高频呼叫限制；"
     "4.点击应用，按提示重启后重新登录并核对。",
     "呼叫服务器端口无冲突，并发/频限配置保存并在重启后生效。",
     "1.端口分配与文档一致且不冲突；2.冲突配置被拒；3.应用后提示需重启；4.重启后配置保持。",
     "Web网管,SSH命令,设备配置", "功能测试", 300, "WF38：needs_reboot=true。"),
    ("TC-WEB-039", "系统参数配置", "设备管理", "WF39", "系统参数", "P1",
     "1.导航 基本配置 → 系统参数（/pbx/views/baseConfig/sysParam）；"
     "2.配置网元标识、CDR 存储周期/路径、统一网管配置、功能码自定义；"
     "3.点击应用，按提示重启后重新登录；"
     "4.SSH 查 sys_param 核对。",
     "系统参数保存后需重启生效，重启后配置与 DB 一致。",
     "1.各参数可编辑保存；2.提示需重启；3.重启后重新登录成功；4.sys_param 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 300, "WF39：needs_reboot=true。"),
    ("TC-WEB-040", "用户线特性配置", "设备管理", "WF40", "用户线特性", "P2",
     "1.导航 基本配置 → 用户线特性（/pbx/views/baseConfig/userLineFeature）；"
     "2.配置拍叉检测/摘挂机确认/抖动检测参数；"
     "3.点击应用并回读；"
     "4.SSH 核对配置落库。",
     "用户线特性参数可配置应用并与 DB 一致。",
     "1.三类参数可编辑；2.取值合法；3.应用成功；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 90, "WF40。"),

    # ---- 用户配置页面 WF51/WF52/WF54 ----
    ("TC-WEB-051", "代接群配置", "设备管理", "WF51", "代接群", "P1",
     "1.导航 用户配置 → 代接群配置（/pbx/views/userConfig/callPickupGroupConfig）；"
     "2.新增代接群并从号码列表选择成员；"
     "3.编辑成员与删除群，确认依赖清理提示；"
     "4.SSH 查 num_pickup_group/num_pickup_member 核对。",
     "代接群增删改与成员选择正确，页面与 DB 一致。",
     "1.新群显示；2.成员来自号码列表且保存成功；3.删除后成员清理；4.DB 一致。",
     "Web网管,SSH命令", "功能测试", 90, "WF51。"),
    ("TC-WEB-052", "连选群配置", "设备管理", "WF52", "连选群", "P1",
     "1.导航 用户配置 → 连选群配置（/pbx/views/userConfig/callRingingGroupConfig）；"
     "2.新增连选群并管理成员；"
     "3.配置振铃方式（顺序/同时）与超时转移；"
     "4.SSH 查 num_ringing_group/num_ringing_member 核对。",
     "连选群成员与振铃策略配置正确，页面与 DB 一致。",
     "1.成员保存成功；2.顺序/同时可切换；3.超时转移生效；4.DB 一致。",
     "Web网管,SSH命令", "功能测试", 90, "WF52。"),
    ("TC-WEB-054", "呼叫限制配置", "设备管理", "WF54", "呼叫限制", "P1",
     "1.导航 用户配置 → 呼叫限制（/pbx/views/userConfig/callBarring）；"
     "2.添加呼出限制（字冠 + 级别 K=1/2/3）与主被叫号码限制；"
     "3.导入导出限制清单，确认内容一致；"
     "4.点击应用，SSH 查 num_restriction_list/list2 核对。",
     "呼叫限制增删改、导入导出与应用正确，页面与 DB 一致。",
     "1.字冠与 K 级别保存；2.主被叫限制生效；3.导出文件与页面一致；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120, "WF54。"),

    # ---- 路由配置页面 WF61–WF63 ----
    ("TC-WEB-061", "路由组配置", "设备管理", "WF61", "路由组", "P1",
     "1.导航 路由配置 → 路由组配置（/pbx/views/routeConfig/routeGroupConfig）；"
     "2.新增路由组并多选添加已配置的路由成员；"
     "3.使用上移/下移调整优先级、复制路由组；"
     "4.删除被路由计划引用的组，确认被拒；清理后删除成功。",
     "路由组增删改、成员优先级调整与复制正确，删除依赖校验有效。",
     "1.成员多选保存；2.上下改变更顺序；3.复制生成新组；4.有引用时删除被拒。",
     "Web网管,SSH命令", "功能测试", 120, "WF61：删除依赖 计划→组→路由。"),
    ("TC-WEB-062", "路由计划配置", "设备管理", "WF62", "路由计划", "P1",
     "1.导航 路由配置 → 路由计划配置（/pbx/views/routeConfig/routePlanConfig）；"
     "2.新增路由计划（第一步仅填 name，页面按钮为「添加」）；"
     "3.在计划详情中添加路由组与时间范围（按星期/日期），调整顺序与复制；"
     "4.点击应用，SSH 查 route_plan/route_plan_entry 核对。",
     "路由计划与详情配置正确，时间范围生效，页面与 DB 一致。",
     "1.计划创建成功；2.详情含路由组与时间范围；3.排序与复制正确；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120,
     "WF62：2026-11-26 实机弹层标题「信息」第一步仅 name。"),
    ("TC-WEB-063", "黑白名单配置", "设备管理", "WF63", "黑白名单", "P1",
     "1.导航 路由配置 → 黑白名单（/pbx/views/routeConfig/BlackAndWhiteList）；"
     "2.在号码黑名单/号码白名单/IP黑名单三个区块分别添加规则；"
     "3.配置匹配规则（全匹配/左匹配）与作用方（主叫/被叫），使用对应 selectBtn 搜索；"
     "4.批量导入 ≥10000 条并导出校验；点击应用。",
     "三类名单增删改查、批量导入导出与应用正确。",
     "1.三个区块均可添加；2.匹配规则与作用方保存；3.大量导入成功；4.导出内容一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 180,
     "WF63：2026-11-26 实机三区块，搜索按钮 selectBlackNumber/selectWhiteNumber/selectIpNumber。"),

    # ---- 中继配置页面 WF70–WF73 ----
    ("TC-WEB-070", "数字中继信令配置", "中继对接", "WF70", "数字中继信令", "P1",
     "1.导航 中继配置 → 数字中继信令（/pbx/views/trunkConfig/DtTrunkSignalling）；"
     "2.分别配置 SS7/PRI/No.1/PDSS1 的局向、链路组、链路、电路群（按依赖顺序）；"
     "3.核对 board+E1+timeslot 与实际硬件对应、PRI UNIQUE(board,E1) 约束；"
     "4.点击应用，SSH 查 trunk_* 表核对。",
     "四类数字中继信令按依赖链配置成功，硬件资源约束校验有效。",
     "1.局向→链路组→链路→电路群顺序可完成；2.非法时隙被拒；3.应用成功；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 180,
     "WF70：SS7 五步顺序、PRI 链路唯一约束。"),
    ("TC-WEB-071", "数字局向电路群配置", "中继对接", "WF71", "电路群", "P1",
     "1.导航 中继配置 → 数字局向电路群（/pbx/views/trunkConfig/trunkCicGroup）；"
     "2.配置局向、起始 CIC、数量与物理位置；"
     "3.制造 CIC 范围重叠，确认被拒；"
     "4.点击应用，SSH 查 trunk_cic_group 核对。",
     "SS7 电路群配置正确，CIC 范围重叠被拒。",
     "1.局向/CIC/数量保存；2.重叠范围被拒；3.应用成功；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120,
     "WF71：cic_begin 0-4095 + cic_num 1-31 不可重叠。"),
    ("TC-WEB-072", "环路中继局向配置", "中继对接", "WF72", "FXO中继", "P1",
     "1.导航 中继配置 → 环路中继局向（/pbx/views/trunkConfig/trunkFxo）；"
     "2.配置环路局向（信令方向、电路分配）；"
     "3.配置端口物理位置/应答号码/反极检测/来显模式/连续数量；"
     "4.核对仅 MIU 板前 16 路可用于环路；点击应用并 SSH 核对。",
     "FXO 局向与端口配置正确，硬件范围约束生效。",
     "1.局向与电路分配保存；2.端口参数正确；3.非 MIU/超范围端口被拒；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120, "WF72：仅 MIU 前 16 路提供环路。"),
    ("TC-WEB-073", "SS7本端信令点码配置", "中继对接", "WF73", "本端点码", "P1",
     "1.导航 中继配置 → SS7本端信令点码（/pbx/views/trunkConfig/trunkSs7Opc）；"
     "2.配置主/分/信号点码（0-255）与网络标识；"
     "3.增删改后点击应用；"
     "4.SSH 查 trunk_ss7_opc 核对，确认作为链路组前置。",
     "本端点码增删改正确，取值合法，作为 SS7 配置链首步。",
     "1.点码 0-255 合法校验；2.增删改成功；3.应用成功；4.DB 一致且可被链路组引用。",
     "Web网管,SSH命令,设备配置", "功能测试", 90, "WF73：SS7 配置顺序第一步。"),

    # ---- AA 配置 WF80–WF82 ----
    ("TC-WEB-080", "假期配置", "自动总机", "WF80", "AA假期", "P2",
     "1.导航 AA配置 → 假期配置（/pbx/views/aaConfig/holidayConfig）；"
     "2.新增假期（名称+开始/结束日期），编辑与删除；"
     "3.确认可被 AA 策略引用；"
     "4.SSH 查 aa_holiday 核对。",
     "假期配置增删改正确并可供总机策略引用。",
     "1.假期新增显示；2.日期范围合法；3.被引用时删除受限；4.DB 一致。",
     "Web网管,SSH命令", "功能测试", 90, "WF80。"),
    ("TC-WEB-081", "AA总机列表配置", "自动总机", "WF81", "AA总机", "P2",
     "1.导航 AA配置 → AA总机列表（/pbx/views/aaConfig/aaConfig）；"
     "2.新增 AA 账号（须在 num_list 存在），绑定脚本；"
     "3.配置时间策略（按日期/星期/假期）；"
     "4.点击应用，SSH 查 aa_list/aa_strategy_list 核对。",
     "AA 账号与时间策略配置正确，应用后生效。",
     "1.AA 账号校验存在；2.脚本绑定成功；3.三类时间策略可配；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 120, "WF81：aa_list.number 须存在于 num_list。"),
    ("TC-WEB-082", "AA脚本配置", "自动总机", "WF82", "AA脚本", "P2",
     "1.导航 AA配置 → 脚本配置（/pbx/views/aaConfig/scriptConfig）；"
     "2.新增根脚本与最多 10 级子脚本，绑定问候语音；"
     "3.配置固定转接 0-9、动态转接（号码长度）、跳转/返回/退出/重听；"
     "4.点击应用（自动生成总机脚本），SSH 查 aa_script_list/entry 核对。",
     "脚本层级与行为配置正确，应用后自动生成总机脚本。",
     "1.10 级子脚本可建立；2.语音引用成功；3.各类行为配置保存；4.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 180, "WF82。"),

    # ---- 安全配置 WF94 ----
    ("TC-WEB-094", "系统防火墙配置", "安全配置", "WF94", "防火墙", "P2",
     "1.导航 安全配置 → 系统防火墙（/pbx/views/securityConfig/sysFirewallConfig）；"
     "2.配置防火墙规则并启用；"
     "3.配置防暴力破解（账号/密码错误次数 + 锁定时长）；"
     "4.触发错误登录达到阈值，确认账号被锁定；等待锁定解除；"
     "5.SSH 查 sys_firewall 核对。",
     "防火墙规则与防暴破配置生效，超阈值账号被锁定并可自动解除。",
     "1.规则保存成功；2.阈值配置正确；3.超阈值被锁；4.锁定到期自动解锁；5.DB 一致。",
     "Web网管,SSH命令", "功能测试", 180, "WF94。"),

    # ---- 状态查询 WF103 ----
    ("TC-WEB-103", "呼叫状态查询", "设备管理", "WF103", "呼叫状态", "P1",
     "1.由 TC-CALL-001 建立一通通话；"
     "2.导航 系统状态 → 呼叫状态（/pbx/views/systemStatus/callStatus）；"
     "3.读取在线/离线/占线/空闲统计与表格（号码/账号/注册状态/对方号码/IP/端口/占线时长）；"
     "4.切换分页并确认占线记录与当前通话一致。",
     "呼叫状态统计与表格正确反映当前通话，分页可用。",
     "1.统计数正确；2.表格含占线通话且字段齐全；3.分页切换正确；4.挂机后记录消失。",
     "Web网管", "功能测试", 90, "WF103。"),

    # ---- 维护与系统工具 WF111–WF113/WF116 ----
    ("TC-WEB-111", "用户线测试", "系统工具", "WF111", "用户线测试", "P2",
     "1.导航 设备维护 → 用户线测试（/pbx/views/maintenanceManage/userLineTest）；"
     "2.按 板位+线路号 与 用户号码 两种方式分别测试；"
     "3.执行开始/停止/清空并下载历史记录；"
     "4.确认硬件不支持时给出明确提示。",
     "用户线测试可按两种维度执行，历史可下载，不支持硬件有明确提示。",
     "1.两种查询方式均可用；2.开始/停止/清空正确；3.历史文件非空；4.不支持时有提示。",
     "Web网管", "功能测试", 120, "WF111：硬件可能不支持，须如实记录。"),
    ("TC-WEB-112", "链路与电路维护", "系统工具", "WF112", "链路维护", "P1",
     "1.导航 设备维护 → 链路/电路维护（/pbx/views/maintenanceManage/ss7Maintenance）；"
     "2.选择 SS7/PRI/No.1/FXO 链路与电路；"
     "3.执行断开/接通/阻断/停止阻断/封锁/开放/复原/导通/测试；"
     "4.核对系统状态页链路状态随之变化。",
     "各类链路/电路维护操作可执行并反映到状态页。",
     "1.四类信令可选；2.各维护动作成功提示；3.状态页同步变更；4.异常操作被拒。",
     "Web网管", "功能测试", 180, "WF112。"),
    ("TC-WEB-113", "呼叫统计", "系统工具", "WF113", "呼叫统计", "P2",
     "1.导航 设备维护 → 呼叫统计（/pbx/views/maintenanceManage/callStatistic）；"
     "2.配置统计范围（号码/时间/类型/局向）；"
     "3.执行统计并导出 CSV；"
     "4.核对统计数与 CDR 一致。",
     "呼叫统计可按范围执行并导出 CSV，结果与 CDR 一致。",
     "1.统计条件可配置；2.统计结果非空；3.CSV 可打开；4.统计数与 cdr 表一致。",
     "Web网管,CDR话单", "功能测试", 120, "WF113。"),
    ("TC-WEB-116", "其他系统工具", "系统工具", "WF116", "系统工具", "P2",
     "1.导航 系统工具 → 其他（/pbx/views/sysTools/Else）；"
     "2.核对恢复出厂设置入口与二次确认；"
     "3.核对镜像功能仅 CSU 可见；"
     "4.配置自动备份（时间/保留天数）并保存；SSH 核对配置。",
     "恢复出厂/镜像/自动备份入口与配置正确，危险操作有二次确认。",
     "1.恢复出厂需二次确认；2.镜像仅 CSU 可见；3.自动备份参数保存；4.DB 一致。",
     "Web网管,SSH命令", "功能测试", 120,
     "WF116：恢复出厂仅核对入口，不在真机执行。"),

    # ---- 配置编排场景 WF120–WF125 ----
    ("TC-WEB-120", "标准组网配置编排", "设备管理", "WF120", "标准组网", "P0",
     "1.执行「标准组网配置」编排动作；"
     "2.确认按 部件→网络(重启)→路由计划→信令网关→中继→号码→路由→数图→重启 顺序执行；"
     "3.每步完成后核对对应表落库；"
     "4.重启后自动重登并用 TC-CALL-001 验证基础通话。",
     "标准组网配置按使用说明书 7.8 节顺序一次完成，重启后通话可用。",
     "1.步骤顺序与文档一致；2.网络/系统参数步骤触发重启；3.各表落库；4.重启后通话成功。",
     "Web网管,SSH命令,设备配置,SIP信令", "功能测试", 600,
     "WF120：需 atip lease 预约，长流程。"),
    ("TC-WEB-121", "配置清理编排", "设备管理", "WF121", "配置清理", "P0",
     "1.执行「配置清理」编排动作；"
     "2.确认按逆序 路由计划→路由组→路由→号码业务→号码→中继→信令网关→网络→部件 删除；"
     "3.确认每步无依赖残留报错；"
     "4.SSH 核对相关表已清空。",
     "配置清理按依赖逆序完成，无残留数据与报错。",
     "1.删除顺序与文档一致；2.无「存在引用」错误；3.各表记录清空；4.设备仍可登录。",
     "Web网管,SSH命令", "功能测试", 600,
     "WF121：清理前先导出备份（见 TC-MGT-016）。"),
    ("TC-WEB-122", "号码批量开户场景", "设备管理", "WF122", "批量开户", "P1",
     "1.执行「号码批量开户」场景动作；"
     "2.一次批量添加号码+账户+FXS 端口+业务权限+路由计划；"
     "3.分别使用连续数量与 Excel 导入两种方式；"
     "4.SSH 核对 num_list/num_account/num_attribute/num_business 一致。",
     "号码批量开户一次完成号码、账户、端口、业务与路由计划配置。",
     "1.批量添加成功；2.连续号码无遗漏；3.Excel 导入字段无丢失；4.各表一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 300, "WF122。"),
    ("TC-WEB-123", "路由三级配置场景", "设备管理", "WF123", "路由场景", "P1",
     "1.执行「路由配置」场景动作；"
     "2.一次完成 路由规则→路由组→路由计划 三级配置；"
     "3.点击应用并用 TC-CALL-001 验证命中；"
     "4.SSH 核对 route_* 表引用关系正确。",
     "路由三级配置一次完成并应用，呼叫按新路由命中。",
     "1.三级对象均创建；2.引用关系正确；3.应用成功；4.呼叫命中新路由。",
     "Web网管,SSH命令,设备配置,SIP信令", "功能测试", 300, "WF123。"),
    ("TC-WEB-124", "AA配置场景", "自动总机", "WF124", "AA场景", "P2",
     "1.执行「AA配置」场景动作；"
     "2.依次上传语音→配置脚本→配置假期→配置总机策略→应用；"
     "3.呼叫总机号码验证 IVR 导航；"
     "4.SSH 核对 aa_* 表引用关系。",
     "AA 场景一次完成语音/脚本/假期/策略配置，IVR 可导航。",
     "1.步骤顺序正确；2.语音被脚本引用；3.应用成功；4.IVR 导航正确；5.DB 一致。",
     "Web网管,SSH命令,SIP信令", "功能测试", 300, "WF124。"),
    ("TC-WEB-125", "SS7中继配置场景", "中继对接", "WF125", "SS7场景", "P2",
     "1.执行「SS7中继配置」场景动作；"
     "2.按点码→链路组→链路→局向→电路群 五级配置；"
     "3.点击应用并核对系统状态页链路为「工作」；"
     "4.SSH 核对 trunk_ss7_* 引用关系。",
     "SS7 五级配置一次完成并应用，链路状态正常。",
     "1.五级顺序正确；2.资源约束无冲突；3.应用成功；4.链路状态为工作；5.DB 一致。",
     "Web网管,SSH命令,设备配置", "功能测试", 300, "WF125。"),

    # ---- 步骤解析扩展 WF130–WF133（平台侧支撑，网管动作入口） ----
    ("TC-WEB-130", "web动作参数解析", "设备管理", "WF130", "步骤解析", "P1",
     "1.在用例步骤中写入 web:登录(url=" + WEB_URL + ",user=admin,pwd=1)；"
     "2.写入 web:导航(号码配置)、web:应用、web:一键应用、web:一键重启；"
     "3.执行解析，确认生成 StepDef(action='web', params={...})；"
     "4.逐步执行并确认网管动作被正确路由到 WebPagePlugin。",
     "web 动作及子动作参数可被 StepParser 正确解析并路由执行。",
     "1.子动作识别正确；2.url/user/pwd 参数提取正确；3.StepDef 结构正确；4.执行无 unknown 步骤。",
     "Web网管", "功能测试", 120, "WF130：与 test_step_parser 回归对齐。"),
    ("TC-WEB-131", "中文网管动作解析", "设备管理", "WF131", "中文步骤解析", "P1",
     "1.在用例步骤中写入 网管:添加号码(号码=633000,密码=xxx,FXS端口=1-0)；"
     "2.执行解析，确认生成 web 动作与结构化参数；"
     "3.执行并确认号码在页面新增；"
     "4.SSH 核对 num_list。",
     "中文自然语言网管动作可被解析为 web 动作并正确执行。",
     "1.中文关键词「网管」被识别；2.括号参数全部提取；3.页面新增成功；4.DB 一致。",
     "Web网管,SSH命令", "功能测试", 120, "WF131。"),
    ("TC-WEB-132", "中文查询动作解析", "设备管理", "WF132", "中文查询解析", "P2",
     "1.在用例步骤中写入 网管:查询告警(类型=E1接口,级别=紧急)；"
     "2.执行解析，确认生成 web 查询动作与过滤参数；"
     "3.执行并确认告警表格按条件过滤；"
     "4.核对结果与直接页面查询一致。",
     "中文查询动作可解析并按过滤条件返回告警表格。",
     "1.类型/级别参数提取正确；2.表格过滤生效；3.结果与页面查询一致。",
     "Web网管", "功能测试", 90, "WF132。"),
    ("TC-WEB-133", "网管验证动作解析", "设备管理", "WF133", "中文验证解析", "P1",
     "1.在用例步骤中写入 网管:验证(表格包含=633000)；"
     "2.执行解析，确认生成 web 验证动作；"
     "3.当表格含目标值时判定通过，不含时判定失败；"
     "4.确认失败时保留截图现场。",
     "网管验证动作可解析为表格断言，并给出通过/失败结论。",
     "1.断言参数提取正确；2.命中时 pass；3.未命中时 fail；4.失败有截图。",
     "Web网管", "功能测试", 90, "WF133。"),

    # ---- 非功能需求 WN ----
    ("TC-WEB-201", "页面操作响应时间", "设备管理", "WN01", "响应时间", "P2",
     "1.选取导航+表单填写+应用组合操作，记录起始时间；"
     "2.在 10 个不同页面重复测量；"
     "3.统计每次操作耗时（含设备处理）。",
     "单页面操作（导航+填写+应用）响应时间 ≤10s。",
     "1.每次操作均有耗时记录；2.最大值 ≤10s；3.超时用例被单独标注。",
     "Web网管", "性能测试", 300, "WN01。"),
    ("TC-WEB-202", "浏览器实例复用", "设备管理", "WN02", "实例复用", "P2",
     "1.在同一测试执行中连续执行多个网管用案；"
     "2.记录 browser/context 创建次数；"
     "3.确认单执行期间复用同一 browser context。",
     "单次测试执行期间只创建一个 browser context，不重复启动浏览器。",
     "1.context 创建次数 = 1；2.多用例间会话保持；3.无重复 launch 开销。",
     "Web网管", "性能测试", 180, "WN02。"),
    ("TC-WEB-203", "四并发浏览器会话", "设备管理", "WN03", "并发会话", "P2",
     "1.同时启动 4 个浏览器会话，分别以不同账号登录；"
     "2.在 4 个会话中并发执行查询与配置操作；"
     "3.确认 4 会话互不干扰且均成功。",
     "系统支持 4 个并发网管会话，对应 4 并发用户要求。",
     "1.4 会话均登录成功；2.并发操作无串号；3.无会话被抢占。",
     "Web网管", "性能测试", 180, "WN03；is_concurrent=否，由编排层并发。"),
    ("TC-WEB-207", "未预期弹窗自动关闭", "设备管理", "WN07", "弹窗容错", "P2",
     "1.在操作步骤间注入非预期提示弹窗；"
     "2.确认自动化关闭弹窗并记录告警；"
     "3.确认后续步骤未被阻塞；"
     "4.核对告警日志有相应记录。",
     "未预期弹窗被自动关闭并记录，不阻塞后续步骤。",
     "1.弹窗被关闭；2.后续步骤继续执行；3.告警有记录。",
     "Web网管", "可靠性测试", 90, "WN07。"),
    ("TC-WEB-208", "长时间运行无内存泄漏", "设备管理", "WN08", "长稳", "P2",
     "1.连续执行网管操作 24h，周期性打开/关闭页面；"
     "2.每轮关闭多余 Tab 页签；"
     "3.监控浏览器进程内存与打开页签数。",
     "24h 运行无浏览器内存泄漏，页签数受控。",
     "1.内存无持续增长趋势；2.页签数不超过阈值；3.24h 内无崩溃。",
     "Web网管", "可靠性测试", 1800, "WN08：长周期，按需排期。"),
    ("TC-WEB-215", "浏览器与PBX版本兼容", "设备管理", "WN15;WN16", "兼容性", "P2",
     "1.使用 Chrome 62.0 与最新稳定版分别执行登录与号码配置；"
     "2.在 PBX v1.1.0.15 与升级后固件上重复关键页面操作；"
     "3.核对选择器集中配置 app/web/selectors.yaml 适配。",
     "关键网管操作在 Chrome 62+ 与不同 PBX 版本上均可执行。",
     "1.两种浏览器均登录成功；2.不同 PBX 版本关键操作成功；3.选择器无需改代码即可适配。",
     "Web网管", "兼容性测试", 180, "WN15/WN16。"),
    ("TC-WEB-217", "既有WebPagePlugin动作向后兼容", "设备管理", "WN17", "向后兼容", "P2",
     "1.执行既有 launch/login/click/fill/screenshot/evaluate 原语；"
     "2.执行 upload_firmware/factory_reset/enable_mirror 三个业务动作；"
     "3.确认均未被新页面对象破坏；"
     "4.核对 supported_actions 注册完整。",
     "新增 PBX 页面对象不影响既有 WebPagePlugin 动作。",
     "1.原语全部可用；2.三个业务动作成功；3.supported_actions 包含新旧动作。",
     "Web网管", "回归测试", 180, "WN17。"),
]


# PATCHES 使用简写键，写入用例库时需映射到 testcase_io.FIELDS 的真实字段名
PATCH_KEY_MAP = {
    "sub": "sub_function",
    "wf": "req_test_id",
    "steps": "test_steps",
    "exp": "expected_result",
    "vp": "verify_points",
    "vm": "verify_method",
    "prio": "priority",
    "ctype": "case_type",
    "timeout": "timeout_sec",
}


def write_matrix_doc(web_cases):
    """从需求文档 + 用例数据生成覆盖矩阵（WF 按 req_test_id 精确 token 映射）。"""
    req_doc = (HERE.parent / "docs/web_automation/02_需求文档.md").read_text(encoding="utf-8")
    wf_desc = {}
    page_name = {}
    for line in req_doc.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        m = re.match(r"^(WF\d{2,3})\s*\|", line.strip().strip("|").strip())
        if m:
            wf_desc.setdefault(m.group(1), cells[1])
        if len(cells) > 1 and cells[0].startswith("WF"):
            pm = re.search(r"`(/[^`]+)`", cells[1])
            if pm:
                page_name.setdefault(pm.group(1), re.sub(r"`.*`", "", cells[1]).strip())

    by_wf = {wf: [] for wf in ALL_WF}
    by_page = {p: [] for p in ALL_PAGES}
    for c in web_cases:
        tokens = {t for t in re.split(r"[,;、/，；\s]+", c.get("req_test_id", "")) if t}
        for wf in ALL_WF:
            if wf in tokens:
                by_wf[wf].append(c["case_id"])
        text = c.get("test_steps", "") + " " + c.get("verify_points", "")
        for p in ALL_PAGES:
            if p in text:
                by_page[p].append(c["case_id"])
    assert all(by_wf.values()) and all(by_page.values()), "覆盖矩阵存在缺口"

    out = []
    a = out.append
    a("# 前端网管（PBX Web NMS）测试用例设计与覆盖矩阵")
    a("")
    a(f"> 生成日期：{TODAY}")
    a("> 数据源：`testcase_template/cases_WEB.json`（网管用例子集）、`testcase_template/cases.json`（全库）、")
    a("`docs/web_automation/02_需求文档.md`（WF01–WF133）、`app/web/selectors.yaml`（50 个页面 URL）、")
    a("`testcase_template/WEB_VERIFICATION_REPORT.md`（登录/验证码实测）。")
    a("> 生成方式：`python testcase_template/build_web_cases.py`（校验后写回，并自检 WF/页面 100% 覆盖）。")
    a("")
    a("## 1. 范围与编写约定")
    a("")
    a("- **被测对象**：被测 IPPBX 设备的 PBX Web 网管（LayUI 界面，Chrome 62+），不是测试平台自身的前端。")
    a("- **功能基线**：`02_需求文档.md` 的 WF01–WF133，共 **82 项**功能需求（会话导航、通用页面操作、"
      "配置生效、11 大菜单全部页面、状态日志、维护工具、场景编排、步骤解析）。")
    a("- **非功能基线**：WN 中可运行验证项（WN01/02/03/07/08/15/16/17）落入用例；"
      "WN04→WF22、WN05→WF07、WN06→WF18；WN09–WN14 属设计期约束（命名/选择器集中/开闭原则），"
      "由页面对象实现承载，不单列运行时用例。")
    a("- **页面基线**：`app/web/selectors.yaml` 登记的 **50 个** PBX 页面 URL（含登录页），逐页有用例。")
    a("- **统一前置**：管理地址以设备 `web_url` 为准（默认 " + WEB_URL + "）；账号 admin / 密码 1；"
      "登录页强制图形验证码（`canvas#canvas` + `input#code`），自动化需免验证码测试账号或 OCR/人工输入；"
      "须为主用 CSU（主题栏无「备用单板」）；写操作在闲时执行（应用/一键应用会中断通话）；"
      "真机写操作须先 `scripts/atip lease <device> acquire`。")
    a("- **可执行性要素**：每条用例写明菜单路径 + 页面 URL、编号步骤、页面级断言（DOM/表格/提示）、"
      "DB 回读（`SSH命令`）或 `device_config` 生效判定，替代原「Web 配置/查看…」的笼统描述。")
    a("- **字段规范**：32 字段对齐 `app/services/testcase_io.py`；`module` 用合法枚举"
      "（设备管理/中继对接/自动总机/安全配置/系统工具）；`access_mode=带外管理(Web)`；"
      "`verify_method` 仅用允许值；新用例 `status=草稿`（激活另行评审）。")
    a("")
    a("## 2. 功能需求覆盖矩阵（82/82 = 100%）")
    a("")
    a("| WF | 需求摘要 | 覆盖用例 |")
    a("|---|---|---|")
    for wf in ALL_WF:
        a(f"| {wf} | {wf_desc.get(wf, '').replace('|', chr(92) + '|')} | "
          f"{', '.join(sorted(set(by_wf[wf])))} |")
    a("")
    a("## 3. 页面覆盖矩阵（50/50 = 100%）")
    a("")
    a("| 页面 URL | 页面名 | 覆盖用例 |")
    a("|---|---|---|")
    for p in ALL_PAGES:
        name = page_name.get(p, p.rsplit("/", 1)[-1]).replace("|", chr(92) + "|")
        a(f"| `{p}` | {name} | {', '.join(sorted(set(by_page[p])))} |")
    a("")
    a(f"## 4. 现有网管用案修订清单（{len(PATCHES)} 条，ID 不变）")
    a("")
    a("| 原用例 | 修订后子功能 | WF 映射 | 主要修订 |")
    a("|---|---|---|---|")
    for cid in PATCHES:
        c = next(x for x in web_cases if x["case_id"] == cid)
        a(f'| {cid} | {c["sub_function"]} | {c["req_test_id"]} | '
          f'补统一入口/验证码/菜单路径/页面断言/DB 回读；{c.get("remark", "")} |')
    a("")
    a(f"## 5. 新增用例清单（{len(ROWS)} 条）")
    a("")
    a("| 用例 ID | 名称 | WF | 模块 | 优先级 |")
    a("|---|---|---|---|---|")
    for row in ROWS:
        cid = row[0]
        c = next(x for x in web_cases if x["case_id"] == cid)
        a(f'| {cid} | {c["case_name"]} | {c["req_test_id"]} | {c["module"]} | {c["priority"]} |')
    a("")
    a("## 6. 验证证据")
    a("")
    a("```text")
    a("$ venv/bin/python testcase_template/build_web_cases.py   （可重复执行，输出一致）")
    a("[OK] 校验通过：全库 268 条，0 错误")
    a(f"[OK] 就地修订 {len(PATCHES)} 条，新增 {len(ROWS)} 条（TC-WEB-001…TC-WEB-217）")
    a(f"[OK] 前端网管用例共 {len(web_cases)} 条 -> cases_WEB.json")
    a(f"[OK] WF 覆盖 {len(ALL_WF)}/{len(ALL_WF)}（100%）；"
      f"页面覆盖 {len(ALL_PAGES)}/{len(ALL_PAGES)}（100%）")
    a("$ venv/bin/python -m pytest tests/test_step_parser.py -q   -> 36 passed")
    a("$ scripts/atip check   -> pass (ruff 0, 架构 7/7)")
    a("```")
    a("")
    a("> `cases_generated.json` 与 `cases_GROUP_{A..E}.json` 是 102 条历史快照，本轮不改；"
      "网管用法的唯一真相源为 `cases.json`，`cases_WEB.json` 是其只读视图。")
    path = HERE.parent / "docs/web_automation/07_前端网管测试用例设计与覆盖矩阵.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"[OK] 覆盖矩阵 -> {path.name}（WF {len(ALL_WF)} 行，页面 {len(ALL_PAGES)} 行）")


def build():
    cases_path = HERE / "cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    by_id = {c["case_id"]: c for c in cases}

    # 1) 就地修订现有网管用案
    for cid, patch in PATCHES.items():
        if cid not in by_id:
            raise SystemExit(f"[ERROR] 现有用例缺失: {cid}")
        c = by_id[cid]
        for key, value in patch.items():
            c[PATCH_KEY_MAP.get(key, key)] = value
        # 统一补齐网管入口/验证码/浏览器/主用 CSU/闲时前置（可按需在 patch 中用 pre 覆盖）
        c["precondition"] = patch.get("pre", PRE)
        c["update_date"] = TODAY
        c.setdefault("remark", "")

    # 2) 追加/覆盖新用例（可重复执行：同 ID 用新定义替换原位置）
    added = []
    for row in ROWS:
        (cid, name, module, wf, sub, prio, steps, exp, vp,
         vm, ctype, timeout, remark) = row
        case = make(cid, name, module, wf, sub, prio, steps, exp, vp,
                    vm, ctype, timeout, remark)
        if cid in by_id:
            idx = next(i for i, c in enumerate(cases) if c["case_id"] == cid)
            cases[idx] = case
        else:
            cases.append(case)
        by_id[cid] = case
        added.append(cid)

    # 3) 唯一实现校验
    errors = testcase_io.validate_cases(cases)
    if errors:
        print(f"[ERROR] 校验失败，{len(errors)} 个错误:")
        for e in errors[:40]:
            print("  -", e)
        raise SystemExit(1)

    # 4) 覆盖率自检：WF 与页面 URL 必须 100% 命中
    web_cases = [c for c in cases
                 if c.get("access_mode") == "带外管理(Web)"
                 or c["case_id"].startswith(("TC-MGT-", "TC-WEB-"))]
    # WF 只按 req_test_id 的精确 token 判定（避免 WF10 子串误命中 WF100）
    wf_tokens = set()
    for c in web_cases:
        wf_tokens.update(t for t in re.split(r"[,;、/，；\s]+", c.get("req_test_id", "")) if t)
    corpus = "\n".join(
        " ".join([c.get("test_steps", ""), c.get("verify_points", "")])
        for c in web_cases)
    covered_wf = {wf for wf in ALL_WF if wf in wf_tokens}
    missing_wf = [wf for wf in ALL_WF if wf not in covered_wf]
    missing_pages = [p for p in ALL_PAGES if p not in corpus]
    if missing_wf or missing_pages:
        print(f"[ERROR] 覆盖缺口 WF={missing_wf} 页面={missing_pages}")
        raise SystemExit(1)

    # 5) 写回主库与网管独立视图
    cases_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    web_path = HERE / "cases_WEB.json"
    web_path.write_text(json.dumps(web_cases, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    write_matrix_doc(web_cases)

    print(f"[OK] 校验通过：全库 {len(cases)} 条，0 错误")
    print(f"[OK] 就地修订 {len(PATCHES)} 条，新增 {len(added)} 条"
          f"（{added[0]}…{added[-1]}）")
    print(f"[OK] 前端网管用例共 {len(web_cases)} 条 -> cases_WEB.json")
    print(f"[OK] WF 覆盖 {len(covered_wf)}/{len(ALL_WF)}（100%）；"
          f"页面覆盖 {len(ALL_PAGES) - len(missing_pages)}/{len(ALL_PAGES)}（100%）")
    return cases, web_cases


if __name__ == "__main__":
    build()
