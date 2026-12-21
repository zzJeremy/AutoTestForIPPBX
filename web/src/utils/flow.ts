/**
 * flow-v1 纯前端工具：动作元数据、id 生成、链式重建、插入/删除/连线、列表行、同步项撤销。
 *
 * 不依赖 Vue / DOM，可直接单测（web/unit/flow.spec.ts）。
 * 图结构算法与后端 app/services/flow_graph/model.py 保持同一口径：
 * - 拓扑序（同层按声明顺序），有环时降级为声明顺序，不抛错（UI 不能白屏）；
 * - 非分支流程是单链 start→…→end；
 * - condition 节点固定两条出边，sourceHandle 为 "true"/"false"。
 */

import { FLOW_NODE_ID_RE } from '@/types/flow'
import type {
  FlowEdge,
  FlowIR,
  FlowIssues,
  FlowIssue,
  FlowIssueLevel,
  FlowNode,
  FlowNodeType,
  FlowParamValue,
  FlowParams,
  FlowPosition,
  FlowSyncItem,
} from '@/types/flow'

export type ActionGroup = '呼叫' | '媒体' | 'Web-SSH' | '断言' | '流程'

export interface ActionParamSpec {
  key: string
  label: string
  required?: boolean
  hint?: string
  kind?: 'text' | 'number'
  placeholder?: string
  defaultValue?: FlowParamValue
}

export interface ActionMeta {
  action: string
  label: string
  group: ActionGroup
  params: ActionParamSpec[]
  /** 动作级提示（参数区顶部展示） */
  hint: string
}

/** 动作定义（紧凑表）：[action, 标签, 分组, 提示, 参数] */
type ActionDef = [string, string, ActionGroup, string, ActionParamSpec[]?]

const ACTION_DEFS: ActionDef[] = [
  ['register', '注册', '呼叫', '注册分机，参数 extension 为必填分机号（如 489999）。', [{ key: 'extension', label: '分机号', required: true, placeholder: '489999' }]],
  ['call', '呼叫', '呼叫', '发起呼叫，参数 callee 必填；from_ua 可选，指定主叫号码。', [{ key: 'callee', label: '被叫号码', required: true, placeholder: '633001' }, { key: 'from_ua', label: '主叫号码', placeholder: '633001' }]],
  ['answer', '应答', '呼叫', '被叫方应答；ua_id 可选，不填按当前通话。', [{ key: 'ua_id', label: 'UA/号码', placeholder: '633001' }]],
  ['hangup', '挂机', '呼叫', '挂断当前通话；ua_id 可选。', [{ key: 'ua_id', label: 'UA/号码', placeholder: '633001' }]],
  ['off_hook', '摘机', '呼叫', '摘机（对应 SIPp 起呼），from_ua 可选。', [{ key: 'from_ua', label: '主叫号码', placeholder: '633001' }]],
  ['hold', '保持通话', '呼叫', '通话保持（re-INVITE a=sendonly）。', [{ key: 'ua_id', label: 'UA/号码' }]],
  ['unhold', '取消保持', '呼叫', '恢复通话（re-INVITE a=sendrecv）。', [{ key: 'ua_id', label: 'UA/号码' }]],
  ['transfer', '转接', '呼叫', '转接到 target（盲转/询转按引擎默认）。', [{ key: 'target', label: '转接目标', required: true, placeholder: '633002' }]],
  ['forward', '前转', '呼叫', '设置无条件前转到 target。', [{ key: 'target', label: '前转目标', required: true, placeholder: '633003' }]],
  ['cancel_forward', '取消前转', '呼叫', '取消前转，target 可选。', [{ key: 'target', label: '前转目标' }]],
  ['feature_code', '功能码', '呼叫', '执行业务功能码，如 *72 前转、*73 取消。', [{ key: 'feature_code', label: '功能码', required: true, placeholder: '*72' }]],
  ['unregister', '注销', '呼叫', '注销分机；extension 可选，不填按当前 UA。', [{ key: 'extension', label: '分机号', placeholder: '489999' }]],
  ['disconnect', '断开线路', '呼叫', '断开当前通话/线路（等同挂机，语义上强调异常断开）。', [{ key: 'ua_id', label: 'UA/号码', placeholder: '633001' }]],
  ['register_forward', '注册前转', '呼叫', '在设备上注册无条件前转，target 必填。', [{ key: 'target', label: '前转目标', required: true, placeholder: '633003' }]],
  ['send_feature_code', '发送功能码', '呼叫', '发送补充业务功能码（DTMF），feature_code 必填。', [{ key: 'feature_code', label: '功能码', required: true, placeholder: '*57*633003#' }]],
  ['cancel', '取消呼叫', '呼叫', '主叫取消未接通的呼叫（CANCEL）。', [{ key: 'ua_id', label: 'UA/号码', placeholder: '633001' }]],
  ['analog_case', '模拟线路场景', '呼叫', '执行 FXS/FXO 环回台场景；scenario 必填（如 fxs_inbound_answer），port 默认 0。', [{ key: 'scenario', label: '环回场景', required: true, placeholder: 'fxs_inbound_answer', defaultValue: 'fxs_inbound_answer' }, { key: 'port', label: '端口', kind: 'number', placeholder: '0', defaultValue: 0 }, { key: 'ports', label: '并发端口(逗号分隔)', placeholder: '0,1,2' }, { key: 'talk_seconds', label: '通话秒数', kind: 'number', placeholder: '3', defaultValue: 3 }]],
  ['dtmf', '发送DTMF', '媒体', '发送 DTMF 数字串（0-9 * # A-D）。', [{ key: 'digits', label: '数字串', required: true, placeholder: '1234#' }]],
  ['wait', '等待', '媒体', '等待指定秒数（duration 必填，默认 5）。', [{ key: 'duration', label: '秒数', required: true, kind: 'number', placeholder: '5', defaultValue: 5 }]],
  ['web_sub', 'Web 操作', 'Web-SSH', '通过 Web 子操作配置/查询；sub_action 必填。', [{ key: 'sub_action', label: '子操作', required: true, placeholder: 'add_account' }, { key: 'page_name', label: '页面名称' }, { key: 'method', label: '方法', placeholder: 'POST' }]],
  ['ssh', 'SSH 命令', 'Web-SSH', '在设备上执行命令（只读优先）；command 必填。', [{ key: 'command', label: '命令', required: true, placeholder: 'fs_cli -x "sofia status"' }]],
  ['web', '打开网页', 'Web-SSH', '用 WebPage 打开指定 URL；url 不填按设备/全局 Web 地址兜底。', [{ key: 'url', label: '页面地址', placeholder: 'http://198.51.100.6/' }]],
  ['expect_timeout', '期望超时', '断言', '期望无应答超时；timeout 可选（秒）。', [{ key: 'timeout', label: '超时秒数', kind: 'number' }]],
  ['expect_4xx', '期望空号', '断言', '期望 4xx 失败响应（如 404）。', [{ key: 'expected_status', label: '状态码', placeholder: '404' }]],
  ['expect_busy', '期望遇忙', '断言', '期望遇忙（486）。', [{ key: 'expected_status', label: '状态码', placeholder: '486' }]],
  ['expect_status', '期望状态码', '断言', '期望指定 SIP 状态码；expected_status 必填。', [{ key: 'expected_status', label: '状态码', required: true, placeholder: '200' }]],
  ['verify', '人工验证', '断言', '人工确认项，无必填参数。'],
  ['alarm', '告警操作', '断言', '告警相关内置动作（当前为占位/透传，具体判定由断言节点承担）。'],
  ['restore', '恢复操作', '断言', '恢复/回滚相关内置动作（当前为占位/透传）。'],
]

/** 动作白名单（P1）：capacity / sipp 禁止入图，不在面板出现 */
export const ACTION_META: Record<string, ActionMeta> = Object.fromEntries(
  ACTION_DEFS.map(([action, label, group, hint, params]) => [
    action,
    { action, label, group, hint, params: params ?? [] },
  ]),
)

/** 面板分组（顺序即展示顺序） */
export const ACTION_GROUP_ORDER: ActionGroup[] = ['呼叫', '媒体', 'Web-SSH', '断言', '流程']

/** 断言节点可用判据类型（与后端 ASSERTION_TYPES 对齐） */
export const ASSERTION_TYPE_OPTIONS = [
  { label: 'sip_signal 信令', value: 'sip_signal' },
  { label: 'cdr 话单', value: 'cdr' },
  { label: 'rtp 媒体', value: 'rtp' },
  { label: 'phone_status 话机状态', value: 'phone_status' },
  { label: 'web 页面', value: 'web' },
  { label: 'ssh 命令输出', value: 'ssh' },
  { label: 'alarm 告警', value: 'alarm' },
  { label: 'device_config 设备配置', value: 'device_config' },
  { label: 'step_result 步骤结果', value: 'step_result' },
]

export const CONDITION_SCOPE_OPTIONS = [
  { label: 'static 静态分支', value: 'static' },
  { label: 'runtime 运行期条件（P1.3）', value: 'runtime' },
]

export const NODE_TYPE_LABEL: Record<FlowNodeType, string> = {
  start: '开始',
  end: '结束',
  action: '动作',
  condition: '条件',
  assertion: '断言',
  loop: '循环',
  note: '便签',
  unmapped: '未识别',
}

/** 调色板条目 */
export interface PaletteItem {
  key: string
  label: string
  group: ActionGroup
  /** action 动作项；node 结构项 */
  kind: 'action' | 'node'
  action?: string
  nodeType?: FlowNodeType
}

/** 调色板按分组组织的条目 */
export const PALETTE_GROUPS: Array<{ group: ActionGroup; items: PaletteItem[] }> = ACTION_GROUP_ORDER.map(
  (group) => ({
    group,
    items: [
      ...Object.values(ACTION_META)
        .filter((meta) => meta.group === group)
        .map<PaletteItem>((meta) => ({
          key: `action:${meta.action}`,
          label: meta.label,
          group,
          kind: 'action',
          action: meta.action,
        })),
      ...(group === '流程'
        ? ([
            { key: 'node:condition', label: '条件分支', group, kind: 'node', nodeType: 'condition' },
            { key: 'node:assertion', label: '断言', group, kind: 'node', nodeType: 'assertion' },
            { key: 'node:loop', label: '循环', group, kind: 'node', nodeType: 'loop' },
            { key: 'node:note', label: '便签', group, kind: 'node', nodeType: 'note' },
            { key: 'node:unmapped', label: '未识别句', group, kind: 'node', nodeType: 'unmapped' },
          ] as PaletteItem[])
        : []),
    ],
  }),
)

/** 按关键词过滤调色板分组；空关键词返回全部（只影响展示，不修改源数据） */
export function filterPaletteGroups(
  keyword: string,
): Array<{ group: ActionGroup; items: PaletteItem[] }> {
  const query = keyword.trim().toLowerCase()
  if (!query) return PALETTE_GROUPS
  return PALETTE_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) =>
      item.label.toLowerCase().includes(query) ||
      (item.action ?? '').toLowerCase().includes(query) ||
      item.group.toLowerCase().includes(query),
    ),
  })).filter((group) => group.items.length > 0)
}

/** 必填参数表（与后端 validate._REQUIRED_PARAMS 一致 + assertion.type） */
export const REQUIRED_PARAMS: Record<string, string[]> = {
  register: ['extension'],
  call: ['callee'],
  wait: ['duration'],
  dtmf: ['digits'],
  transfer: ['target'],
  forward: ['target'],
  ssh: ['command'],
  web_sub: ['sub_action'],
  expect_status: ['expected_status'],
  feature_code: ['feature_code'],
}

export function requiredParams(action: string | undefined | null): string[] {
  if (!action) return []
  return REQUIRED_PARAMS[action] ?? []
}

/** 动作默认参数 */
export function defaultParams(action: string): FlowParams {
  const params: FlowParams = {}
  for (const spec of ACTION_META[action]?.params ?? []) {
    if (spec.defaultValue !== undefined) params[spec.key] = spec.defaultValue
  }
  if (action === 'wait' && params.duration === undefined) params.duration = 5
  return params
}

/** 动作默认描述（中文，便于直接落库） */
export function defaultDescription(action: string, params: FlowParams = {}): string {
  const value = (key: string): string => {
    const raw = params[key]
    return raw === undefined || raw === null ? '' : String(raw)
  }
  switch (action) {
    case 'register':
      return value('extension') ? `注册号码${value('extension')}` : '注册'
    case 'call':
      if (!value('callee')) return '呼叫'
      return value('from_ua') ? `主叫${value('from_ua')}呼叫${value('callee')}` : `呼叫${value('callee')}`
    case 'answer':
      return value('ua_id') ? `${value('ua_id')}应答` : '应答'
    case 'hangup':
      return value('ua_id') ? `${value('ua_id')}挂机` : '挂机'
    case 'off_hook':
      return value('from_ua') ? `${value('from_ua')}摘机` : '摘机'
    case 'hold':
      return '保持通话'
    case 'unhold':
      return '取消保持'
    case 'dtmf':
      return value('digits') ? `发送DTMF ${value('digits')}` : '发送DTMF'
    case 'wait':
      return `等待${value('duration') || 5}秒`
    case 'transfer':
      return value('target') ? `转接至${value('target')}` : '转接'
    case 'forward':
      return value('target') ? `前转到${value('target')}` : '前转'
    case 'cancel_forward':
      return value('target') ? `取消前转到${value('target')}` : '取消前转'
    case 'feature_code':
      return value('feature_code') ? `执行功能码${value('feature_code')}` : '功能码'
    case 'send_feature_code':
      return value('feature_code') ? `发送功能码${value('feature_code')}` : '发送功能码'
    case 'register_forward':
      return value('target') ? `注册前转到${value('target')}` : '注册前转'
    case 'analog_case':
      return value('scenario')
        ? `模拟线路：${value('scenario')} 端口${value('port') || 0}`
        : '模拟线路场景'
    case 'web':
      return value('url') ? `打开页面${value('url')}` : '打开网页'
    case 'web_sub':
      return value('sub_action') ? `Web操作：${value('sub_action')}` : 'Web操作'
    case 'ssh':
      return value('command') ? `执行命令 ${value('command')}` : '执行SSH命令'
    case 'expect_timeout':
      return '期望超时无应答'
    case 'expect_4xx':
      return value('expected_status') ? `期望${value('expected_status')}` : '期望空号'
    case 'expect_busy':
      return '期望遇忙'
    case 'expect_status':
      return value('expected_status') ? `期望状态码${value('expected_status')}` : '期望状态码'
    case 'verify':
      return '人工验证'
    default:
      return ACTION_META[action]?.label ?? action
  }
}

/** 节点默认描述（非 action 节点） */
export function defaultNodeDescription(node: FlowNode): string {
  switch (node.type) {
    case 'start':
      return '开始'
    case 'end':
      return '结束'
    case 'condition':
      return node.expr ? `如果 ${node.expr} 则执行后续分支` : '条件分支'
    case 'assertion':
      return node.assertion?.type ? `断言：${node.assertion.type}` : '断言'
    case 'loop':
      return `循环执行（最多${node.max_iterations ?? 3}次）`
    case 'note':
      return node.text ?? '便签'
    case 'unmapped':
      return node.text ?? '未识别步骤'
    case 'action':
      return defaultDescription(node.action ?? '', node.params ?? {})
    default:
      return ''
  }
}

// ---------------------------------------------------------------------------
// id / 位置
// ---------------------------------------------------------------------------

const ID_MAX = 64

function sanitizeIdPart(raw: string): string {
  const cleaned = String(raw || 'node').replace(/[^A-Za-z0-9_]/g, '_')
  const prefixed = /^[A-Za-z_]/.test(cleaned) ? cleaned : `n_${cleaned}`
  return prefixed.slice(0, ID_MAX - 6) || 'node'
}

/** 节点 id 是否合法（与后端 _ID_RE 同规则） */
export function assertNodeId(id: string): boolean {
  return FLOW_NODE_ID_RE.test(String(id ?? ''))
}

/** 生成 `<action>_<n>` 形式且全局唯一的节点 id（匹配后端 _ID_RE） */
export function generateNodeId(flow: FlowIR | null | undefined, base: string): string {
  const stem = sanitizeIdPart(base)
  const used = new Set((flow?.nodes ?? []).map((node) => node.id))
  for (let index = 1; index < 10000; index += 1) {
    const candidate = `${stem}_${index}`
    if (!used.has(candidate)) return candidate
  }
  return `${stem}_${Date.now()}`
}

export function generateEdgeId(flow: FlowIR | null | undefined): string {
  const used = new Set((flow?.edges ?? []).map((edge) => edge.id))
  for (let index = 1; index < 100000; index += 1) {
    const candidate = `e${index}`
    if (!used.has(candidate)) return candidate
  }
  return `e${Date.now()}`
}

/** 链式默认位置：横向从左到右（index 越大越靠右） */
export function chainPosition(index: number): FlowPosition {
  return { x: 120 + index * 180, y: 120 }
}

/** 自动布局：按链序横向排列（condition 略下移，便于阅读分支） */
export function defaultLayout(flow: FlowIR): FlowIR {
  const order = chainOrder(flow)
  const nodeById = nodeMap(flow)
  const positions = new Map<string, FlowPosition>()
  order.forEach((id, index) => {
    const node = nodeById.get(id)
    const offset = node?.type === 'condition' ? 90 : 0
    positions.set(id, { x: 120 + index * 180, y: 120 + offset })
  })
  return {
    ...flow,
    nodes: flow.nodes.map((node) => ({ ...node, position: positions.get(node.id) ?? node.position })),
  }
}

/** 旧版纵向布局探测：所有节点同一列（最多 condition 偏移）且 y 递增。 */
export function isLegacyVerticalLayout(flow: FlowIR): boolean {
  const placed = flow.nodes.filter((node) => node.position)
  if (placed.length < 3) return false
  const xs = new Set(placed.map((node) => Math.round(Number(node.position?.x ?? 0))))
  if (xs.size > 2) return false
  const ys = placed.map((node) => Number(node.position?.y ?? 0))
  for (let index = 1; index < ys.length; index += 1) {
    if (ys[index] <= ys[index - 1]) return false
  }
  return true
}

// ---------------------------------------------------------------------------
// 基础工具
// ---------------------------------------------------------------------------

export function nodeMap(flow: FlowIR | null | undefined): Map<string, FlowNode> {
  return new Map((flow?.nodes ?? []).map((node) => [node.id, node]))
}

export function countNodes(flow: FlowIR | null | undefined): Record<'nodes' | 'actions' | 'assertions' | 'unmapped', number> {
  const nodes = flow?.nodes ?? []
  return {
    nodes: nodes.length,
    actions: nodes.filter((node) => node.type === 'action').length,
    assertions: nodes.filter((node) => node.type === 'assertion').length,
    unmapped: nodes.filter((node) => node.type === 'unmapped').length,
  }
}

export function emptyIssues(): FlowIssues {
  return { block: [], warn: [], suggest: [], total: 0, blocking: 0 }
}

export function issuesForNode(issues: FlowIssues | null | undefined, nodeId: string | null | undefined): FlowIssue[] {
  if (!nodeId || !issues) return []
  return [...issues.block, ...issues.warn, ...issues.suggest].filter((issue) => issue.node_id === nodeId)
}

export function issueLevelLabel(level: FlowIssueLevel): string {
  return level === 'block' ? '阻断' : level === 'warn' ? '警告' : '建议'
}

export function originLabel(node: FlowNode | null | undefined): string {
  const origin = node?.source?.origin
  if (origin === 'auto') return '自动补全'
  if (origin === 'nl') return 'NL 解析'
  if (origin === 'manual') return '人工创建'
  return '未标注'
}

export function formatConfidence(confidence: number | null | undefined): string {
  if (typeof confidence !== 'number' || !Number.isFinite(confidence)) return '—'
  return `${Math.round(Math.min(1, Math.max(0, confidence)) * 100)}%`
}

export function paramsText(params: FlowParams | null | undefined): string {
  const entries = Object.entries(params ?? {}).filter(([, value]) => value !== undefined && value !== null && value !== '')
  if (!entries.length) return '—'
  return entries.map(([key, value]) => `${key}=${String(value)}`).join(', ')
}

export function nodeDescription(node: FlowNode): string {
  const description = String(node.description ?? '').trim()
  if (description) return description
  if (node.type === 'note' || node.type === 'unmapped') return String(node.text ?? '').trim()
  return defaultNodeDescription(node)
}

// ---------------------------------------------------------------------------
// 图遍历
// ---------------------------------------------------------------------------

/** 拓扑序（同层按声明顺序）；有环时降级为声明顺序，start 置首 end 置尾 */
export function chainOrder(flow: FlowIR | null | undefined): string[] {
  const nodes = flow?.nodes ?? []
  if (!nodes.length) return []
  const declaration = new Map<string, number>(nodes.map((node, index) => [node.id, index]))
  const indegree = new Map<string, number>(nodes.map((node) => [node.id, 0]))
  const adjacency = new Map<string, string[]>(nodes.map((node) => [node.id, [] as string[]]))
  const seen = new Set<string>()

  for (const edge of flow?.edges ?? []) {
    if (!indegree.has(edge.source) || !indegree.has(edge.target)) continue
    const key = `${edge.source}\u0000${edge.target}`
    if (seen.has(key)) continue
    seen.add(key)
    adjacency.get(edge.source)?.push(edge.target)
    indegree.set(edge.target, (indegree.get(edge.target) ?? 0) + 1)
  }

  const sortByDeclaration = (ids: string[]) =>
    ids.sort((a, b) => (declaration.get(a) ?? 0) - (declaration.get(b) ?? 0))
  const ready = sortByDeclaration(nodes.filter((node) => indegree.get(node.id) === 0).map((node) => node.id))
  const order: string[] = []

  while (ready.length) {
    const current = ready.shift() as string
    order.push(current)
    for (const target of adjacency.get(current) ?? []) {
      const next = (indegree.get(target) ?? 0) - 1
      indegree.set(target, next)
      if (next === 0) ready.push(target)
    }
    sortByDeclaration(ready)
  }

  if (order.length !== nodes.length) {
    for (const node of nodes) if (!order.includes(node.id)) order.push(node.id)
  }

  const orderSet = new Set(order)
  const starts = order.filter((id) => nodeMap(flow).get(id)?.type === 'start')
  const ends = order.filter((id) => nodeMap(flow).get(id)?.type === 'end')
  const middles = order.filter((id) => !starts.includes(id) && !ends.includes(id))
  return [...starts, ...middles, ...ends].filter((id) => orderSet.has(id))
}

function reaches(edges: FlowEdge[], from: string, to: string): boolean {
  const adjacency = new Map<string, string[]>()
  for (const edge of edges) {
    const list = adjacency.get(edge.source) ?? []
    list.push(edge.target)
    adjacency.set(edge.source, list)
  }
  const stack = [from]
  const seen = new Set<string>()
  while (stack.length) {
    const current = stack.pop() as string
    if (current === to) return true
    if (seen.has(current)) continue
    seen.add(current)
    stack.push(...(adjacency.get(current) ?? []))
  }
  return false
}

// ---------------------------------------------------------------------------
// 链式重建
// ---------------------------------------------------------------------------

export interface RebuildChainOptions {
  /** 保留 condition 已有的 false 分支目标（默认 true） */
  preserveBranches?: boolean
}

/**
 * 按给定顺序重建单链边；condition 额外补 false 边。
 * 与后端编译口径一致：除 condition 外每个节点只有 1 条出边。
 */
export function rebuildChain(
  flow: FlowIR,
  order: string[],
  options: RebuildChainOptions = {},
): FlowEdge[] {
  const preserve = options.preserveBranches !== false
  const nodeById = nodeMap(flow)
  const ids = order.filter((id, index) => nodeById.has(id) && order.indexOf(id) === index)
  if (!ids.length) return []
  const endId = ids.find((id) => nodeById.get(id)?.type === 'end') ?? ids[ids.length - 1]
  const edges: FlowEdge[] = []
  let seq = 0
  const nextId = () => `e${(seq += 1)}`

  for (let index = 0; index < ids.length - 1; index += 1) {
    const source = ids[index]
    const target = ids[index + 1]
    const isCondition = nodeById.get(source)?.type === 'condition'
    edges.push({ id: nextId(), source, target, sourceHandle: isCondition ? 'true' : undefined })
  }

  for (let index = 0; index < ids.length; index += 1) {
    const id = ids[index]
    if (nodeById.get(id)?.type !== 'condition') continue
    let falseTarget: string | null | undefined
    if (preserve) {
      falseTarget = (flow.edges ?? []).find(
        (edge) => edge.source === id && edge.sourceHandle === 'false' && nodeById.has(edge.target),
      )?.target
    }
    if (!falseTarget) falseTarget = ids[index + 2] ?? endId
    if (!falseTarget || !nodeById.has(falseTarget) || falseTarget === id) falseTarget = endId
    edges.push({ id: nextId(), source: id, target: falseTarget, sourceHandle: 'false' })
  }

  return edges
}

/** 用新的链序替换边（结构编辑的统一出口） */
export function applyChainOrder(flow: FlowIR, order: string[]): FlowIR {
  return { ...flow, edges: rebuildChain(flow, order) }
}

/** 插入节点：afterId 为空时插到 end 之前；随后重建链 */
export function insertNode(flow: FlowIR, node: FlowNode, afterId?: string | null): FlowIR {
  if (flow.nodes.some((item) => item.id === node.id)) return flow
  const next: FlowIR = { ...flow, nodes: [...flow.nodes, node] }
  const order = chainOrder(next).filter((id) => id !== node.id)
  let index = Math.max(order.length - 1, 0)
  if (afterId) {
    const at = order.indexOf(afterId)
    if (at >= 0) index = at + 1
  }
  order.splice(index, 0, node.id)
  return applyChainOrder(next, order)
}

/**
 * 在列表行之间插入节点。
 * index=0 插到首行之前；index=i 插到第 i 行之后；index=rows.length 插到末行之后（end 之前）。
 */
export function insertNodeAtRowIndex(flow: FlowIR, node: FlowNode, index: number): FlowIR {
  const rows = listRows(flow)
  const clamped = Math.max(0, Math.min(rows.length, Math.trunc(index)))
  const afterId = clamped === 0 ? 'start' : rows[clamped - 1]?.id ?? 'start'
  return insertNode(flow, node, afterId)
}

/** 删除节点并重连前驱→后继；start/end 不可删除 */
export function removeNode(flow: FlowIR, nodeId: string): FlowIR {
  const node = nodeMap(flow).get(nodeId)
  if (!node || node.type === 'start' || node.type === 'end') return flow
  const nodes = flow.nodes.filter((item) => item.id !== nodeId)
  const edges = flow.edges.filter((edge) => edge.source !== nodeId && edge.target !== nodeId)
  const draft: FlowIR = { ...flow, nodes, edges }
  return applyChainOrder(draft, chainOrder(draft))
}

/** 将节点移动到链中的目标位置（middle 序号，0 起） */
export function reorderChainNode(flow: FlowIR, nodeId: string, targetIndex: number): FlowIR {
  const order = chainOrder(flow)
  const nodeById = nodeMap(flow)
  const middles = order.filter((id) => {
    const type = nodeById.get(id)?.type
    return type !== 'start' && type !== 'end'
  })
  const from = middles.indexOf(nodeId)
  if (from < 0) return flow
  const clamped = Math.max(0, Math.min(middles.length - 1, Math.trunc(targetIndex)))
  middles.splice(from, 1)
  middles.splice(clamped, 0, nodeId)
  const starts = order.filter((id) => nodeById.get(id)?.type === 'start')
  const ends = order.filter((id) => nodeById.get(id)?.type === 'end')
  return applyChainOrder(flow, [...starts, ...middles, ...ends])
}

/** 链中某节点的前驱 id（无则 undefined） */
export function predecessorId(flow: FlowIR, nodeId: string): string | undefined {
  const order = chainOrder(flow)
  const index = order.indexOf(nodeId)
  return index > 0 ? order[index - 1] : undefined
}

/** 拖拽落点最近的（左侧）节点，用于横向链插入 */
export function nearestPredecessorId(flow: FlowIR, x: number): string {
  const order = chainOrder(flow)
  const nodeById = nodeMap(flow)
  let best: string | undefined
  let bestX = Number.NEGATIVE_INFINITY
  for (const id of order) {
    const node = nodeById.get(id)
    if (!node || node.type === 'end') continue
    const nodeX = Number(node.position?.x ?? 0)
    if (nodeX <= x && nodeX >= bestX) {
      best = id
      bestX = nodeX
    }
  }
  return best ?? order[0] ?? 'start'
}

export interface FlowConnectionInput {
  source: string
  target: string
  sourceHandle?: string | null
}

/** 手工连线：单链语义（同源同端口旧边被替换），拒绝成环 */
export function applyConnection(
  flow: FlowIR,
  connection: FlowConnectionInput,
): { flow: FlowIR; error?: string } {
  const nodeById = nodeMap(flow)
  if (!nodeById.has(connection.source) || !nodeById.has(connection.target)) {
    return { flow, error: '连线端点不存在，请刷新后重试' }
  }
  if (connection.source === connection.target) {
    return { flow, error: '不能连接到节点自身' }
  }
  if (reaches(flow.edges, connection.target, connection.source)) {
    return { flow, error: '不能连接到上游节点（会形成环，P1 不支持有环流程）' }
  }
  const handle = connection.sourceHandle ?? ''
  const isCondition = nodeById.get(connection.source)?.type === 'condition'
  if (isCondition && handle !== 'true' && handle !== 'false') {
    return { flow, error: '条件节点请从「是 / 否」端口连线' }
  }
  const kept = flow.edges.filter((edge) => {
    if (edge.source !== connection.source) return true
    // 非条件节点只保留一条出边
    if (!isCondition) return false
    return (edge.sourceHandle ?? '') !== handle
  })
  const edge: FlowEdge = {
    id: generateEdgeId(flow),
    source: connection.source,
    target: connection.target,
    sourceHandle: handle || undefined,
  }
  return { flow: { ...flow, edges: [...kept, edge] } }
}

// ---------------------------------------------------------------------------
// 新建节点
// ---------------------------------------------------------------------------

export function createNode(
  flow: FlowIR,
  spec: { action?: string; nodeType?: FlowNodeType },
  position: FlowPosition,
): FlowNode {
  const type = spec.action ? 'action' : (spec.nodeType ?? 'note')
  const base = spec.action ?? type
  const id = generateNodeId(flow, base)
  const node: FlowNode = {
    id,
    type,
    position: { x: Math.round(position.x), y: Math.round(position.y) },
    source: { origin: 'manual', confidence: 1 },
  }
  if (type === 'action' && spec.action) {
    const params = defaultParams(spec.action)
    node.action = spec.action
    node.params = params
    node.description = defaultDescription(spec.action, params)
  } else if (type === 'condition') {
    node.expr = 'caller == ${caller_number}'
    node.scope = 'static'
    node.description = '如果 caller == ${caller_number} 则执行后续分支'
  } else if (type === 'assertion') {
    node.assertion = { type: 'cdr', required: true, expected: { min_duration: 25 } }
    node.description = '话单显示通话不少于25秒'
  } else if (type === 'loop') {
    node.max_iterations = 3
    node.body = []
    node.description = '循环执行（最多3次）'
  } else if (type === 'note') {
    node.text = '便签'
    node.description = '便签'
  } else if (type === 'unmapped') {
    node.text = '无法识别的一句'
    node.description = '无法识别的一句'
    node.suggestion = '请改写为可识别句式，或删除该节点'
  }
  return node
}

// ---------------------------------------------------------------------------
// 列表视图
// ---------------------------------------------------------------------------

export interface FlowListRow {
  key: string
  id: string
  index: number
  type: FlowNodeType
  description: string
  action: string
  actionLabel: string
  params: FlowParams
  paramsText: string
  origin: string
}

/** 列表行：链序（不含 start/end），序号从 1 开始 */
export function listRows(flow: FlowIR | null | undefined): FlowListRow[] {
  if (!flow) return []
  const nodeById = nodeMap(flow)
  return chainOrder(flow)
    .map((id) => nodeById.get(id))
    .filter((node): node is FlowNode => Boolean(node) && node!.type !== 'start' && node!.type !== 'end')
    .map((node, index) => ({
      key: node.id,
      id: node.id,
      index: index + 1,
      type: node.type,
      description: nodeDescription(node),
      action: node.type === 'action' ? node.action ?? '' : node.type,
      actionLabel:
        node.type === 'action'
          ? ACTION_META[node.action ?? '']?.label ?? node.action ?? '动作'
          : NODE_TYPE_LABEL[node.type] ?? node.type,
      params: node.params ?? {},
      paramsText: paramsText(node.params),
      origin: originLabel(node),
    }))
}

// ---------------------------------------------------------------------------
// NL 同步项撤销（客户端本地恢复）
// ---------------------------------------------------------------------------

/** 逐条撤销一条同步变更：modified 还原旧节点，added 删除，removed 复插 */
export function undoSyncItem(flow: FlowIR, item: FlowSyncItem, previousFlow: FlowIR): FlowIR {
  const previousNode = nodeMap(previousFlow).get(item.node_id)
  if (item.kind === 'added') {
    return removeNode(flow, item.node_id)
  }
  if (item.kind === 'removed') {
    if (!previousNode) return flow
    if (flow.nodes.some((node) => node.id === item.node_id)) return flow
    const before = predecessorId(previousFlow, item.node_id)
    return insertNode(flow, { ...previousNode }, before ?? 'start')
  }
  if (!previousNode) return flow
  const current = nodeMap(flow).get(item.node_id)
  const nodes = flow.nodes.map((node) =>
    node.id === item.node_id
      ? { ...previousNode, position: current?.position ?? previousNode.position }
      : node,
  )
  return { ...flow, nodes }
}

/** 同步项的中文说明 */
/**
 * 本地渲染编号文本（与后端 render_text 同口径的展示版）。
 *
 * 后端保存时仍会重算并覆盖（C3），这里只解决"图/列表编辑后 NL 视图即时同步"；
 * 句子优先用节点 description（措辞保留），条件/断言/循环用规范句式，
 * 未映射句子原样输出，loop 体节点由 loop 节点承载不重复出句。
 */
export function renderFlowText(flow: FlowIR | null | undefined): string {
  if (!flow) return ''
  const nodes = nodeMap(flow)
  const loopBody = new Set<string>()
  for (const node of flow.nodes) {
    if (node.type === 'loop') for (const id of node.body ?? []) loopBody.add(String(id))
  }
  const lines: string[] = []
  for (const id of chainOrder(flow)) {
    const node = nodes.get(id)
    if (!node || loopBody.has(id)) continue
    if (!['action', 'condition', 'assertion', 'loop', 'unmapped'].includes(node.type)) continue
    let sentence = ''
    if (node.type === 'condition') {
      const suffix = node.scope === 'runtime' ? '按运行期条件执行' : '执行后续分支'
      sentence = `如果 ${String(node.expr ?? '').trim()} 则${suffix}`
    } else if (node.type === 'assertion') {
      const level = node.assertion?.required === false ? 'optional' : 'required'
      sentence = `断言[${node.assertion?.type ?? ''}][${level}] ${node.description ?? ''}`.trim()
    } else if (node.type === 'loop') {
      sentence = `重复 ${Number(node.max_iterations ?? 1)} 次`
    } else if (node.type === 'unmapped') {
      sentence = String(node.text ?? node.description ?? '').trim()
    } else {
      sentence = String(node.description ?? '').trim() || defaultDescription(String(node.action ?? ''), node.params ?? {})
    }
    if (sentence) lines.push(`${lines.length + 1}.${sentence}`)
  }
  return lines.join('\n')
}

export function syncItemLabel(item: FlowSyncItem): string {
  const kind = item.kind === 'added' ? '新增' : item.kind === 'modified' ? '修改' : '删除'
  return `${kind} ${item.node_id}`
}

/** 同步项展示文本（修改项带旧描述） */
export function syncItemText(item: FlowSyncItem): string {
  const current = item.description ? item.description : item.node_id
  if (item.kind === 'modified' && item.previous) {
    return `${item.previous} → ${current}`
  }
  return current
}

/** 把参数值规整为后端可接收的标量 */
export function normalizeParamValue(raw: string): FlowParamValue {
  const text = raw.trim()
  if (text === '') return ''
  if (text === 'true') return true
  if (text === 'false') return false
  if (/^-?\d+(\.\d+)?$/.test(text) && !/^0\d/.test(text)) return Number(text)
  return text
}

/** 从 k=v 文本解析参数（列表视图批量编辑用） */
export function parseParamsText(raw: string): FlowParams {
  const params: FlowParams = {}
  for (const chunk of String(raw || '').split(/[,;\n]/)) {
    const text = chunk.trim()
    if (!text) continue
    const at = text.indexOf('=')
    if (at <= 0) continue
    params[text.slice(0, at).trim()] = normalizeParamValue(text.slice(at + 1))
  }
  return params
}

/** 执行回放状态 → 颜色 */
export function stepStatusColor(status: string | undefined | null): string {
  switch (status) {
    case 'passed':
    case 'success':
      return '#18a058'
    case 'failed':
    case 'error':
      return '#d03050'
    case 'skipped':
      return '#f0a020'
    case 'not_run':
    case 'running':
      return '#909399'
    default:
      return '#d9d9d9'
  }
}

/** 执行回放状态 → 中文 */
export function stepStatusLabel(status: string | undefined | null): string {
  switch (status) {
    case 'passed':
      return '通过'
    case 'failed':
      return '失败'
    case 'skipped':
      return '跳过'
    case 'running':
      return '执行中'
    case 'not_run':
      return '未执行'
    default:
      return '未执行'
  }
}
