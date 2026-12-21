<template>
  <div class="issues-panel">
    <div class="issues-head">
      <span class="title">校验问题</span>
      <n-space :size="6" align="center">
        <n-tag size="small" type="error" :bordered="false">阻断 {{ issues.block.length }}</n-tag>
        <n-tag size="small" type="warning" :bordered="false">警告 {{ issues.warn.length }}</n-tag>
        <n-tag size="small" type="info" :bordered="false">建议 {{ issues.suggest.length }}</n-tag>
      </n-space>
      <span class="hint">点击问题可定位节点</span>
    </div>

    <n-scrollbar style="max-height: 150px">
      <div v-if="!issues.total" class="empty">没有发现问题。</div>
      <div v-for="group in groups" :key="group.level" class="issue-group">
        <div v-if="group.items.length" class="group-name">{{ group.label }}</div>
        <div
          v-for="(issue, index) in group.items"
          :key="`${group.level}-${issue.rule}-${index}`"
          class="issue-row"
          :class="{ 'issue-row--clickable': Boolean(issue.node_id), 'issue-row--active': issue.node_id && issue.node_id === selectedId }"
          @click="issue.node_id && emit('select', issue.node_id)"
        >
          <n-tag size="tiny" :type="tagType(group.level)">{{ issue.rule }}</n-tag>
          <span class="issue-message">{{ issue.message }}</span>
          <n-tag v-if="issue.node_id" size="tiny" :bordered="false">{{ issue.node_id }}</n-tag>
          <span v-if="issue.fix" class="issue-fix">修复：{{ issue.fix }}</span>
        </div>
      </div>
    </n-scrollbar>

    <div v-if="rules.length" class="rules">
      <span class="group-name">规则建议</span>
      <div v-for="(rule, index) in rules" :key="`rule-${index}`" class="issue-row">
        <n-tag size="tiny" type="info" :bordered="false">{{ rule.rule }}</n-tag>
        <span class="issue-message">{{ rule.message }}</span>
        <n-tag v-if="rule.node_id" size="tiny" :bordered="false">{{ rule.node_id }}</n-tag>
        <n-button
          v-if="rule.suggestion && !readonly"
          size="tiny"
          quaternary
          type="primary"
          @click="emit('apply-rule', rule)"
        >
          应用
        </n-button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NScrollbar, NSpace, NTag } from 'naive-ui'
import type { FlowIssue, FlowIssueLevel, FlowIssues, FlowRuleSuggestion } from '@/types/flow'
import { issueLevelLabel } from '@/utils/flow'

const props = defineProps<{
  issues: FlowIssues
  rules?: FlowRuleSuggestion[]
  selectedId?: string | null
  readonly?: boolean
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
  (event: 'apply-rule', rule: FlowRuleSuggestion): void
}>()

const groups = computed<Array<{ level: FlowIssueLevel; label: string; items: FlowIssue[] }>>(() => [
  { level: 'block', label: issueLevelLabel('block'), items: props.issues.block },
  { level: 'warn', label: issueLevelLabel('warn'), items: props.issues.warn },
  { level: 'suggest', label: issueLevelLabel('suggest'), items: props.issues.suggest },
])

const rules = computed(() => props.rules ?? [])

function tagType(level: FlowIssueLevel) {
  if (level === 'block') return 'error' as const
  if (level === 'warn') return 'warning' as const
  return 'info' as const
}
</script>

<style scoped>
.issues-panel {
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
  padding: 8px 10px;
  font-size: 12px;
}
.issues-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 4px;
}
.title {
  font-weight: 600;
  font-size: 13px;
}
.hint {
  margin-left: auto;
  color: #999;
  font-size: 11px;
}
.empty {
  color: #999;
  padding: 4px 0;
}
.group-name {
  color: #666;
  font-weight: 500;
  margin: 4px 0 2px;
  font-size: 11px;
}
.issue-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  padding: 2px 4px;
  border-radius: 3px;
  line-height: 1.6;
}
.issue-row--clickable {
  cursor: pointer;
}
.issue-row--clickable:hover {
  background: #f5f8ff;
}
.issue-row--active {
  background: #eef5ff;
}
.issue-message {
  flex: 1;
  word-break: break-word;
}
.issue-fix {
  color: #999;
  font-size: 11px;
}
.rules {
  margin-top: 6px;
  border-top: 1px dashed #eee;
  padding-top: 4px;
}
</style>
