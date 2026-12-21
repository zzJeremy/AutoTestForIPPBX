/**
 * 用例列表逻辑抽离 — 列表/筛选/下拉/批量操作/表单/导入导出
 */

import { ref, reactive } from 'vue'
import { useMessage, useDialog } from 'naive-ui'
import { caseApi } from '@/api/client'
import type { TestCase, ImportResult } from '@/types/case'
import { useCaseFormOptions } from '@/composables/useCaseFormOptions'
import { useCaseFormModel } from '@/composables/useCaseForm'
import { usePagedList } from '@/composables/usePagedList'
import { validateCaseForm } from '@/utils/caseForm'
import { triggerBlobDownload } from '@/utils/format'

export function useTestCaseList() {
  const message = useMessage()
  const dialog = useDialog()

  const loading = ref(false)
  const submitting = ref(false)
  const executing = ref(false)
  const isEdit = ref(false)
  const checkedRowKeys = ref<number[]>([])
  const showForm = ref(false)
  const showImport = ref(false)
  const importResult = ref<ImportResult | null>(null)
  const importFile = ref<File | null>(null)

  const {
    form: formData,
    markPreconditionEdited,
    syncNumbersToSteps,
    regeneratePrecondition,
    loadFromRow,
    reset: resetFormModel,
    finalizePayload,
  } = useCaseFormModel()

  const { dropdowns, loadDropdowns } = useCaseFormOptions()

  const filters = reactive({
    keyword: '',
    module: null as string | null,
    status: null as string | null,
    case_type: null as string | null,
    priority: null as string | null,
    device_model: null as string | null,
    protocol: null as string | null,
    scenario_id: null as string | null,
    spec_review_status: null as string | null,
  })

  const cases = ref<TestCase[]>([])
  const pagination = usePagedList(() => {
    void loadCases()
  })

  const loadCases = async () => {
    loading.value = true
    try {
      const params = {
        page: pagination.page,
        page_size: pagination.pageSize,
        keyword: filters.keyword || undefined,
        module: filters.module || undefined,
        status: filters.status || undefined,
        case_type: filters.case_type || undefined,
        priority: filters.priority || undefined,
        device_model: filters.device_model || undefined,
        protocol: filters.protocol || undefined,
        scenario_id: filters.scenario_id || undefined,
        spec_review_status: filters.spec_review_status || undefined,
      }
      const resp = await caseApi.list(params)
      if (resp.success) {
        cases.value = resp.data.items
        pagination.itemCount = resp.data.total
      } else {
        cases.value = []
        pagination.itemCount = 0
        message.error(resp.message || '加载用例列表失败')
      }
    } catch (error) {
      console.error('Failed to load cases:', error)
      message.error('加载用例列表失败: ' + ((error as Error)?.message || '未知错误'))
    } finally {
      loading.value = false
    }
  }

  const resetFilters = () => {
    filters.keyword = ''
    filters.module = null
    filters.status = null
    filters.case_type = null
    filters.priority = null
    filters.device_model = null
    filters.protocol = null
    filters.scenario_id = null
    filters.spec_review_status = null
    loadCases()
  }

  const handleCheck = (keys: Array<string | number>) => {
    checkedRowKeys.value = keys.map(k => Number(k))
  }

  const handleBatchStatus = async (status: string) => {
    if (checkedRowKeys.value.length === 0) return
    try {
      const resp = await caseApi.batchStatus(checkedRowKeys.value, status)
      if (resp.success) {
        const updated = resp.data?.updated ?? checkedRowKeys.value.length
        message.success(`已将 ${updated} 条用例状态更新为 ${status}`)
        checkedRowKeys.value = []
        loadCases()
      } else {
        message.error(resp.message || '批量更新失败')
      }
    } catch (e) {
      message.error('批量更新失败: ' + ((e as Error)?.message || '未知错误'))
    }
  }

  const downloadTemplate = async () => {
    try {
      const blob = await caseApi.template()
      triggerBlobDownload(blob as unknown as Blob, 'IPPBX测试用例模板.xlsx')
      message.success('模板下载已开始')
    } catch (e) {
      message.error('模板下载失败: ' + ((e as Error)?.message || '未知错误'))
    }
  }

  const handleExport = async () => {
    try {
      const params: Record<string, unknown> = {}
      if (filters.keyword) params.keyword = filters.keyword
      if (filters.module) params.module = filters.module
      if (filters.status) params.status = filters.status
      if (filters.case_type) params.case_type = filters.case_type
      if (filters.priority) params.priority = filters.priority
      if (filters.device_model) params.device_model = filters.device_model
      if (filters.protocol) params.protocol = filters.protocol
      if (filters.scenario_id) params.scenario_id = filters.scenario_id
      if (filters.spec_review_status) params.spec_review_status = filters.spec_review_status
      const blob = await caseApi.exportExcel(params)
      triggerBlobDownload(blob as unknown as Blob, 'IPPBX测试用例导出.xlsx')
      message.success('导出已开始')
    } catch (e) {
      message.error('导出失败: ' + ((e as Error)?.message || '未知错误'))
    }
  }

  const openCreateModal = () => {
    resetFormModel()
    isEdit.value = false
    showForm.value = true
  }

  const openEditModal = (row?: TestCase) => {
    if (!row) return
    isEdit.value = true
    loadFromRow(row)
    showForm.value = true
  }

  /** 按 DB id 打开编辑弹窗（深链 /cases?edit=<id> 与方案页跳转共用） */
  const openEditById = async (id: number) => {
    try {
      const resp = await caseApi.detail(id)
      if (resp.success && resp.data) {
        openEditModal(resp.data)
        return true
      }
      message.error(resp.message || `用例 id=${id} 不存在`)
    } catch (e) {
      message.error('加载用例详情失败: ' + ((e as Error)?.message || '未知错误'))
    }
    return false
  }

  const handleSubmit = async () => {
    const error = validateCaseForm(formData)
    if (error) {
      message.warning(error)
      return
    }
    submitting.value = true
    try {
      const payload = finalizePayload()
      const resp = isEdit.value
        ? await caseApi.update(formData.id, payload)
        : await caseApi.create(payload)
      if (resp.success) {
        message.success(isEdit.value ? '用例更新成功' : '用例创建成功')
        showForm.value = false
        loadCases()
      } else {
        message.error(resp.message || (isEdit.value ? '更新失败' : '创建失败'))
      }
    } catch (e) {
      message.error((isEdit.value ? '更新' : '创建') + '失败: ' + ((e as Error)?.message || '未知错误'))
    } finally {
      submitting.value = false
    }
  }

  const handleDelete = async (row: TestCase) => {
    dialog.warning({
      title: '确认删除',
      content: `确定要删除用例 "${row.case_name}" (${row.case_id}) 吗？`,
      positiveText: '删除',
      negativeText: '取消',
      onPositiveClick: async () => {
        try {
          const resp = await caseApi.delete(row.id)
          if (resp.success) {
            message.success('用例删除成功')
            loadCases()
          } else {
            message.error(resp.message || '用例删除失败')
          }
        } catch (e) {
          message.error('删除失败: ' + ((e as Error)?.message || '未知错误'))
        }
      }
    })
  }

  const openImportDialog = () => {
    importResult.value = null
    importFile.value = null
    showImport.value = true
  }

  const handleFileChange = (options: { fileList: Array<{ file: File | null }> }) => {
    importFile.value = options.fileList.length > 0 ? options.fileList[0].file : null
  }

  const handleImportUpload = async (options: { file: { file: File | null }; onFinish?: () => void; onError?: () => void }) => {
    const file = options.file?.file
    if (!file) return
    importFile.value = file
    try {
      const resp = await caseApi.import(file, 0)
      if (resp.success) {
        importResult.value = resp.data
        if ((resp.data?.success_count || 0) > 0) {
          loadCases()
        }
        options.onFinish?.()
      } else {
        message.error(resp.message || '导入失败')
        options.onError?.()
      }
    } catch (e) {
      message.error('导入失败: ' + ((e as Error)?.message || '未知错误'))
      options.onError?.()
    }
  }

  const handleValidate = async () => {
    if (!importFile.value) {
      message.warning('请先选择文件')
      return
    }
    try {
      const resp = await caseApi.validate(importFile.value)
      if (resp.data) {
        importResult.value = {
          success_count: resp.data.valid_count,
          failed_count: resp.data.invalid_count,
          errors: (resp.data.errors || []).map((err) => ({
            row: err.row ?? 0,
            message: err.message,
          })),
        }
      }
      if (resp.success) {
        message.success(`校验通过: ${resp.data?.valid_count ?? 0} 条用例`)
      } else {
        message.error(resp.message || '校验失败')
      }
    } catch (e) {
      message.error('校验失败: ' + ((e as Error)?.message || '未知错误'))
    }
  }

  return {
    loading,
    submitting,
    executing,
    isEdit,
    checkedRowKeys,
    showForm,
    showImport,
    importResult,
    importFile,
    formData,
    dropdowns,
    filters,
    cases,
    pagination,
    loadDropdowns,
    loadCases,
    resetFilters,
    handleCheck,
    handleBatchStatus,
    downloadTemplate,
    handleExport,
    openCreateModal,
    openEditModal,
    openEditById,
    markPreconditionEdited,
    regeneratePrecondition,
    syncNumbersToSteps,
    handleSubmit,
    handleDelete,
    openImportDialog,
    handleFileChange,
    handleImportUpload,
    handleValidate,
  }
}
