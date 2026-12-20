<script setup lang="ts">
/**
 * タスクの入口（Webhook・スケジュール）の一覧（タスクの画面の「入口」のタブ。authorization.md §5.5）。1つのタスクに、
 * 送り元・時刻ごとに複数の入口を付けられる。名前から入口の画面（設定・受付の履歴・版の履歴）へ移る
 */
import type { TableColumn } from '@nuxt/ui'

const props = defineProps<{ task: TaskDetail }>()
const emit = defineEmits<{ changed: [] }>()
const reloadKey = defineModel<number>('reloadKey', { default: 0 })
const api = useAPI()
const { t } = useI18n()
const params = ref<ListParams>({})

const scheduleText = (schedule: string) => describeSchedule(schedule, t)

const onSaved = () => {
  reloadKey.value = Date.now()
  emit('changed')
}

const columns: TableColumn<TriggerBinding>[] = [
  { accessorKey: 'name', header: t('名前') },
  { accessorKey: 'extensionName', header: t('種類') },
  { accessorKey: 'keyPrefix', header: t('鍵・署名・次の予定') },
  { accessorKey: 'version', header: t('版') },
  { accessorKey: 'suspended', header: t('状態') },
  { accessorKey: 'updated', header: t('更新日時') },
]
</script>

<template>
  <div class="mb-2 flex justify-end">
    <TriggerBindingDialog :task="props.task" @saved="onSaved">
      <template #trigger="{ on }">
        <DBtn icon="i-lucide-plus" v-on="on">{{ $t('入口を追加') }}</DBtn>
      </template>
    </TriggerBindingDialog>
  </div>
  <DDataTable
    v-model:reload-key="reloadKey"
    :columns="columns"
    :fetch="api.tasks(props.task.id).triggers().list"
    :params="params"
  >
    <template #name-cell="{ row }">
      <NuxtLink :to="`/tasks/${props.task.id}/triggers/${row.original.id}`" class="text-primary">
        {{ row.original.name }}
      </NuxtLink>
    </template>
    <template #keyPrefix-cell="{ row }">
      <template v-if="row.original.extension === TriggerExtension.SCHEDULE">
        <div>{{ scheduleText(row.original.schedule) }}</div>
        <div class="text-xs text-muted">
          {{ row.original.nextFireAt && !row.original.suspended ? formatDatetime(row.original.nextFireAt) : '—' }}
        </div>
      </template>
      <span v-else-if="isSignatureAuth(row.original.auth)" class="text-xs text-muted">{{
        row.original.authDisplay
      }}</span>
      <code v-else class="text-xs text-muted">{{ row.original.keyPrefix }}…</code>
      <UBadge v-if="row.original.keyNeedsRotation" color="warning" variant="subtle" size="sm" class="ml-2">
        {{ isSignatureAuth(row.original.auth) ? $t('秘密の確認') : $t('鍵の確認') }}
      </UBadge>
    </template>
    <template #suspended-cell="{ row }">
      <UBadge :color="row.original.suspended ? 'error' : 'success'" variant="subtle">
        {{ row.original.suspended ? $t('停止中') : $t('動いている') }}
      </UBadge>
    </template>
    <template #updated-cell="{ row }">{{ formatDatetime(row.original.updated) }}</template>
  </DDataTable>
</template>
