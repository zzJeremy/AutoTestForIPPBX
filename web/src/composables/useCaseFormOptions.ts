/**
 * 用例表单下拉选项（静态 fallback + /case/dropdowns 动态覆盖）
 *
 * 用例列表页与方案页的用例编辑弹窗共用，保证选项来源一致。
 */

import { reactive } from 'vue'
import { caseApi } from '@/api/case'
import type { DropdownGroups } from '@/types/case'
import {
  moduleOptions, priorityOptions, caseTypeOptions, deviceModelOptions,
  boardTypeOptions, interfaceTypeOptions, trunkDirectionOptions,
  protocolOptions, accessModeOptions, dtmfModeOptions,
  yesNoOptions, caseStatusOptions, verifyMethodOptions,
} from '@/constants/caseOptions'

/** 与后端枚举对齐的静态选项 */
export const staticCaseDropdowns: DropdownGroups = {
  module: moduleOptions,
  priority: priorityOptions,
  case_type: caseTypeOptions,
  device_model: deviceModelOptions,
  board_type: boardTypeOptions,
  caller_interface: interfaceTypeOptions,
  callee_interface: interfaceTypeOptions,
  trunk_direction: trunkDirectionOptions,
  protocol: protocolOptions,
  access_mode: accessModeOptions,
  dtmf_mode: dtmfModeOptions,
  is_concurrent: yesNoOptions,
  need_capture: yesNoOptions,
  status: caseStatusOptions,
  verify_method: verifyMethodOptions,
}

/** 后端部分分组键与前端字段名不同，加载后按别名落位 */
const DROPDOWN_ALIAS_MAP: Record<string, Array<keyof DropdownGroups>> = {
  interface: ['caller_interface', 'callee_interface'],
  yesno: ['is_concurrent', 'need_capture'],
}

export function useCaseFormOptions() {
  const dropdowns = reactive<DropdownGroups>({ ...staticCaseDropdowns })

  const loadDropdowns = async () => {
    try {
      const resp = await caseApi.dropdowns()
      if (!resp.success) return
      for (const group of resp.data.groups) {
        const targets = DROPDOWN_ALIAS_MAP[group.key] ?? [group.key as keyof DropdownGroups]
        for (const key of targets) {
          if (key in dropdowns && Array.isArray(group.options)) {
            dropdowns[key] = group.options.map((opt: string) => ({ label: opt, value: opt }))
          }
        }
      }
    } catch (e) {
      console.warn('Failed to load dropdowns, using static fallback:', e)
    }
  }

  return { dropdowns, loadDropdowns }
}
