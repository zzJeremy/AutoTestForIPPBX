<template>
  <div class="settings-page">
    <n-page-header title="系统设置" subtitle="管理平台配置">
      <template #extra>
        <n-button @click="loadSettings" :loading="loading">重新加载</n-button>
      </template>
    </n-page-header>

    <n-grid :cols="2" :x-gap="16" :y-gap="16" class="mt-3">
      <!-- 基本设置 -->
      <n-gi>
        <n-card title="基本设置">
          <n-form label-placement="left" label-width="100">
            <n-form-item label="平台名称">
              <n-input v-model:value="settings.appName" placeholder="IPPBX 自动化测试平台" />
            </n-form-item>
            <n-form-item label="调试模式">
              <n-switch v-model:value="settings.debug" />
            </n-form-item>
            <n-form-item label="端口">
              <n-input-number v-model:value="settings.port" :min="1" :max="65535" />
            </n-form-item>
          </n-form>
          <template #action>
            <n-button type="primary" @click="handleSaveBasic">保存</n-button>
          </template>
        </n-card>
      </n-gi>

      <!-- 数据库设置 -->
      <n-gi>
        <n-card title="数据库设置">
          <n-form label-placement="left" label-width="100">
            <n-form-item label="数据库URL">
              <n-input v-model:value="settings.databaseUrl" placeholder="掩码保持不变；输入新 URL 后可保存" />
            </n-form-item>
            <n-form-item label="Redis URL">
              <n-input v-model:value="settings.redisUrl" placeholder="掩码保持不变；输入新 URL 后可保存" />
            </n-form-item>
          </n-form>
          <template #action>
            <n-button type="primary" @click="handleSaveDatabase">保存</n-button>
          </template>
        </n-card>
      </n-gi>

      <!-- SIP 设置 -->
      <n-gi>
        <n-card title="SIP 配置">
          <n-alert type="info" style="margin-bottom: 12px">
            这是<b>测试平台自身</b>的 SIP 终端配置（测试 UA 注册到被测设备、测试号段与兜底密码），不是被测设备的注册配置。
            多设备时注册地址以用例绑定设备的 SIP 端口为准，此处仅作兜底。
          </n-alert>
          <n-form label-placement="left" label-width="100">
            <n-form-item label="注册服务器">
              <n-input v-model:value="settings.sipRegistrar" placeholder="198.51.100.1:5060" />
            </n-form-item>
            <n-form-item label="分机范围">
              <n-space>
                <n-input-number v-model:value="settings.extRangeStart" placeholder="633000" />
                <span>~</span>
                <n-input-number v-model:value="settings.extRangeEnd" placeholder="634999" />
              </n-space>
            </n-form-item>
            <n-form-item label="默认密码">
              <n-input v-model:value="settings.sipPassword" type="password" placeholder="掩码保持不变；输入新密码后可保存" />
            </n-form-item>
          </n-form>
          <template #action>
            <n-button type="primary" @click="handleSaveSip">保存</n-button>
          </template>
        </n-card>
      </n-gi>

      <!-- 设备设置 -->
      <n-gi>
        <n-card title="IPPBX 设备（旧版全局兜底）">
          <n-alert type="warning" style="margin-bottom: 12px">
            此处只能配置一台设备的 Web 网管兜底凭据（供旧场景脚本使用），<b>不支持多设备</b>。
            多被测设备（含 SSH/数据库凭据、检查与自动填充）请到「设备管理」配置；
            用例执行的"默认执行设备"列表同样来自设备管理。
          </n-alert>
          <n-form label-placement="left" label-width="100">
            <n-form-item label="Web 地址">
              <n-input v-model:value="settings.ippbxUrl" placeholder="https://198.51.100.1" />
            </n-form-item>
            <n-form-item label="用户名">
              <n-input v-model:value="settings.ippbxUser" placeholder="admin" />
            </n-form-item>
            <n-form-item label="密码">
              <n-input v-model:value="settings.ippbxPassword" type="password" placeholder="掩码保持不变；输入新密码后可保存" />
            </n-form-item>
          </n-form>
          <template #action>
            <n-button type="primary" @click="handleSaveDevice">保存</n-button>
          </template>
        </n-card>
      </n-gi>

      <!-- 用户管理：仅管理员可见，数据来自 /api/auth/users -->
      <n-gi v-if="isAdmin" :span="2">
        <n-card title="用户管理">
          <template #header-extra>
            <n-button type="primary" size="small" @click="openCreateUser">
              <template #icon><n-icon><Add /></n-icon></template>
              添加用户
            </n-button>
          </template>
          <n-data-table :columns="userColumns" :data="users" :loading="usersLoading" :bordered="false" />
        </n-card>
      </n-gi>
    </n-grid>

    <n-modal v-model:show="showUserForm" preset="card" :title="userForm.id ? '编辑用户' : '新建用户'" style="width: 520px">
      <n-form label-placement="left" label-width="80">
        <n-form-item label="用户名">
          <n-input v-model:value="userForm.username" placeholder="请输入用户名" />
        </n-form-item>
        <n-form-item label="密码">
          <n-input
            v-model:value="userForm.password"
            type="password"
            show-password-on="click"
            :placeholder="userForm.id ? '留空表示不修改密码' : '至少 16 个字符'"
          />
        </n-form-item>
        <n-form-item label="角色">
          <n-select v-model:value="userForm.role" :options="roleOptions" />
        </n-form-item>
        <n-form-item label="禁用">
          <n-switch v-model:value="userForm.disabled" />
        </n-form-item>
      </n-form>
      <template #action>
        <n-space>
          <n-button @click="showUserForm = false">取消</n-button>
          <n-button type="primary" :loading="savingUser" @click="saveUser">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, h, onMounted } from 'vue'
import {
  NPageHeader, NGrid, NGi, NCard, NForm, NFormItem,
  NInput, NInputNumber, NSwitch, NButton, NSpace,
  NDataTable, NIcon, NModal, NSelect, NTag, useMessage, useDialog
} from 'naive-ui'
import { Add } from '@vicons/ionicons5'
import type { DataTableColumns } from 'naive-ui'
import {
  settingsApi,
  applySettingsResponse,
  createSettingsForm,
  prepareSettingsUpdate,
  type SettingsForm,
  type SettingsKey,
} from '@/api/settings'
import { authApi, validateUserPassword, type PlatformUser, type UserRole, type UserUpdate } from '@/api/auth'
import { apiErrorMessage } from '@/utils/format'

const message = useMessage()
const dialog = useDialog()
const loading = ref(false)
const settings = ref<SettingsForm>(createSettingsForm())

// F003: 从后端加载真实设置；敏感字段只接受掩码或未设置值。
async function loadSettings() {
  loading.value = true
  try {
    const data = await settingsApi.get()
    if (data && typeof data === 'object') {
      settings.value = applySettingsResponse(settings.value, data)
    }
  } catch (e) {
    console.error('加载系统设置失败', e)
    message.error('加载系统设置失败')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadSettings()
  loadUsers()
})

// F003: 持久化指定分类的设置，未修改的敏感占位值不会回传。
async function persistSettings(keys: SettingsKey[], successMsg: string) {
  try {
    const resp = await settingsApi.update(prepareSettingsUpdate(settings.value, keys))
    if (!resp.success) {
      message.error('保存失败')
      return
    }
    message.success(successMsg)
  } catch (e) {
    console.error('保存系统设置失败', e)
    message.error('保存失败，请检查网络或后端服务')
  }
}

const isAdmin = ref(false)
const users = ref<PlatformUser[]>([])
const usersLoading = ref(false)
const savingUser = ref(false)
const showUserForm = ref(false)
const roleOptions = [
  { label: '管理员', value: 'admin' },
  { label: '操作员', value: 'operator' },
]
const userForm = reactive({
  id: null as number | null,
  username: '',
  password: '',
  role: 'operator' as UserRole,
  disabled: false,
})

async function loadUsers() {
  usersLoading.value = true
  try {
    const response = await authApi.listUsers()
    isAdmin.value = true
    users.value = response.items
  } catch (error: any) {
    if (error?.response?.status === 403) {
      isAdmin.value = false
    } else {
      message.error('加载用户列表失败: ' + apiErrorMessage(error, '未知错误'))
    }
  } finally {
    usersLoading.value = false
  }
}

const userColumns: DataTableColumns<PlatformUser> = [
  { title: 'ID', key: 'id', width: 60 },
  { title: '用户名', key: 'username' },
  {
    title: '角色',
    key: 'role',
    render: (row) => row.role === 'admin' ? '管理员' : '操作员',
  },
  {
    title: '状态',
    key: 'disabled',
    render: (row) => h(NTag, { size: 'small', type: row.disabled ? 'error' : 'success' }, {
      default: () => row.disabled ? '禁用' : '正常',
    }),
  },
  { title: '创建时间', key: 'created_at', width: 180 },
  {
    title: '操作',
    key: 'actions',
    width: 260,
    render: (row) => h(NSpace, { size: 'small' }, {
      default: () => [
        h(NButton, { size: 'small', onClick: () => openEditUser(row) }, { default: () => '编辑' }),
        h(NButton, {
          size: 'small',
          type: row.disabled ? 'success' : 'warning',
          onClick: () => handleToggleUser(row),
        }, { default: () => row.disabled ? '启用' : '禁用' }),
        h(NButton, {
          size: 'small',
          type: 'error',
          onClick: () => handleDeleteUser(row),
        }, { default: () => '删除' }),
      ],
    }),
  },
]

function openCreateUser() {
  Object.assign(userForm, { id: null, username: '', password: '', role: 'operator', disabled: false })
  showUserForm.value = true
}

function openEditUser(user: PlatformUser) {
  Object.assign(userForm, {
    id: user.id,
    username: user.username,
    password: '',
    role: user.role,
    disabled: user.disabled,
  })
  showUserForm.value = true
}

async function saveUser() {
  const username = userForm.username.trim()
  if (!username) {
    message.warning('请输入用户名')
    return
  }
  if (!userForm.id || userForm.password) {
    const passwordError = validateUserPassword(userForm.password)
    if (passwordError) {
      message.warning(passwordError)
      return
    }
  }

  savingUser.value = true
  try {
    if (userForm.id) {
      const payload: UserUpdate = {
        username,
        role: userForm.role,
        disabled: userForm.disabled,
      }
      if (userForm.password) payload.password = userForm.password
      await authApi.updateUser(userForm.id, payload)
    } else {
      await authApi.createUser({
        username,
        password: userForm.password,
        role: userForm.role,
        disabled: userForm.disabled,
      })
    }
    message.success(userForm.id ? '用户更新成功' : '用户创建成功')
    showUserForm.value = false
    await loadUsers()
  } catch (error: any) {
    message.error('保存用户失败: ' + apiErrorMessage(error, '未知错误'))
  } finally {
    savingUser.value = false
  }
}

async function handleToggleUser(user: PlatformUser) {
  try {
    await authApi.updateUser(user.id, { disabled: !user.disabled })
    message.success(user.disabled ? '用户已启用' : '用户已禁用')
    await loadUsers()
  } catch (error: any) {
    message.error('更新用户状态失败: ' + apiErrorMessage(error, '未知错误'))
  }
}

function handleDeleteUser(user: PlatformUser) {
  dialog.warning({
    title: '确认删除用户',
    content: `确定删除用户 "${user.username}" 吗？此操作不可恢复。`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await authApi.deleteUser(user.id)
        message.success('用户删除成功')
        await loadUsers()
      } catch (error: any) {
        message.error('删除用户失败: ' + apiErrorMessage(error, '未知错误'))
      }
    },
  })
}

const handleSaveBasic = () => {
  persistSettings(['appName', 'debug', 'port'], '基本设置已保存')
}

const handleSaveDatabase = () => {
  persistSettings(['databaseUrl', 'redisUrl'], '数据库设置已保存')
}

const handleSaveSip = () => {
  persistSettings(['sipRegistrar', 'extRangeStart', 'extRangeEnd', 'sipPassword'], 'SIP 配置已保存')
}

const handleSaveDevice = () => {
  persistSettings(['ippbxUrl', 'ippbxUser', 'ippbxPassword'], '设备设置已保存')
}
</script>
