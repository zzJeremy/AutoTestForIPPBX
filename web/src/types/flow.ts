/**
 * flow-v1 IR 类型定义（与后端 app/services/flow_graph 对齐）
 *
 * 设计：docs/design/flowchart-steps-design.md §7.1
 * - IR 是唯一事实源，图/列表/NL 三视图都读写同一份 IR；
 * - position 只是视图状态，不参与 ir_digest；
 * - 节点 id 必须匹配 /^[A-Za-z_][A-Za-z0-9_]{0,63}$/。
 */

/** 节点 id 约束（与后端 model._ID_RE 一致） */
export const FLOW_NODE_ID_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/

export type FlowNodeType =
  | 'start'
  | 'end'
  | 'action'
  | 'condition'
  | 'assertion'
  | 'loop'
  | 'note'
  | 'unmapped'

export type FlowParamValue = string | number | boolean | null

/** 动作节点参数（保留未知键，便于服务端扩展字段往返） */
export type FlowParams = Record<string, FlowParamValue>

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }

export interface FlowPosition {
  x: number
  y: number
}

/** 节点来源标记：auto=规则补全，nl=自然语言解析，manual=人工新建 */
export interface FlowNodeSource {
  origin: 'auto' | 'nl' | 'manual' | string
  confidence?: number | null
  rule?: string | null
}

export interface FlowAssertion {
  type: string
  required: boolean
  expected?: JsonValue
}

export interface FlowNode {
  id: string
  type: FlowNodeType
  /** action 节点：白名单动作 */
  action?: string
  params?: FlowParams
  /** 可执行节点必填 */
  description?: string
  source?: FlowNodeSource
  position?: Partial<FlowPosition>
  /** condition 节点 */
  expr?: string
  scope?: string
  /** assertion 节点 */
  assertion?: FlowAssertion
  /** note / unmapped 节点 */
  text?: string
  suggestion?: string
  /** loop 节点 */
  max_iterations?: number
  body?: string[]
  /** 重复次数（call/dtmf 等） */
  times?: number
  interval?: number
  capture?: Record<string, unknown>
}

export interface FlowEdge {
  id: string
  source: string
  target: string
  /** condition 节点出边必须标 true / false */
  sourceHandle?: string | null
  targetHandle?: string | null
  label?: string | null
}

export interface FlowImportedSnapshot {
  imported_from?: string
  text?: string
  [key: string]: unknown
}

export interface FlowIgnoredSentence {
  text: string
  reason?: string
}

/** 从场景模板派生 flow-v1 时的来源标记 */
export interface FlowDerivedFrom {
  format?: string
  scenario_id?: string | null
  scenario_version?: number | null
  template_digest?: string | null
  derived_at?: string
}

export interface FlowIR {
  format: 'flow-v1'
  version: number
  nodes: FlowNode[]
  edges: FlowEdge[]
  snapshot?: FlowImportedSnapshot
  ignored_sentences?: FlowIgnoredSentence[]
  source?: FlowNodeSource
  compiled?: Record<string, unknown>
  review_log?: Record<string, unknown>[]
  /** true = case-spec-v2 只读派生图（结构不可改） */
  read_only?: boolean
  /** 从场景模板派生时记录来源（scenario_id 列保留作溯源） */
  derived_from?: FlowDerivedFrom
  history?: Record<string, unknown>[]
  /** 后端可选返回的内容摘要（乐观锁用），契约未强制 */
  digest?: string
}

export type FlowIssueLevel = 'block' | 'warn' | 'suggest'

export interface FlowIssue {
  rule: string
  level: FlowIssueLevel
  message: string
  node_id?: string | null
  fix?: string | null
  suggestion?: string | null
}

export interface FlowIssues {
  block: FlowIssue[]
  warn: FlowIssue[]
  suggest: FlowIssue[]
  total: number
  blocking: number
}

/** 规则建议（apply-rules / GET flow 的 rules 字段） */
export interface FlowRuleSuggestion {
  rule: string
  level: string
  message: string
  node_id?: string | null
  fix?: string | null
  suggestion?: Record<string, unknown> | string | null
}

export interface FlowStats {
  nodes: number
  actions: number
  assertions: number
  unmapped: number
  conditions?: number
}

export interface FlowGetData {
  flow: FlowIR
  text: string
  issues: FlowIssues
  rules: FlowRuleSuggestion[]
  stats: FlowStats
  spec_review_status: string
  status: string
  case_id: string
  /** 用例此前没有 flow（骨架/导入预览），保存后才进入评审 */
  flow_created?: boolean
  /** case-spec-v2 派生图：只读 */
  read_only?: boolean
  digest?: string
}

export interface FlowDeriveData extends FlowGetData {
  /** 本次调用完成了 case-spec-v2 → flow-v1 的派生 */
  derived: boolean
  /** 来源模板/版本/摘要（scenario_id 列仍保留作溯源） */
  derived_from?: FlowDerivedFrom
}

export interface FlowSaveData {
  flow: FlowIR
  text: string
  issues: FlowIssues
  saved: boolean
  read_only?: boolean
  spec_review_status?: string
  status?: string
  digest?: string
}

export interface FlowValidateData {
  issues: FlowIssues
  stats?: FlowStats
  /** 后端目前同时回传重编译后的 flow/text */
  flow?: FlowIR
  text?: string
  read_only?: boolean
}

export interface FlowPreviewData {
  steps: Array<Record<string, unknown>>
  warnings: Array<string | Record<string, unknown>>
  errors: string[]
  text?: string
}

export type FlowSyncItemKind = 'added' | 'modified' | 'removed'

/** NL 增量同步的逐条变更（可逐条撤销） */
export interface FlowSyncItem {
  kind: FlowSyncItemKind
  node_id: string
  description?: string
  action?: string
  previous?: string | null
  confidence?: number | null
  [key: string]: unknown
}

export interface FlowSyncSummary {
  added: number
  modified: number
  removed: number
}

export interface FlowSyncData {
  flow: FlowIR
  text: string
  items: FlowSyncItem[]
  summary: FlowSyncSummary
  errors: string[]
  issues?: FlowIssues
  read_only?: boolean
  digest?: string
  saved?: boolean
}

export interface FlowRevertData {
  flow: FlowIR
  text: string
  issues: FlowIssues
  stats?: FlowStats
  read_only?: boolean
  spec_review_status?: string
  status?: string
  digest?: string
}

export interface FlowReviewData {
  flow: FlowIR
  spec_review_status: string
  status: string
  read_only?: boolean
}

export interface FlowRenderData {
  text: string
}

export interface FlowApplyRulesData {
  flow: FlowIR
  /** 后端 apply-rules 直接回 flow_payload，applied 可能缺省 */
  applied?: Array<{ rule: string; node_id?: string | null; [key: string]: unknown }>
  issues?: FlowIssues
  text?: string
  errors?: string[]
  read_only?: boolean
}

export type FlowStepStatus = 'passed' | 'failed' | 'skipped' | 'not_run' | string

export interface FlowResultStep {
  step_name: string
  node_id: string | null
  status: FlowStepStatus
  duration?: number | null
  error_message?: string | null
  description?: string | null
}

export interface FlowResultsData {
  execution_id: number | null
  steps: FlowResultStep[]
}
