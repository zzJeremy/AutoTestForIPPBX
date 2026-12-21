"""PBX 日志场景检索规则目录（基于 2026-11-29 全量开关真机探索）。

规则是**搜索模板**，不是自动判定结论；同一通呼叫仍需结合 UUID/call_id/时间窗
和场景预期判断。正则使用 PostgreSQL ``~`` 语法（与 Python re 大体兼容）。
"""

from __future__ import annotations

from typing import Any

__all__ = ["SCENARIO_RULES", "get_rule", "list_rules"]

_FIELDS = ("id", "name", "category", "boards", "modules", "regex", "description")

_ROWS: list[tuple[Any, ...]] = [
    ('sip.invite', 'SIP 入局/出局 INVITE', 'normal', ['csu'], ['SCM', 'CRM'], 'scm_(?:local|remote)_invite|SIP/2\\.0 INVITE', '呼叫建立起点；同时记录 caller/callee/UUID/call_id。'),
    ('sip.progress', 'SIP 180/183 振铃/进展', 'normal', ['csu'], ['SCM'], 'scm_local_respond.*code #(?:180|183)|status_code #(?:180|183)', '被叫振铃或早期媒体进展。'),
    ('sip.success', 'SIP 200 OK', 'normal', ['csu'], ['SCM'], 'scm_local_respond.*code #200|status_code #200|SIP/2\\.0 200', '成功应答证据。'),
    ('sip.auth', 'SIP 401/407 鉴权挑战', 'signal', ['csu'], ['SCM'], '(?:SIP/2\\.0 |status_code #)(?:401|407)|Proxy Authentication Required', '401/407 可能是正常鉴权重试；需看后续是否 200。'),
    ('sip.failure_4xx', 'SIP 4xx 失败响应', 'fault_signal', ['csu'], ['SCM'], 'scm_local_respond.*code #4\\d\\d|status_code #4\\d\\d|SIP/2\\.0 4\\d\\d', '404/486/487 等呼叫失败/释放证据。'),
    ('sip.failure_5xx', 'SIP 5xx 失败响应', 'fault_signal', ['csu'], ['SCM'], 'scm_local_respond.*code #5\\d\\d|status_code #5\\d\\d|SIP/2\\.0 5\\d\\d', '503 常见于电路/媒体/资源不可用。'),
    ('sip.teardown', 'SIP BYE/CANCEL/拆线', 'normal', ['csu'], ['SCM'], 'local (?:send|recv) bye|local recv CANCEL|on_call_state_disconnect', '呼叫终局；结合 status_code/cause 区分正常/异常。'),
    ('pri.setup', 'PRI SETUP', 'signal', ['csu', 'teu'], ['DSS1_FSM', 'PRI_IFC'], 'pri\\([^\\n]*receive setup|DSS1_FSM[^\\n]*send setup', 'Q.931 建立；带 E1/channel/cr/UUID。'),
    ('pri.alerting', 'PRI ALERTING', 'signal', ['csu'], ['DSS1_FSM', 'SCM'], 'DSS1_FSM[^\\n]*PRI ALERTING', 'PRI 被叫振铃。'),
    ('pri.release', 'PRI 释放完成', 'signal', ['csu', 'teu'], ['DSS1_FSM', 'PRI_IFC'], 'receive release complete\\(cause:\\d+\\)|send release\\(cause:\\d+\\)', 'cause 16/31 为正常释放；其他 cause 需结合场景。'),
    ('isup.iam', 'ISUP IAM', 'signal', ['csu'], ['SS7_IFC', 'SS7_FSM'], 'SS7_IFC (?:send|receive) isup iam', 'ISUP 初始地址消息；含 CIC/UUID/caller/callee。'),
    ('isup.acm', 'ISUP ACM', 'signal', ['csu'], ['SS7_IFC', 'SS7_FSM'], 'SS7_IFC (?:send|receive) isup acm', '地址全/振铃。'),
    ('isup.release', 'ISUP REL/RLC', 'signal', ['csu'], ['SS7_IFC', 'SS7_FSM'], 'SS7_IFC (?:send|receive) isup (?:rel|rlc)', 'ISUP 释放；cause 常在 SS7_FSM 状态行。'),
    ('isup.call_free', 'ISUP 呼叫销毁', 'signal', ['csu'], ['SS7_FSM'], 'isup_call_free', 'ISUP 最硬终局标记。'),
    ('tup.iai', 'TUP IAI', 'signal', ['csu'], ['SS7_IFC', 'SS7_FSM'], 'SS7_IFC send tup iai', 'TUP 带地址初始消息（含 caller/callee）。'),
    ('tup.release', 'TUP CLF/RLG/销毁', 'signal', ['csu'], ['SS7_IFC', 'SS7_FSM'], 'SS7_IFC (?:send|receive) tup (?:clf|rlg)|tup_call_free', 'TUP 释放/终局。'),
    ('no1.flow', 'NO.1 随路信令流程', 'signal', ['csu'], ['SS1_FSM', 'DL_FSM'], 'ss1_fsm|app_slm_|app_dcm_|open_channel|close_channel', 'NO.1/MFC R2 线路占用、互控、释放；接续慢，逐位 MFC 约 7s，183 常在拨完后 7~8s，摘机/应答需再等 5~10s，验证窗口建议 20~30s。'),
    ('circuit.alloc_fail', 'SS7 电路分配失败', 'fault_circuit', ['csu'], ['CMM', 'SS7_FSM', 'SS7_IFC'], 'app_cmm_ss7_alloc_cic[^\\n]*idle_cic:0|CIC RES[^\\n]*result:0', '实测空闲 CIC=0 / cic=7168 / result=0，随后 SIP 503 cause34。'),
    ('media.dsp_alloc_fail', 'DSP 媒体资源分配失败', 'fault_media', ['csu', 'teu', 'siu', 'miu'], ['DSP', 'SS7_FSM', 'SLIC_FSM'], 'DSP RES[^\\n]*result:0|app_dcm_[^\\n]*(?:fail|error)|resource[^\\n]*(?:exhaust|full)', '实测 result:0, codec:0, rtp_port:39996；高并发/无资源时出现。'),
    ('media.channel', '媒体通道打开/关闭', 'media', ['teu', 'siu', 'miu', 'csu'], ['DSP'], 'app_dcm_cmd_(?:open|close)_channel', '接口板媒体通道分配；用 Line/PcmTs 与 CSU UUID 聚合。'),
    ('fxs.hook', 'FXS/FXO 摘挂机/按键', 'user_line', ['siu', 'miu', 'teu', 'csu'], ['SLM', 'SLIC_FSM'], 'app_slm_(?:offhook|onhook|key|start_ringing|stop_ringing)', '用户线实际事件由 SLM 打印。'),
    ('fxs.slic', 'SLIC 状态机迁移', 'user_line', ['siu', 'miu', 'teu', 'csu'], ['SLIC_FSM'], 'SLIC_FSM\\[\\d+\\][^\\n]*S\\d+=>S\\d+', '用户线状态机；跨板按 Line + 时间窗聚合。'),
    ('number.multi_digit', 'E1 多号/长号码', 'number', ['csu'], ['SS7_FSM', 'DSS1_FSM', 'PRI_IFC', 'SS7_IFC'], '(?:callee_num|callee|called_num)[^\\n]{0,20}\\d{7,}', '对比原始拨号与归一化被叫；用于丢号/多号分析。'),
    ('signal.incompatible', '信令消息不兼容/流程异常', 'fault_signal', ['csu'], ['SCM', 'DSS1_FSM', 'SS7_FSM'], 'Bad To Header|NORMAL_TEMPORARY_FAILURE|code #503[^\\n]*param:34|cause:(?!16\\\\b|31\\\\b)\\\\d+', '实测 G729→503、200 后 400 Bad To Header、cause34。'),
    ('crossboard.line', '跨板 Line/PcmTs 关联', 'correlation', ['csu', 'teu', 'siu', 'miu'], ['DSP', 'SS7_FSM', 'DSS1_FSM', 'SLIC_FSM'], '(?:Line|PcmTs)\\[\\s*\\d+\\s*\\]', '提取 Line[N]，与 CSU UUID/call_id 在 ±3s 内聚合。'),
]

SCENARIO_RULES: list[dict[str, Any]] = [dict(zip(_FIELDS, row)) for row in _ROWS]


def list_rules() -> list[dict[str, Any]]:
    """返回规则目录副本，避免调用方修改全局常量。"""
    return [dict(rule) for rule in SCENARIO_RULES]


def get_rule(rule_id: str) -> dict[str, Any] | None:
    for rule in SCENARIO_RULES:
        if rule.get("id") == rule_id:
            return dict(rule)
    return None
