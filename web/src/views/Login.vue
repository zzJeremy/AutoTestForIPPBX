<template>
  <div class="login-page">
    <n-card class="login-card" title="IPPBX 测试平台">
      <n-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-placement="top"
        @keydown.enter.prevent="handleLogin"
      >
        <n-form-item label="用户名" path="username">
          <n-input v-model:value="form.username" placeholder="请输入用户名" autofocus />
        </n-form-item>
        <n-form-item label="密码" path="password">
          <n-input
            v-model:value="form.password"
            type="password"
            show-password-on="click"
            placeholder="请输入密码"
          />
        </n-form-item>
        <n-alert v-if="errorMessage" type="error" :show-icon="false" class="login-error">
          {{ errorMessage }}
        </n-alert>
        <n-button type="primary" block :loading="loading" @click="handleLogin">
          登录
        </n-button>
      </n-form>
    </n-card>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NCard, NForm, NFormItem, NInput, NButton, NAlert, useMessage,
} from 'naive-ui'
import type { FormInst, FormRules } from 'naive-ui'
import { authApi } from '@/api/auth'
import { setToken } from '@/utils/auth'

const router = useRouter()
const route = useRoute()
const message = useMessage()

const formRef = ref<FormInst | null>(null)
const loading = ref(false)
const errorMessage = ref('')

const form = reactive({
  username: '',
  password: '',
})

const rules: FormRules = {
  username: { required: true, message: '请输入用户名', trigger: ['input', 'blur'] },
  password: { required: true, message: '请输入密码', trigger: ['input', 'blur'] },
}

function resolveRedirect(): string {
  const redirect = route.query.redirect
  if (typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//')) {
    return redirect
  }
  return '/'
}

async function handleLogin() {
  if (loading.value) return
  errorMessage.value = ''
  try {
    await formRef.value?.validate()
  } catch {
    return
  }

  loading.value = true
  try {
    const result = await authApi.login({
      username: form.username,
      password: form.password,
    })
    setToken(result.access_token)
    message.success('登录成功')
    await router.replace(resolveRedirect())
  } catch {
    errorMessage.value = '登录失败，请检查用户名和密码'
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #eef4ff 0%, #f7f9fc 100%);
  padding: 20px;
}
.login-card {
  width: 100%;
  max-width: 400px;
  box-shadow: 0 8px 32px rgba(32, 128, 240, 0.12);
}
.login-error {
  margin-bottom: 16px;
}
</style>
