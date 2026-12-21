<template>
  <n-form :model="form" label-placement="left" label-width="110">
    <!-- 基本信息 -->
    <n-divider title-placement="left">基本信息</n-divider>
    <n-grid :cols="3" :x-gap="16">
      <n-form-item-gi label="用例ID" path="case_id">
        <n-input v-model:value="form.case_id" placeholder="TC-CALL-001" />
      </n-form-item-gi>
      <n-form-item-gi label="用例名称" path="case_name">
        <n-input v-model:value="form.case_name" placeholder="用例名称" />
      </n-form-item-gi>
      <n-form-item-gi label="所属模块" path="module">
        <n-select v-model:value="form.module" :options="dropdowns.module" />
      </n-form-item-gi>
      <n-form-item-gi label="子功能" path="sub_function">
        <n-input v-model:value="form.sub_function" placeholder="子功能描述" />
      </n-form-item-gi>
      <n-form-item-gi label="优先级" path="priority">
        <n-select v-model:value="form.priority" :options="dropdowns.priority" />
      </n-form-item-gi>
      <n-form-item-gi label="用例类型" path="case_type">
        <n-select v-model:value="form.case_type" :options="dropdowns.case_type" />
      </n-form-item-gi>
    </n-grid>

    <!-- 需求追溯 -->
    <n-divider title-placement="left">需求追溯</n-divider>
    <n-grid :cols="2" :x-gap="16">
      <n-form-item-gi label="产品需求ID" path="req_product_id">
        <n-input v-model:value="form.req_product_id" placeholder="CL202012-RD-085" />
      </n-form-item-gi>
      <n-form-item-gi label="测试需求ID" path="req_test_id">
        <n-input v-model:value="form.req_test_id" placeholder="F501;F502" />
      </n-form-item-gi>
    </n-grid>

    <!-- 分类标签 -->
    <n-divider title-placement="left">分类标签</n-divider>
    <n-grid :cols="3" :x-gap="16">
      <n-form-item-gi label="设备型号" path="device_model">
        <n-select v-model:value="form.device_model" :options="dropdowns.device_model" />
      </n-form-item-gi>
      <n-form-item-gi label="被测单板" path="board_type">
        <n-select v-model:value="form.board_type" :options="dropdowns.board_type" />
      </n-form-item-gi>
      <n-form-item-gi label="协议" path="protocol">
        <n-select v-model:value="form.protocol" :options="dropdowns.protocol" />
      </n-form-item-gi>
    </n-grid>

    <!-- 接口协议 -->
    <n-divider title-placement="left">接口协议</n-divider>
    <n-grid :cols="3" :x-gap="16">
      <n-form-item-gi label="主叫接口" path="caller_interface">
        <n-select v-model:value="form.caller_interface" :options="dropdowns.caller_interface" />
      </n-form-item-gi>
      <n-form-item-gi label="被叫接口" path="callee_interface">
        <n-select v-model:value="form.callee_interface" :options="dropdowns.callee_interface" />
      </n-form-item-gi>
      <n-form-item-gi label="中继方向" path="trunk_direction">
        <n-select v-model:value="form.trunk_direction" :options="dropdowns.trunk_direction" />
      </n-form-item-gi>
      <n-form-item-gi label="接入方式" path="access_mode">
        <n-select v-model:value="form.access_mode" :options="dropdowns.access_mode" />
      </n-form-item-gi>
      <n-form-item-gi label="DTMF模式" path="dtmf_mode">
        <n-select v-model:value="form.dtmf_mode" :options="dropdowns.dtmf_mode" />
      </n-form-item-gi>
    </n-grid>

    <!-- 号码 -->
    <n-divider title-placement="left">号码与设备绑定</n-divider>
    <n-grid :cols="2" :x-gap="16">
      <n-form-item-gi label="主叫号码" path="caller_number">
        <n-input v-model:value="form.caller_number" placeholder="489997" @change="emit('sync-numbers')" />
      </n-form-item-gi>
      <n-form-item-gi label="被叫号码" path="callee_number">
        <n-input v-model:value="form.callee_number" placeholder="489998" @change="emit('sync-numbers')" />
      </n-form-item-gi>
      <n-form-item-gi label="主叫设备" path="caller_device_id">
        <n-select
          v-model:value="form.caller_device_id"
          :options="deviceOptions"
          :loading="devicesLoading"
          clearable
          filterable
          placeholder="默认执行设备"
        />
      </n-form-item-gi>
      <n-form-item-gi label="被叫设备" path="callee_device_id">
        <n-select
          v-model:value="form.callee_device_id"
          :options="deviceOptions"
          :loading="devicesLoading"
          clearable
          filterable
          placeholder="与主叫同设备（本机对呼）"
        />
      </n-form-item-gi>
    </n-grid>
    <div class="form-hint">
      修改号码后，测试步骤中对应的主被叫号码会在失焦或保存时自动同步。
      多设备对呼对测：主叫设备为空时使用默认执行设备；被叫设备选择另一台设备即为跨机对呼（经主叫设备出局路由）。
    </div>

    <!-- 测试流程 -->
    <n-divider title-placement="left">测试流程</n-divider>
    <n-form-item label="前置条件" path="precondition">
      <n-space vertical style="width: 100%">
        <n-input
          v-model:value="form.precondition"
          type="textarea"
          :rows="3"
          placeholder="填写主被叫号码后自动生成；也可手工补充条件"
          @input="emit('mark-precondition-edited')"
        />
        <n-button size="small" @click="emit('regenerate-precondition')">同步主被叫号码到前置条件和步骤</n-button>
      </n-space>
    </n-form-item>
    <n-form-item label="测试步骤" path="test_steps">
      <n-input v-model:value="form.test_steps" type="textarea" :rows="6" placeholder="1.步骤一;&#10;2.步骤二;&#10;3.步骤三;" />
    </n-form-item>
    <n-form-item label="预期结果" path="expected_result">
      <n-input v-model:value="form.expected_result" type="textarea" :rows="3" placeholder="1.结果一;&#10;2.结果二;" />
    </n-form-item>
    <n-grid :cols="2" :x-gap="16">
      <n-form-item-gi label="验证点" path="verify_points">
        <n-input v-model:value="form.verify_points" type="textarea" :rows="3" placeholder="验证点描述" />
      </n-form-item-gi>
      <n-form-item-gi label="验证方式" path="verify_method">
        <n-select v-model:value="form.verify_method" :options="dropdowns.verify_method" multiple />
      </n-form-item-gi>
    </n-grid>

    <!-- 执行配置 -->
    <n-divider title-placement="left">执行配置</n-divider>
    <n-grid :cols="4" :x-gap="16">
      <n-form-item-gi label="超时(秒)" path="timeout_sec">
        <n-input-number v-model:value="form.timeout_sec" :min="1" :max="3600" />
      </n-form-item-gi>
      <n-form-item-gi label="重试次数" path="retry_count">
        <n-input-number v-model:value="form.retry_count" :min="0" :max="10" />
      </n-form-item-gi>
      <n-form-item-gi label="是否并发" path="is_concurrent">
        <n-select v-model:value="form.is_concurrent" :options="dropdowns.is_concurrent" />
      </n-form-item-gi>
      <n-form-item-gi label="关联抓包" path="need_capture">
        <n-select v-model:value="form.need_capture" :options="dropdowns.need_capture" />
      </n-form-item-gi>
    </n-grid>

    <!-- 元数据 -->
    <n-divider title-placement="left">元数据</n-divider>
    <n-grid :cols="3" :x-gap="16">
      <n-form-item-gi label="状态" path="status">
        <n-select v-model:value="form.status" :options="dropdowns.status" />
      </n-form-item-gi>
      <n-form-item-gi label="设计者" path="designer">
        <n-input v-model:value="form.designer" placeholder="设计者" />
      </n-form-item-gi>
      <n-form-item-gi label="创建日期" path="create_date">
        <n-input v-model:value="form.create_date" placeholder="YYYY-MM-DD" />
      </n-form-item-gi>
    </n-grid>
    <n-form-item label="备注" path="remark">
      <n-input v-model:value="form.remark" type="textarea" :rows="2" placeholder="备注信息" />
    </n-form-item>
  </n-form>
</template>

<script setup lang="ts">
import {
  NForm, NFormItem, NFormItemGi, NGrid, NDivider, NInput, NSelect,
  NInputNumber, NSpace, NButton,
} from 'naive-ui'
import type { DropdownGroups } from '@/types/case'
import type { CaseFormModel } from '@/utils/caseForm'

defineProps<{
  form: CaseFormModel
  dropdowns: DropdownGroups
  deviceOptions: Array<{ label: string; value: number }>
  devicesLoading?: boolean
}>()

const emit = defineEmits<{
  (e: 'mark-precondition-edited'): void
  (e: 'regenerate-precondition'): void
  (e: 'sync-numbers'): void
}>()
</script>

<style scoped>
.form-hint { margin-top: 8px; font-size: 12px; color: #888; }
</style>
