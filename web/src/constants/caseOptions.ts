/**
 * 测试用例下拉选项 — 与后端枚举对齐
 * 静态 fallback，优先使用 /api/case/dropdowns 动态加载
 */

/** 绝大多数选项 label === value，用列表收敛重复对象 */
const opts = (...values: string[]) => values.map((value) => ({ label: value, value }))

export const moduleOptions = opts(
  '基本呼叫', '补充业务', '中继对接', '路由呼叫', '号码变换', '设备管理',
  '告警验证', '安全配置', '自动总机', '系统工具', '结果报告', '辅助功能', '增值功能',
)

export const priorityOptions = [
  { label: 'P0 - 紧急', value: 'P0' },
  { label: 'P1 - 高', value: 'P1' },
  { label: 'P2 - 中', value: 'P2' },
  { label: 'P3 - 低', value: 'P3' },
]

export const caseTypeOptions = opts(
  '功能测试', '性能测试', '可靠性测试', '异常测试', '回归测试', '兼容性测试',
)

export const deviceModelOptions = opts(
  'IPPBX100', 'IPPBX200', 'IPPBX600', 'IPPBX1200',
  'IPPBX-2U统一网关', 'IPPBX-3U统一网关', 'IPPBX-4U统一网关', '全系列', '其他',
)

export const boardTypeOptions = opts('CSU', 'TEU', 'SIU', 'MIU', 'DTU', '多板')

export const interfaceTypeOptions = opts(
  'FXS模拟用户', 'IP用户(SIP)', 'FXO环路中继', 'E1数字中继', 'SIP中继', '无',
)

export const trunkDirectionOptions = opts('本局', '出局', '入局', '汇接', '无')

export const protocolOptions = opts(
  'SIP', 'SS7(ISUP/TUP)', 'PRI(DSS1)', '中国1号', 'RTP', 'DTMF', '多协议', '不适用',
)

export const accessModeOptions = opts(
  'SIP终端注册', 'SIP中继对接', '带外管理(SSH)', '带外管理(Web)', '混合',
)

export const dtmfModeOptions = opts('带内', 'RFC2833', 'SIP INFO', '不适用')

export const yesNoOptions = opts('是', '否')

// 已废弃用例已备份并从用例管理模块隐藏，不在状态筛选中提供
export const caseStatusOptions = opts('草稿', '评审中', '已激活')

export const verifyMethodOptions = opts(
  'SIP信令', 'CDR话单', 'SSH命令', 'Web网管', 'RTP媒体',
  '话机状态', '告警日志', '设备配置', 'PBX日志', '模拟线路',
)

// 状态颜色映射
export const statusColorMap: Record<string, string> = {
  '草稿': 'default',
  '评审中': 'info',
  '已激活': 'success',
  '已废弃': 'error',
}

// 优先级颜色映射
export const priorityColorMap: Record<string, string> = {
  'P0': 'error',
  'P1': 'warning',
  'P2': 'info',
  'P3': 'default',
}
