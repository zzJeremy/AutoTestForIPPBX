import { describe, expect, it } from 'vitest'

import type { FlowIR, FlowNode } from '@/types/flow'
import {
  ACTION_META,
  PALETTE_GROUPS,
  applyChainOrder,
  applyConnection,
  assertNodeId,
  chainOrder,
  createNode,
  defaultDescription,
  defaultLayout,
  defaultParams,
  filterPaletteGroups,
  generateNodeId,
  insertNode,
  insertNodeAtRowIndex,
  isLegacyVerticalLayout,
  listRows,
  nearestPredecessorId,
  parseParamsText,
  removeNode,
  renderFlowText,
  reorderChainNode,
  requiredParams,
  undoSyncItem,
} from '@/utils/flow'

function node(id: string, patch: Partial<FlowNode> = {}): FlowNode {
  return { id, type: 'action', action: 'wait', params: { duration: 5 }, description: '等待5秒', ...patch }
}

function baseFlow(nodes: FlowNode[], edges: FlowIR['edges'] = []): FlowIR {
  return {
    format: 'flow-v1',
    version: 2,
    nodes: [
      { id: 'start', type: 'start', position: { x: 0, y: 120 } },
      ...nodes,
      { id: 'end', type: 'end', position: { x: 1000, y: 120 } },
    ],
    edges,
  }
}

/** 线性链：start→a→b→end */
function linearFlow(): FlowIR {
  return baseFlow(
    [node('a', { position: { x: 240, y: 120 } }), node('b', { position: { x: 480, y: 120 } })],
    [
      { id: 'e1', source: 'start', target: 'a' },
      { id: 'e2', source: 'a', target: 'b' },
      { id: 'e3', source: 'b', target: 'end' },
    ],
  )
}

const edgeKey = (edge: { source: string; target: string; sourceHandle?: string | null }) =>
  `${edge.source}->${edge.target}:${edge.sourceHandle ?? ''}`

describe('flow action metadata', () => {
  it('exposes only the P1 action whitelist and never capacity/sipp', () => {
    const actions = Object.keys(ACTION_META)
    expect(actions).not.toContain('capacity')
    expect(actions).not.toContain('sipp')
    expect(actions).toContain('register')
    expect(actions).toContain('feature_code')
    expect(actions).toContain('expect_status')
    const paletteActions = PALETTE_GROUPS.flatMap((group) => group.items)
      .filter((item) => item.kind === 'action')
      .map((item) => item.action)
    expect(paletteActions).toEqual(actions)
  })

  it('matches the backend required-parameter table', () => {
    expect(requiredParams('register')).toEqual(['extension'])
    expect(requiredParams('call')).toEqual(['callee'])
    expect(requiredParams('wait')).toEqual(['duration'])
    expect(requiredParams('dtmf')).toEqual(['digits'])
    expect(requiredParams('transfer')).toEqual(['target'])
    expect(requiredParams('forward')).toEqual(['target'])
    expect(requiredParams('ssh')).toEqual(['command'])
    expect(requiredParams('web_sub')).toEqual(['sub_action'])
    expect(requiredParams('expect_status')).toEqual(['expected_status'])
    expect(requiredParams('feature_code')).toEqual(['feature_code'])
    expect(requiredParams('verify')).toEqual([])
  })

  it('builds default params and descriptions for palette drops', () => {
    expect(defaultParams('wait')).toEqual({ duration: 5 })
    expect(defaultDescription('register', { extension: '489999' })).toBe('注册号码489999')
    expect(defaultDescription('wait', {})).toBe('等待5秒')
    expect(defaultDescription('call', { callee: '633001' })).toBe('呼叫633001')
    expect(defaultDescription('call', { callee: '633001', from_ua: '633000' })).toBe('主叫633000呼叫633001')
  })
})

describe('node id generation', () => {
  it('generates <action>_<n> ids that satisfy the backend id regex', () => {
    const flow = baseFlow([node('register_1')])
    const next = generateNodeId(flow, 'register')
    expect(next).toBe('register_2')
    expect(next).toMatch(/^[A-Za-z_][A-Za-z0-9_]{0,63}$/)
    expect(assertNodeId(next)).toBe(true)
    expect(assertNodeId('1bad')).toBe(false)
    expect(assertNodeId('bad-id')).toBe(false)
  })

  it('sanitizes action names that are not valid id stems', () => {
    const id = generateNodeId(baseFlow([]), 'expect-4xx')
    expect(id).toMatch(/^[A-Za-z_][A-Za-z0-9_]{0,63}$/)
    expect(id.startsWith('expect_4xx_')).toBe(true)
  })

  it('creates nodes with default params, descriptions and manual origin', () => {
    const flow = baseFlow([])
    const created = createNode(flow, { action: 'register' }, { x: 10, y: 20 })
    expect(created.id).toMatch(/^register_\d+$/)
    expect(created.type).toBe('action')
    expect(created.params).toEqual({})
    expect(created.description).toBe('注册')
    expect(created.source?.origin).toBe('manual')
    expect(created.position).toEqual({ x: 10, y: 20 })

    const assertion = createNode(flow, { nodeType: 'assertion' }, { x: 0, y: 0 })
    expect(assertion.assertion).toEqual({ type: 'cdr', required: true, expected: { min_duration: 25 } })
  })
})

describe('chain order and rebuilding', () => {
  it('returns the topological order with start first and end last', () => {
    expect(chainOrder(linearFlow())).toEqual(['start', 'a', 'b', 'end'])
  })

  it('degrades to declaration order instead of throwing on cycles', () => {
    const flow = baseFlow(
      [node('a'), node('b')],
      [
        { id: 'e1', source: 'a', target: 'b' },
        { id: 'e2', source: 'b', target: 'a' },
      ],
    )
    expect(chainOrder(flow)).toHaveLength(4)
    expect(chainOrder(flow)[0]).toBe('start')
    expect(chainOrder(flow)[3]).toBe('end')
  })

  it('rebuilds a single chain and adds the true/false edges for condition nodes', () => {
    const flow = baseFlow(
      [node('c1', { type: 'condition', expr: 'caller == 489999' }), node('a')],
      [
        { id: 'e1', source: 'start', target: 'c1' },
        { id: 'e2', source: 'c1', target: 'a', sourceHandle: 'true' },
        { id: 'e3', source: 'a', target: 'end' },
      ],
    )
    const rebuilt = applyChainOrder(flow, ['start', 'c1', 'a', 'end'])
    expect(rebuilt.edges.map(edgeKey).sort()).toEqual([
      'a->end:',
      'c1->a:true',
      'c1->end:false',
      'start->c1:',
    ])
  })

  it('inserts a node after the given predecessor and keeps the chain contiguous', () => {
    const flow = linearFlow()
    const created = node('c', { position: { x: 120, y: 320 } })
    const next = insertNode(flow, created, 'a')
    expect(chainOrder(next)).toEqual(['start', 'a', 'c', 'b', 'end'])
    expect(next.edges.map(edgeKey)).toEqual([
      'start->a:',
      'a->c:',
      'c->b:',
      'b->end:',
    ])
  })

  it('inserts at the tail when no predecessor is given', () => {
    const next = insertNode(linearFlow(), node('tail'))
    expect(chainOrder(next)).toEqual(['start', 'a', 'b', 'tail', 'end'])
  })

  it('removes a node and rewires predecessor -> successor', () => {
    const next = removeNode(linearFlow(), 'a')
    expect(next.nodes.map((item) => item.id)).toEqual(['start', 'b', 'end'])
    expect(next.edges.map(edgeKey)).toEqual(['start->b:', 'b->end:'])
    // start/end 不可删除
    const untouched = linearFlow()
    expect(removeNode(untouched, 'start')).toBe(untouched)
  })

  it('reorders nodes inside the chain while pinning start/end', () => {
    const next = reorderChainNode(linearFlow(), 'b', 0)
    expect(chainOrder(next)).toEqual(['start', 'b', 'a', 'end'])
    expect(next.edges.map(edgeKey)).toEqual(['start->b:', 'b->a:', 'a->end:'])
  })

  it('finds the nearest predecessor by x and lays nodes out horizontally', () => {
    const flow = linearFlow()
    expect(nearestPredecessorId(flow, 10)).toBe('start')
    expect(nearestPredecessorId(flow, 300)).toBe('a')
    const laidOut = defaultLayout(flow)
    expect(laidOut.nodes.find((item) => item.id === 'a')?.position).toEqual({ x: 300, y: 120 })
    expect(laidOut.nodes.find((item) => item.id === 'end')?.position).toEqual({ x: 660, y: 120 })
  })

  it('detects legacy vertical layouts and re-lays them horizontally', () => {
    const flow: FlowIR = {
      format: 'flow-v1',
      version: 2,
      nodes: [
        { id: 'start', type: 'start', position: { x: 120, y: 0 } },
        node('a', { position: { x: 120, y: 140 } }),
        node('b', { position: { x: 120, y: 280 } }),
        { id: 'end', type: 'end', position: { x: 120, y: 420 } },
      ],
      edges: [
        { id: 'e1', source: 'start', target: 'a' },
        { id: 'e2', source: 'a', target: 'b' },
        { id: 'e3', source: 'b', target: 'end' },
      ],
    }
    expect(isLegacyVerticalLayout(flow)).toBe(true)
    expect(isLegacyVerticalLayout(linearFlow())).toBe(false)
    const laidOut = defaultLayout(flow)
    const ys = new Set(laidOut.nodes.map((item) => item.position?.y))
    expect(ys.size).toBe(1)
  })
})

describe('manual connections', () => {
  it('replaces the old outgoing edge of a non-branch node', () => {
    const flow = linearFlow()
    const result = applyConnection(flow, { source: 'a', target: 'end' })
    expect(result.error).toBeUndefined()
    expect(result.flow.edges.map(edgeKey).sort()).toEqual(['a->end:', 'b->end:', 'start->a:'])
  })

  it('rejects connections that would create a cycle', () => {
    const result = applyConnection(linearFlow(), { source: 'b', target: 'a' })
    expect(result.error).toContain('环')
    expect(result.flow.edges.map(edgeKey)).toEqual(linearFlow().edges.map(edgeKey))
  })

  it('requires an explicit true/false handle for condition nodes', () => {
    const flow = baseFlow([node('c1', { type: 'condition' })])
    const missing = applyConnection(flow, { source: 'c1', target: 'end' })
    expect(missing.error).toContain('是 / 否')
    const accepted = applyConnection(flow, { source: 'c1', target: 'end', sourceHandle: 'false' })
    expect(accepted.error).toBeUndefined()
    expect(accepted.flow.edges.map(edgeKey)).toEqual(['c1->end:false'])
  })
})

describe('list view rows', () => {
  it('lists chain order without start/end and flags unresolved fields', () => {
    const rows = listRows(linearFlow())
    expect(rows.map((row) => row.id)).toEqual(['a', 'b'])
    expect(rows.map((row) => row.index)).toEqual([1, 2])
    expect(rows[0].actionLabel).toBe('等待')
    expect(rows[0].paramsText).toBe('duration=5')
    expect(rows[0].origin).toBe('未标注')
  })

  it('parses key=value params for inline editing', () => {
    expect(parseParamsText('extension=489999, timeout=30, flag=true')).toEqual({
      extension: 489999,
      timeout: 30,
      flag: true,
    })
    expect(parseParamsText('bad, callee=633001')).toEqual({ callee: 633001 })
  })
})

describe('NL sync item undo', () => {
  const before = linearFlow()
  const afterAdd = insertNode(before, node('new', { position: { x: 120, y: 200 } }), 'a')
  const afterModify: FlowIR = {
    ...before,
    nodes: before.nodes.map((item) => (item.id === 'a' ? { ...item, description: '等待10秒' } : item)),
  }

  it('removes an added node when undoing an added item', () => {
    const undone = undoSyncItem(afterAdd, {
      kind: 'added',
      node_id: 'new',
      description: '等待5秒',
    }, before)
    expect(undone.nodes.some((item) => item.id === 'new')).toBe(false)
    expect(chainOrder(undone)).toEqual(['start', 'a', 'b', 'end'])
  })

  it('restores previous wording when undoing a modified item', () => {
    const undone = undoSyncItem(afterModify, {
      kind: 'modified',
      node_id: 'a',
      description: '等待10秒',
      previous: '等待5秒',
    }, before)
    expect(undone.nodes.find((item) => item.id === 'a')?.description).toBe('等待5秒')
  })

  it('re-inserts a removed node at its previous chain position', () => {
    const removed = removeNode(before, 'a')
    const undone = undoSyncItem(removed, { kind: 'removed', node_id: 'a' }, before)
    expect(chainOrder(undone)).toEqual(['start', 'a', 'b', 'end'])
    expect(undone.nodes.find((item) => item.id === 'a')?.description).toBe('等待5秒')
  })
})


describe('renderFlowText（本地即时 NL 视图）', () => {
  it('renders numbered sentences in chain order', () => {
    const flow = baseFlow([
      { id: 'start', type: 'start' },
      node('a'),
      node('b', { action: 'call', params: { callee: '489995' }, description: '呼叫489995' }),
      { id: 'end', type: 'end' },
    ])
    expect(renderFlowText(flow)).toBe('1.等待5秒\n2.呼叫489995')
  })

  it('renders condition/assertion/loop canonical sentences and skips loop body duplicates', () => {
    const flow = baseFlow([
      { id: 'start', type: 'start' },
      { id: 'c1', type: 'condition', expr: 'device.device_type == "FXS"', scope: 'static', description: '' },
      { id: 'l1', type: 'loop', max_iterations: 3, body: ['a'], description: '' },
      node('a'),
      { id: 'x1', type: 'assertion', assertion: { type: 'cdr', required: false }, description: '话单存在' },
      { id: 'end', type: 'end' },
    ])
    const text = renderFlowText(flow)
    expect(text).toContain('如果 device.device_type == "FXS" 则执行后续分支')
    expect(text).toContain('重复 3 次')
    expect(text).toContain('断言[cdr][optional] 话单存在')
    // loop 体节点由「重复 N 次」承载，不再单独出句
    expect(text.match(/等待5秒/g) ?? []).toHaveLength(0)
  })
})

describe('insert at list row index', () => {
  it('inserts before the first row, between rows, and after the last row', () => {
    expect(chainOrder(insertNodeAtRowIndex(linearFlow(), node('x'), 0))).toEqual([
      'start',
      'x',
      'a',
      'b',
      'end',
    ])
    expect(chainOrder(insertNodeAtRowIndex(linearFlow(), node('y'), 1))).toEqual([
      'start',
      'a',
      'y',
      'b',
      'end',
    ])
    expect(chainOrder(insertNodeAtRowIndex(linearFlow(), node('z'), 2))).toEqual([
      'start',
      'a',
      'b',
      'z',
      'end',
    ])
  })

  it('clamps out-of-range indexes and handles an empty row list', () => {
    const empty = baseFlow([], [{ id: 'e1', source: 'start', target: 'end' }])
    expect(chainOrder(insertNodeAtRowIndex(empty, node('x'), 99))).toEqual([
      'start',
      'x',
      'end',
    ])
    expect(chainOrder(insertNodeAtRowIndex(linearFlow(), node('n'), -5))).toEqual([
      'start',
      'n',
      'a',
      'b',
      'end',
    ])
  })

  it('rebuilds edges in chain order after insertion', () => {
    const inserted = insertNodeAtRowIndex(linearFlow(), node('x'), 1)
    const keys = inserted.edges.map(edgeKey)
    expect(keys).toContain('start->a:')
    expect(keys).toContain('a->x:')
    expect(keys).toContain('x->b:')
    expect(keys).toContain('b->end:')
  })
})

describe('palette filtering', () => {
  it('matches Chinese labels, action names, and groups', () => {
    const register = filterPaletteGroups('注册').flatMap((group) => group.items).map((item) => item.action)
    expect(register).toContain('register')

    const web = filterPaletteGroups('web').flatMap((group) => group.items).map((item) => item.action)
    expect(web).toEqual(expect.arrayContaining(['web', 'web_sub']))

    const assertions = filterPaletteGroups('断言').flatMap((group) => group.items)
    expect(assertions.length).toBeGreaterThan(0)
  })

  it('returns all groups for a blank keyword and none for no match', () => {
    expect(filterPaletteGroups('')).toBe(PALETTE_GROUPS)
    expect(filterPaletteGroups('zzz-no-such-action')).toEqual([])
  })
})
