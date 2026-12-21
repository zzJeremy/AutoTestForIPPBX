import { describe, expect, it } from 'vitest'

import { extractTalkDurationSeconds, reconcileSpecSlots } from '@/utils/caseSpec'

const baseSlots = () => ({
  caller: { number: '633001', account: '633001' },
  callee: { number: '633002', account: '633002' },
  talk_duration: 5,
})

function run(overrides: Partial<Parameters<typeof reconcileSpecSlots>[0]> = {}) {
  const original = baseSlots()
  return reconcileSpecSlots({
    slots: baseSlots(),
    originalSlots: original,
    testSteps: '1. 主叫摘机；2. 被叫应答；3. 双方通话 5 秒；4. 挂机。',
    originalTestSteps: '1. 主叫摘机；2. 被叫应答；3. 双方通话 5 秒；4. 挂机。',
    callerNumber: '633001',
    calleeNumber: '633002',
    originalCallerNumber: '633001',
    originalCalleeNumber: '633002',
    ...overrides,
  })
}

describe('extractTalkDurationSeconds', () => {
  it('只识别通话语境里的时长', () => {
    expect(extractTalkDurationSeconds('4. 双方通话30秒；')).toBe(30)
    expect(extractTalkDurationSeconds('4. 双方通话 30 秒；')).toBe(30)
    expect(extractTalkDurationSeconds('等待30秒后再振铃')).toBeNull()
    expect(extractTalkDurationSeconds('通话时长 12 秒')).toBe(12)
    expect(extractTalkDurationSeconds('')).toBeNull()
  })
})

describe('reconcileSpecSlots', () => {
  it('文本改了且槽位未手改：自动同步通话时长', () => {
    const result = run({
      testSteps: '1. 主叫摘机；2. 被叫应答；3. 双方通话 30 秒；4. 挂机。',
    })
    expect(result.slots.talk_duration).toBe(30)
    expect(result.notes).toEqual(['通话时长 5→30 秒'])
  })

  it('用户在场景参数里显式改过：尊重手改，不被文本覆盖', () => {
    const slots = baseSlots()
    slots.talk_duration = 25
    const result = run({
      slots,
      testSteps: '1. 主叫摘机；2. 被叫应答；3. 双方通话 30 秒；4. 挂机。',
    })
    expect(result.slots.talk_duration).toBe(25)
    expect(result.notes).toEqual([])
  })

  it('文本没变：不自动同步', () => {
    const result = run()
    expect(result.slots.talk_duration).toBe(5)
    expect(result.notes).toEqual([])
  })

  it('文本改了但识别不到通话时长：保持原值', () => {
    const result = run({ testSteps: '1. 主叫摘机；2. 等待 30 秒后挂机。' })
    expect(result.slots.talk_duration).toBe(5)
    expect(result.notes).toEqual([])
  })

  it('表单号码改了且 actor 未手改：同步 number/account', () => {
    const result = run({ callerNumber: '633009' })
    expect(result.slots.caller).toEqual({ number: '633009', account: '633009' })
    expect(result.notes).toEqual(['主叫号码 633001→633009'])
  })

  it('actor 槽位手改过：号码不再被表单覆盖', () => {
    const slots = baseSlots()
    slots.caller = { number: '633777', account: '633777' }
    const result = run({ slots, callerNumber: '633009' })
    expect(result.slots.caller).toEqual({ number: '633777', account: '633777' })
    expect(result.notes).toEqual([])
  })
})
