<template>
  <n-form :model="form" label-placement="left" label-width="100">
    <n-form-item label="设备名称" path="name">
      <n-input v-model:value="form.name" placeholder="IPPBX 主设备" />
    </n-form-item>
    <n-form-item label="设备类型" path="device_type">
      <n-select v-model:value="form.device_type" :options="deviceTypeOptions" />
    </n-form-item>
    <n-form-item label="IP 地址" path="ip_address">
      <n-input v-model:value="form.ip_address" placeholder="198.51.100.1" />
    </n-form-item>
    <n-form-item label="端口" path="port">
      <n-input-number v-model:value="form.port" :min="1" :max="65535" />
    </n-form-item>
    <n-form-item label="SIP 账号" path="sip_user">
      <n-input v-model:value="form.sip_user" placeholder="SIP 账号" />
    </n-form-item>
    <n-form-item label="分机号" path="sip_extension">
      <n-input v-model:value="form.sip_extension" placeholder="分机号" />
    </n-form-item>
    <n-form-item label="Web 地址" path="web_url">
      <n-input v-model:value="form.web_url" placeholder="https://198.51.100.1" />
    </n-form-item>
    <n-form-item label="SSH 账号" path="ssh_user">
      <n-input v-model:value="form.ssh_user" placeholder="root（主控检查配置生效）" />
    </n-form-item>
    <n-form-item label="SSH 端口" path="ssh_port">
      <n-input-number v-model:value="form.ssh_port" :min="1" :max="65535" />
    </n-form-item>
    <n-form-item label="SSH 密码" path="ssh_password">
      <n-input v-model:value="form.ssh_password" type="password" show-password-on="click" :placeholder="passwordPlaceholder" />
    </n-form-item>
    <n-form-item label="数据库账号" path="db_user">
      <n-input v-model:value="form.db_user" placeholder="ippbx 库账号（生效判据/号码采集）" />
    </n-form-item>
    <n-form-item label="数据库端口" path="db_port">
      <n-input-number v-model:value="form.db_port" :min="1" :max="65535" />
    </n-form-item>
    <n-form-item label="数据库密码" path="db_password">
      <n-input v-model:value="form.db_password" type="password" show-password-on="click" :placeholder="passwordPlaceholder" />
    </n-form-item>
    <n-form-item label="位置" path="location">
      <n-input v-model:value="form.location" placeholder="实验室 A" />
    </n-form-item>
    <n-form-item label="描述" path="description">
      <n-input v-model:value="form.description" type="textarea" :rows="3" placeholder="设备描述" />
    </n-form-item>
  </n-form>
</template>

<script setup lang="ts">
import {
  NForm, NFormItem, NInput, NInputNumber, NSelect,
} from 'naive-ui'
import type { DeviceForm } from '@/utils/deviceForm'

defineProps<{
  form: DeviceForm
  deviceTypeOptions: Array<{ label: string; value: string }>
  passwordPlaceholder: string
}>()
</script>
