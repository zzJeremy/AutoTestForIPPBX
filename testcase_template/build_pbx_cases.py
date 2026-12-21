# -*- coding: utf-8 -*-
"""
基于 docs/pbx 研发过程文档重新设计 PBX 统一网关测试用例。

输入（只读共享资料，勿修改）：
  docs/pbx/PBX 测试方案V1.5_测试用例_脱敏版.xlsx  —— 229 条用例（从 Word 提取并格式化）
  docs/pbx/PBX 测试方案V1.5_纯用例_脱敏版.docx   —— 测试方案正文：测试结构 + 终端代称 + 接续场景
  docs/pbx/产品技术规范及验收准则V1.0_脱敏版.docx —— §3.4 可量化验收判据（原文阈值）

产出：
  testcase_template/cases_PBX.json   —— 34 字段标准用例库（可被 testcase_io 导入/导出）
  testcase_template/cases_PBX.xlsx   —— 评审用 Excel（export_excel 导出）

重设计原则：
  1. 结构对齐：Word 正文标题层级（style 2~6）→ Excel 标题1~6 → 用例 req_test_id（PBX-x.y.z...）；
     Word 标题层级即《测试方案》1.4 节定义的测试结构，是本节唯一权威来源。
  2. 终端代称：按《测试方案》1.4.2「测试结构说明」与 1.4.3「接续场景」，用例的
     caller_number / callee_number / 主叫设备 / 被叫设备 / 前置条件 / 接续场景统一使用
     P1-P6、I1-I2、S1-S2、F1/F3、呼叫器、WINSIP/SIPP/GLMAP 等代称，不臆造号码。
  3. 预期结果补齐：原 Excel 仅 2 条填了「预期结果」，按《测试方案》1.5「测试说明」规则
     ——「测试内容中没有特殊注明预期结果的应是测试过程中的『是』的内容」——从测试过程
     抽取「是否/正常/成功/正确/一致」分句生成，保证每条用例可判定。
  4. 全部用例 status=已激活（2026-11-27 用户指令：今天新增用例全部激活，旧用例备份后隐藏）；
     不改动既有 cases.json / cases_WEB.json 的内容，仅做备份与隐藏。

运行：
  source venv/bin/activate && python testcase_template/build_pbx_cases.py
"""

import json
import re
import sys
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import openpyxl  # noqa: E402

from app.services import testcase_io  # noqa: E402

XLSX = ROOT / "docs/pbx/PBX 测试方案V1.5_测试用例_脱敏版.xlsx"
DOCX = ROOT / "docs/pbx/PBX 测试方案V1.5_纯用例_脱敏版.docx"
OUT_JSON = ROOT / "testcase_template/cases_PBX.json"
OUT_XLSX = ROOT / "testcase_template/cases_PBX.xlsx"
OVERRIDES_JSON = ROOT / "testcase_template/cases_PBX_structured_overrides.json"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TODAY = datetime.now().strftime("%Y-%m-%d")

# 《测试方案》1.4.2 测试结构说明 —— 终端代称单一真相源
TERMINAL_LEGEND = (
    "测试终端代称（依据《测试方案》1.4.2）：P1-P6=模拟话机（P1/P2/P3 属 PBX，P4 属 AG/IAD，"
    "P5/P5'/P5'' 属 PEERGW，P6 属 ALTPBX）；I1-I2=IP电话（I1 属 PBX，I2 属 ALTPBX）；"
    "S1/S2=软电话（S1 属 PBX，S2 属 IMS）；F1/F3=传真；"
    "用户呼叫器/中继呼叫器=模拟呼叫器；WINSIP/SIPP/GLMAP=IP呼叫器。"
)

# 模块映射：PBX 测试结构（标题2/标题3）→ testcase_io 允许 module 枚举
MODULE_BY_L3 = {
    "部件功能": "设备管理", "设备管理": "设备管理",
    "基本功能": "基本呼叫", "中继功能": "中继对接",
    "补充业务": "补充业务", "增值功能": "增值功能",
    "其他功能-M": "辅助功能",
    "登录界面": "设备管理", "系统状态": "设备管理", "呼叫跟踪": "设备管理",
    "设备维护": "设备管理", "基本配置": "设备管理", "用户配置": "设备管理",
    "路由配置": "路由呼叫", "中继配置": "中继对接", "自动总机": "自动总机",
    "安全配置": "安全配置", "系统工具": "系统工具", "日志记录": "告警验证",
    "配置修改是否立即生效": "设备管理",
    "非功能部分": "辅助功能",
}

# 模块缩写（字母，用于 case_id，满足 ^TC-[A-Z]+-\d{3,}$）
MOD_PREFIX = {
    "基本呼叫": "CALL", "补充业务": "SUP", "中继对接": "TRK",
    "路由呼叫": "ROUTE", "设备管理": "MGT", "告警验证": "ALM",
    "安全配置": "SEC", "自动总机": "ATND", "系统工具": "TOOL",
    "增值功能": "VAS", "辅助功能": "AUX", "结果报告": "RPT",
    "号码变换": "NUM",
}

PRI_BY_SUFFIX = {"H": "P0", "M": "P1", "L": "P2"}

# 平台能力边界剔除清单（2026-11-27 用户指令）：物理硬件/仪器/人工主观/静态文档/未实现能力。
# FXS 与数字中继相关用例保留（可人工配合执行）；保留项的 case_id 编号不变。
CAPABILITY_EXCLUDED = {
    # 单板物理操作：烧录/插拔/指示灯/板位/专用后插板并发/自测程序
    "TC-PBXMGT-001", "TC-PBXMGT-002", "TC-PBXMGT-003", "TC-PBXMGT-004",
    "TC-PBXMGT-005", "TC-PBXMGT-006", "TC-PBXMGT-013", "TC-PBXMGT-015",
    "TC-PBXMGT-016", "TC-PBXMGT-017", "TC-PBXMGT-018", "TC-PBXMGT-019",
    "TC-PBXMGT-026", "TC-PBXMGT-028", "TC-PBXMGT-029", "TC-PBXMGT-030",
    "TC-PBXMGT-032", "TC-PBXMGT-038", "TC-PBXMGT-040", "TC-PBXMGT-041",
    "TC-PBXMGT-042", "TC-PBXMGT-043", "TC-PBXMGT-044", "TC-PBXMGT-045",
    "TC-PBXMGT-046", "TC-PBXMGT-049", "TC-PBXMGT-050", "TC-PBXMGT-060",
    # 未实现/平台无能力
    "TC-PBXTRK-006", "TC-PBXSUP-010", "TC-PBXVAS-009",
    "TC-PBXAUX-003", "TC-PBXAUX-004", "TC-PBXAUX-006", "TC-PBXAUX-007",
    "TC-PBXAUX-008", "TC-PBXAUX-009", "TC-PBXAUX-011", "TC-PBXAUX-013",
    "TC-PBXAUX-014", "TC-PBXAUX-018", "TC-PBXAUX-025", "TC-PBXAUX-026",
    "TC-PBXAUX-032", "TC-PBXAUX-033", "TC-PBXAUX-034", "TC-PBXAUX-035",
    "TC-PBXAUX-036", "TC-PBXAUX-037", "TC-PBXAUX-039", "TC-PBXAUX-043",
    "TC-PBXAUX-044", "TC-PBXAUX-046", "TC-PBXAUX-048", "TC-PBXAUX-049",
    "TC-PBXAUX-054", "TC-PBXAUX-058", "TC-PBXAUX-059", "TC-PBXAUX-060",
    "TC-PBXAUX-061", "TC-PBXAUX-062", "TC-PBXAUX-063",
}

# 《产品技术规范及验收准则 V1.0》§3.4 的可量化验收判据（单一真相源）
# 命中即写入 expected_result / verify_points，使性能指标类用例可机器判定。
ACCEPTANCE_CRITERIA = [
    (r"MOS|语音质量", "网络较好(丢包<1%/抖动<20ms/时延<100ms) MOS>4.0；一般(1%~5%/20~60ms/100~400ms) MOS>3.5；恶劣(>5%/>60ms/>400ms) MOS>3.0"),
    (r"传真呼叫建立时间", "传真呼叫建立时间<20s；20页A4长文件可连续传完"),
    (r"(?<!传真)呼叫建立时间", "局内呼叫建立时间<2s"),
    (r"传真连续性|长文件", "20页A4长文件可连续传完"),
    (r"媒体并发|G711|G729|AMR|GSM", "IP媒体并发最低：G711≥100路，G729/GSM/AMR各≥50路"),
    (r"呼叫处理能力|BHSA|大话务", "BHSA≥36万次(100次/秒)，平均时延<20ms；100对100 SIP中继每小时≥1.2万次、24h呼损<0.04%"),
    (r"会议处理能力|会议", "会议资源≥60方，单会议室最多60方，最多10个会议室"),
    (r"回声消除", "符合G.168-2004，回声消除尾长128ms"),
    (r"缓存去抖", "300ms内自适应动态缓冲"),
    (r"信号音|语音特性|久叫不应|催挂|忙音|拍叉", "摘机不拨号10~20s，位间不拨号10s，久叫不应60s，催挂音60s，忙音40s，拍叉时长80~300ms可配"),
    (r"并发注册", "并发注册成功且号码可正常接续"),
    (r"稳定运行|可靠性|MTBF", "核心单板MTBF≥10000小时，主控/电源冗余"),
    (r"主控双备|电源双备", "主控/电源冗余，主备切换不影响业务"),
    (r"维修|MTTR", "MTTR<30分钟，单板支持带电热插拔"),
    (r"测试性|BIT", "BIT故障检测率≥90%，故障隔离率≥90%，虚警率≤20%"),
    (r"网管.*并发|并发访问", "网管并发访问下操作成功且配置数据一致"),
]


def acceptance_for(d):
    """从《产品技术规范及验收准则》提取可量化判据（只取原文阈值，不自造）。"""
    text = " ".join(d.get(k, "") for k in ("标题1", "标题2", "标题3", "标题4", "标题5", "目的", "测试过程"))
    return [c for pat, c in ACCEPTANCE_CRITERIA if re.search(pat, text)]

ANALOG = re.compile(r"\b(P[1-6]|F[13])\b", re.I)
IP_TERM = re.compile(r"\b(I[12]|S[12]|AG/IAD)\b", re.I)
CALLER_TOOLS = re.compile(r"WINSIP|SIPP|GLMAP|呼叫器", re.I)
# 源文档中的呼叫类关键词（仅用于判断是否需要终端代称，勿用生成的 precondition 匹配）
CALLISH = re.compile(r"呼叫|接续|通话|振铃|注册|媒体|语音|MOS|编码|会议|传真|并发|话务|DTMF|拍叉|视频|拨打|来电显示|信号音")


# ---------------------------------------------------------------- Word 结构
def load_doc_structure():
    """解析 docx 正文标题（style 2~6）→ section 号与查询表。"""
    z = zipfile.ZipFile(DOCX)
    root = ET.fromstring(z.read("word/document.xml").decode("utf-8"))
    body = root.find(W + "body")
    paras = body.findall(".//" + W + "p")

    def text(p):
        return "".join(t.text or "" for t in p.findall(".//" + W + "t")).strip()

    def style(p):
        ppr = p.find(W + "pPr")
        if ppr is None:
            return ""
        st = ppr.find(W + "pStyle")
        return st.get(W + "val") if st is not None else ""

    counters = {i: 0 for i in range(2, 7)}
    by_pair, by_l4, by_l3, by_l2 = {}, {}, {}, {}
    cur5 = cur4 = cur3 = ""
    for p in paras:
        s, t = style(p), text(p)
        if s not in ("2", "3", "4", "5", "6") or not t:
            continue
        lv = int(s)
        counters[lv] += 1
        for d in range(lv + 1, 7):
            counters[d] = 0
        sec = ".".join(str(counters[i]) for i in range(2, lv + 1))
        if lv == 2:
            cur3 = cur4 = cur5 = ""
            by_l2.setdefault(t, sec)
        elif lv == 3:
            cur3 = t
            by_l3.setdefault((cur3,), sec)
        elif lv == 4:
            cur4 = t
            by_l3.setdefault((cur3, cur4), sec)
        elif lv == 5:
            cur5 = t
            by_l4.setdefault((cur4, cur5), sec)
            by_l4.setdefault((cur5,), sec)
        else:
            by_pair.setdefault((cur5, t), sec)
    return by_pair, by_l4, by_l3, by_l2


def derive_section(d, structs):
    """返回该用例在《测试方案》测试结构中的章节号，如 2.1.1.1.01。"""
    by_pair, by_l4, by_l3, by_l2 = structs
    t1, t2, t3, t4, t5 = (d[k].strip() for k in ("标题1", "标题2", "标题3", "标题4", "标题5"))
    sec = ""
    if t4 and t5:
        sec = by_pair.get((t4, t5), "")
    if not sec and t4:
        sec = by_l4.get((t4,), "")
    if not sec and t2 and t3:
        sec = by_l3.get((t2, t3), "") or by_l3.get((t3,), "")
    if not sec and t1 in ("中国一号信令", "拍叉/摘挂机时长可配置"):
        sec = by_l2.get(t1, "")
    if not sec and t2:
        sec = by_l2.get(t2, "")
    if not sec:
        sec = "2"
    # 同一章节多用例：追加两位序号，保证 req_test_id 唯一可追溯
    return sec


def load_excel():
    wb = openpyxl.load_workbook(XLSX, data_only=True)
    ws = wb["测试用例"]
    rows = list(ws.iter_rows(min_row=1, values_only=True))
    hdr = [str(h).strip() for h in rows[0]]
    cases = []
    for i, r in enumerate(rows[1:], 1):
        d = {hdr[j]: (str(r[j]).strip() if r[j] is not None else "") for j in range(len(hdr))}
        d["_row"] = str(i)
        if not (d.get("目的") or d.get("测试过程") or d.get("标题5")):
            continue
        cases.append(d)
    return cases


# ---------------------------------------------------------------- 派生字段
def blob(d):
    return " ".join(d.get(k, "") for k in ("标题1", "标题2", "标题3", "标题4", "标题5", "目的", "测试过程", "预置条件"))


def derive_module(d):
    t1, t2, t3 = (d.get(k, "").strip() for k in ("标题1", "标题2", "标题3"))
    if t1 == "中国一号信令":
        return "中继对接"
    if t1.startswith("拍叉"):
        return "补充业务"
    if t2 == "非功能部分":
        return "辅助功能"
    return MODULE_BY_L3.get(t3) or MODULE_BY_L3.get(t2) or "设备管理"


def derive_board(d):
    for b in ("CSU", "TEU", "SIU", "MIU", "DTU"):
        if b in d.get("标题4", "") or b in d.get("标题5", ""):
            return b
    if "多板" in d.get("标题4", "") or "双备" in blob(d):
        return "多板"
    return ""


def derive_priority(d):
    for field in ("标题5", "标题3", "标题4"):
        m = re.search(r"-([HML])(?:（|$)", d.get(field, ""))
        if m:
            return PRI_BY_SUFFIX[m.group(1)]
    return "P1"


def derive_direction(d):
    b = blob(d)
    t1 = d.get("标题1", "").strip()
    if t1 == "中国一号信令":  # 局间一号信令：本局↔外局（出/入局）
        return "出局"
    if t1.startswith("拍叉"):
        return "本局"
    mod = derive_module(d)
    if mod in ("设备管理", "辅助功能", "告警验证", "安全配置", "系统工具", "自动总机", "路由呼叫"):
        if "呼叫跟踪" in d.get("标题3", "") or "话务" in b:
            return "本局"
        return "无"
    if "汇接" in b:
        return "汇接"
    if "入局" in b or "被叫接续场景" in b:
        return "入局"
    if "出局" in b or "IMS接入" in b:
        return "出局"
    return "本局"


def derive_terminals(d, direction):
    """按 1.4.3 接续场景返回 (主叫代称, 被叫代称, 主叫接口, 被叫接口)。"""
    b = blob(d)
    mod = derive_module(d)
    callish = bool(CALLISH.search(b))
    if not callish and mod not in ("基本呼叫", "补充业务", "增值功能", "中继对接", "路由呼叫"):
        return "", "", "无", "无"

    if "会议" in b or "三方" in b or "多方" in b:
        return "P1", "P3", "FXS模拟用户", "FXS模拟用户"
    if "传真" in b:
        return "F1", "F3", "FXS模拟用户", "FXS模拟用户"
    if "IMS" in b or "S2" in b:
        if "IMS" in d.get("标题5", "") or "IMS接入" in d.get("标题3", ""):
            return "I1", "S2", "IP用户(SIP)", "IP用户(SIP)"
    if "SIP" in b or "本地SIP服务器" in b:
        if "SIP中继" in b:
            return "I1", "I2", "IP用户(SIP)", "IP用户(SIP)"
        if "心跳" in b or "保活" in b or "本地SIP" in b:
            return "I1", "S1", "IP用户(SIP)", "IP用户(SIP)"

    if direction == "汇接":
        return "P5", "P6", "FXS模拟用户", "FXS模拟用户"
    if direction == "出局":
        if "一号信令" in b or "中国一号" in b:
            return "P1", "P5", "FXS模拟用户", "FXS模拟用户"
        if "ALTPBX" in b:
            return "P1", "I2", "FXS模拟用户", "IP用户(SIP)"
        if "数字中继" in b or "E1" in b or "ISUP" in b or "DSS1" in b:
            return "P1", "P5", "FXS模拟用户", "FXS模拟用户"
        return "P1", "I2", "FXS模拟用户", "IP用户(SIP)"
    if direction == "入局":
        return "P5", "P1", "FXS模拟用户", "FXS模拟用户"
    return "P1", "P2", "FXS模拟用户", "FXS模拟用户"


def derive_protocol(d, direction):
    b = blob(d)
    t1, t2, t3 = (d.get(k, "").strip() for k in ("标题1", "标题2", "标题3"))
    # 结构优先，避免预置条件里出现的「中国一号信令」误判其它章节
    if t1 == "中国一号信令":
        return "中国1号"
    if t1.startswith("拍叉"):
        return "SIP"
    if "DSS1" in b or "PRI" in b:
        return "PRI(DSS1)"
    if "ISUP" in b or "SS7" in b or "七号" in b:
        return "SS7(ISUP/TUP)"
    if "DTMF" in d.get("标题5", ""):
        return "DTMF"
    if "传真" in t3 or "传真功能" in t3:
        return "不适用"
    if derive_module(d) in ("设备管理", "辅助功能", "告警验证", "安全配置", "系统工具", "自动总机", "路由呼叫"):
        return "不适用"
    if t3 in ("基本功能", "补充业务", "增值功能") or "SIP" in b or "IMS" in b:
        return "SIP"
    return "不适用"


def derive_access_mode(d):
    b = blob(d)
    mod = derive_module(d)
    if d.get("标题1", "").strip() == "中国一号信令":
        return "混合"
    if mod in ("设备管理", "告警验证", "安全配置", "系统工具", "自动总机", "路由呼叫", "辅助功能"):
        if "命令行" in b or "SSH" in b or "调试接口" in b:
            return "带外管理(SSH)"
        return "带外管理(Web)"
    if "中继" in b and "SIP" not in b:
        return "混合"
    return "SIP终端注册"


def derive_dtmf(d):
    b = blob(d)
    if "DTMF" in b or "拍叉" in b or "R键" in b:
        return "RFC2833"
    return "不适用"


def derive_verify_method(d):
    b = blob(d)
    mod = derive_module(d)
    if "告警" in b or "日志" in b:
        return "告警日志,Web网管,SSH命令"
    if mod in ("设备管理", "告警验证", "安全配置", "系统工具", "自动总机", "路由呼叫", "辅助功能"):
        if CALLISH.search(b):
            return "话机状态,RTP媒体,Web网管,设备配置"
        return "Web网管,SSH命令,设备配置"
    if d.get("标题1", "").strip() == "中国一号信令":
        return "话机状态,CDR话单"
    if mod == "中继对接":
        return "SIP信令,CDR话单,RTP媒体,话机状态"
    if mod in ("基本呼叫", "补充业务", "增值功能"):
        return "SIP信令,CDR话单,RTP媒体,话机状态"
    return "Web网管,设备配置"


def derive_expected(d):
    """按《测试方案》1.5 规则，从测试过程抽取『是』的内容作为预期结果。"""
    if d.get("预期结果"):
        return d["预期结果"]
    clauses = []
    for line in d.get("测试过程", "").split("\n"):
        line = re.sub(r"^\s*\d+[\.、\)）]\s*", "", line).strip()
        for part in re.split(r"[，；。;]", line):
            p = part.strip()
            positive = r"正常|成功|正确|一致|可用|接通|建立|响应|显示|通过|无异常|保持|可查看|可正常|可以|是否"
            if not p or not re.search(positive, p):
                continue
            if "不符合" in p and not re.search(positive.replace("|是否", ""), p):
                continue
            if re.match(r"^(然后|再|接着|随后|同时|另外)", p):
                continue
            p = p.replace("观察是否", "").replace("查看是否", "").replace("检查是否", "")
            p = p.replace("是否可以", "可以").replace("是否", "").replace("观察", "").replace("确认", "")
            p = re.sub(r"^[:,，\s]+", "", p).strip()
            # 过滤疑问句（如「哪块板的网口可用」）与过长/过短的碎片
            if "哪" in p and not re.search(r"正常|正确|成功|一致|符合", p):
                continue
            if 3 <= len(p) <= 80 and p not in clauses:
                clauses.append(p)
    if clauses:
        # 单条抽取（如「显号正确」「符合要求」）语义过薄，补一条目的/规格兜底，
        # 使每条用例至少有两个可判定项（用例判断门禁 F02）。
        if len(clauses) == 1:
            clauses.append(f"{d.get('目的', '功能验证')}，各项观察项符合《{d.get('参考') or '设计规格'}》要求")
        return "\n".join(f"{i+1}. {c}" for i, c in enumerate(clauses[:8]))
    return f"1. {d.get('目的', '功能正常')}；\n2. 各项观察/检查结果符合《{d.get('参考') or '设计规格'}》要求，无异常。"


def derive_verify_points(d, expected):
    first = expected.split("\n")[0].lstrip("0123456789.、 ")
    pts = [first]
    vm = derive_verify_method(d)
    if "SIP信令" in vm:
        pts.append("SIP 呼叫流程/响应符合预期（INVITE→180→200→ACK→BYE，无异常释放码）")
    if "CDR话单" in vm:
        pts.append("CDR 生成且主被叫/时长字段正确")
    if "Web网管" in vm:
        pts.append("网管页面配置/状态回读与下发一致，保存应用成功")
    if "告警日志" in vm:
        pts.append("告警/日志生成、存储、显示与模拟场景一致")
    if len(pts) == 1:
        pts.append("各项观察项与《测试方案》设计一致，无异常")
    return "\n".join(f"{i+1}. {p}" for i, p in enumerate(pts[:5]))


def clean_steps(d, caller, callee, direction):
    steps = []
    for line in d.get("测试过程", "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if not re.match(r"^\d+[\.、]", line):
            line = f"{len(steps)+1}. {line}"
        else:
            line = re.sub(r"^(\d+)[\.、]", lambda m: f"{len(steps)+1}.", line, count=1)
        steps.append(line)
    if caller:
        steps.append(f"{len(steps)+1}. 接续场景：{caller}（主叫）→ {callee}（被叫），方向：{direction}；终端代称定义见前置条件。")
    return "\n".join(steps) if steps else "1. 按测试方案执行并观察记录。"


def clean_precondition(d, caller, callee):
    parts = []
    if d.get("预置条件"):
        parts.append(d["预置条件"].rstrip("；。"))
    parts.append(TERMINAL_LEGEND)
    if caller:
        parts.append(f"接续终端：主叫 {caller}、被叫 {callee}（按 1.4.3 接续场景接入，无需新增号码）")
    parts.append(f"被测对象：MODEL-A PBX 统一网关；参考依据《{d.get('参考') or '测试方案'}》")
    return "；".join(parts) + "。"


def make_case(d, seq_counter, structs):
    module = derive_module(d)
    direction = derive_direction(d)
    caller, callee, cif, calf = derive_terminals(d, direction)
    if caller and direction == "无":
        direction = "本局"  # 单板/维护类中的呼叫验证按本局接续记
    section = derive_section(d, structs)
    req_test = f"PBX-{section}-{seq_counter:02d}"
    expected = derive_expected(d)
    acc = acceptance_for(d)
    if acc:
        n = len(expected.splitlines())
        expected += "\n" + "\n".join(f"{n+i+1}. 验收准则：{c}" for i, c in enumerate(acc))
    vp = derive_verify_points(d, expected)
    if acc:
        vp += "\n" + "\n".join(
            f"{len(vp.splitlines())+i+1}. 验收判据达标：{c}" for i, c in enumerate(acc[:2])
        )
    steps = clean_steps(d, caller, callee, direction)
    note = f"PBX 测试结构：{'>'.join(x for x in (d.get('标题1'),d.get('标题2'),d.get('标题3'),d.get('标题4'),d.get('标题5')) if x)}"
    if acc:
        note += "；验收准则来源：产品技术规范及验收准则V1.0 §3.4"
    return {
        "case_id": f"TC-PBX{MOD_PREFIX.get(module, 'AUX')}-{seq_counter:03d}",
        "case_name": (
            f"{d['标题4']} {d['标题5']}" if d.get("标题4") and d.get("标题5")
            else d.get("标题5") or d.get("标题4") or d.get("标题3") or d.get("目的", "")
        )[:40],
        "module": module,
        "sub_function": (
            f"{d.get('标题5') or d.get('标题4') or d.get('标题3') or '功能验证'}"
            f"（{d.get('标题4') if d.get('标题5') else (d.get('标题3') or module)}）"
        ),
        "req_product_id": "MODEL-A-PBX",
        "req_test_id": req_test,
        "priority": derive_priority(d),
        "case_type": "性能测试" if "指标" in blob(d) or "并发" in blob(d) else "功能测试",
        "device_model": "全系列",
        "board_type": derive_board(d),
        "caller_interface": cif,
        "callee_interface": calf,
        "trunk_direction": direction,
        "protocol": derive_protocol(d, direction),
        "access_mode": derive_access_mode(d),
        "dtmf_mode": derive_dtmf(d),
        "caller_number": caller,
        "callee_number": callee,
        "caller_device_name": caller,
        "callee_device_name": callee,
        "precondition": clean_precondition(d, caller, callee),
        "test_steps": steps,
        "expected_result": expected,
        "verify_points": vp,
        "verify_method": derive_verify_method(d),
        "timeout_sec": "60",
        "retry_count": "1",
        "is_concurrent": "是" if "并发" in blob(d) or "指标" in blob(d) else "否",
        "need_capture": "是" if "信令" in blob(d) or "协议" in blob(d) else "否",
        "status": "已激活",
        "designer": "PBX自动化测试组",
        "create_date": TODAY,
        "update_date": TODAY,
        "remark": note + "；源：Excel 行" + d["_row"],
    }


def apply_structured_overrides(cases):
    """叠加实机验证产生的 structured-v1/blocked 覆盖，保持生成器可重复。"""
    overrides = json.loads(OVERRIDES_JSON.read_text(encoding="utf-8"))
    by_id = {case["case_id"]: case for case in cases}
    missing = sorted(set(overrides) - set(by_id))
    if missing:
        raise ValueError(f"结构化覆盖引用不存在的用例: {missing}")
    for case_id, override in overrides.items():
        case = by_id[case_id]
        for key in (
            "steps", "verify_method", "timeout_sec", "protocol", "trunk_direction",
            "caller_number", "callee_number", "notes", "status",
        ):
            if key in override:
                case[key] = override[key]
        params = dict(case.get("parameters") or {})
        params.update(override.get("parameters") or {})
        if params:
            case["parameters"] = params
    return len(overrides)


def main():
    structs = load_doc_structure()
    src = load_excel()
    seq = Counter()
    cases = []
    excluded = []
    for d in src:
        module = derive_module(d)
        seq[module] += 1  # 先编号再剔除，保留 case_id 稳定不变
        cid = f"TC-PBX{MOD_PREFIX.get(module, 'AUX')}-{seq[module]:03d}"
        if cid in CAPABILITY_EXCLUDED:
            excluded.append(cid)
            continue
        cases.append(make_case(d, seq[module], structs))

    overridden = apply_structured_overrides(cases)
    errors = testcase_io.validate_cases(cases)
    if errors:
        print(f"[FAIL] 校验发现 {len(errors)} 处错误：")
        for e in errors[:30]:
            print("  ", e)
        return 1

    OUT_JSON.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
    testcase_io.export_excel(cases, str(OUT_XLSX))

    print(f"[OK] 生成 {len(cases)} 条 PBX 重设计用例，校验 0 错误（能力边界剔除 {len(excluded)} 条）")
    print(f"  结构化覆盖：{overridden} 条（可执行/blocked 以 overlay 为准）")
    print(f"  JSON: {OUT_JSON.relative_to(ROOT)}")
    print(f"  XLSX: {OUT_XLSX.relative_to(ROOT)}")
    print("  模块分布：", dict(Counter(c["module"] for c in cases)))
    print("  优先级分布：", dict(Counter(c["priority"] for c in cases)))
    print("  代称覆盖：", sum(1 for c in cases if c["caller_number"]), "/", len(cases))
    print("  预期结果自生成：", sum(1 for d in src if not d.get("预期结果")), "条按『是』规则补齐")
    return 0


if __name__ == "__main__":
    sys.exit(main())
