/**
 * case-spec-v2 用例：文本与场景参数的自动对账
 *
 * 场景用例的执行参数来自 spec.slots（编译成 compiled.steps），测试步骤文本只是源描述。
 * 为了让用户"改文本即可生效"，保存时按以下优先级自动对账：
 *   1) 用户在「场景参数」里显式改过的槽位优先，文本不覆盖；
 *   2) 否则，若测试步骤文本变化且能识别出通话时长，自动写入 talk_duration；
 *   3) 主叫/被叫号码同理：用户在表单改了号码且未显式改对应 actor 槽位时，自动同步 number/account。
 * 纯函数，便于 vitest 覆盖优先级与识别边界。
 */

export interface SpecReconcileInput {
  slots: Record<string, unknown>
  originalSlots: Record<string, unknown>
  testSteps: string
  originalTestSteps: string
  callerNumber: string
  calleeNumber: string
  originalCallerNumber: string
  originalCalleeNumber: string
}

export interface SpecReconcileResult {
  slots: Record<string, unknown>
  /** 自动同步说明，如 ["通话时长 5→30 秒"] */
  notes: string[]
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/** 从测试步骤里识别"通话 N 秒"（只认通话语境，避免把"等待 30 秒"误当通话时长） */
export function extractTalkDurationSeconds(text: string): number | null {
  const match = /通话[^0-9]{0,8}(\d{1,4})\s*秒/.exec(text || '')
  return match ? Number(match[1]) : null
}

/** 槽位是否被用户显式改过（与打开弹窗时的快照比较） */
function slotEdited(slots: Record<string, unknown>, original: Record<string, unknown>, name: string): boolean {
  return JSON.stringify(slots[name]) !== JSON.stringify(original[name])
}

export function reconcileSpecSlots(input: SpecReconcileInput): SpecReconcileResult {
  const slots = JSON.parse(JSON.stringify(input.slots)) as Record<string, unknown>
  const notes: string[] = []
  const textChanged = input.testSteps !== input.originalTestSteps

  // 1) 通话时长：文本变、槽位没被手改才自动同步
  if (
    typeof slots.talk_duration === 'number'
    && textChanged
    && !slotEdited(input.slots, input.originalSlots, 'talk_duration')
  ) {
    const parsed = extractTalkDurationSeconds(input.testSteps)
    if (parsed !== null && parsed !== slots.talk_duration) {
      notes.push(`通话时长 ${slots.talk_duration}→${parsed} 秒`)
      slots.talk_duration = parsed
    }
  }

  // 2) 主叫/被叫号码：表单号码变、actor 槽位没被手改才自动同步
  const syncActor = (name: 'caller' | 'callee', value: string, originalValue: string) => {
    if (!value || value === originalValue) return
    if (slotEdited(input.slots, input.originalSlots, name)) return
    const actor = slots[name]
    if (!isPlainObject(actor) || typeof actor.number !== 'string' || actor.number === value) return
    const label = name === 'caller' ? '主叫' : '被叫'
    notes.push(`${label}号码 ${actor.number}→${value}`)
    if (actor.account === actor.number) actor.account = value
    actor.number = value
  }
  syncActor('caller', input.callerNumber.trim(), input.originalCallerNumber.trim())
  syncActor('callee', input.calleeNumber.trim(), input.originalCalleeNumber.trim())

  return { slots, notes }
}
