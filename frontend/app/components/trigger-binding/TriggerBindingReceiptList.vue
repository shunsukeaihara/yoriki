<script setup lang="ts">
/**
 * 入口の受付の履歴。受付の日時からRunの画面（結果・ログ）へ移る（authorization.md §5.5）。重複のキーは送り元の再送を
 * 見分けるのに使う。削除した実行は開けない（design.md §8）。スケジュールの入口（`schedule`）では、予定時刻・止まって
 * いて飛ばした予定の数・始められなかった理由を出す（design.md §4.2）
 */
import type { TableColumn } from '@nuxt/ui'

const props = defineProps<{ taskId: string; bindingId: string; schedule?: boolean }>()
const reloadKey = defineModel<number>('reloadKey', { default: 0 })
const api = useAPI()
const { t } = useI18n()
const params = ref<ListParams>({})
const reload = () => (reloadKey.value = Date.now())

const columns = computed<TableColumn<TriggerReceipt>[]>(() =>
  props.schedule
    ? [
        { accessorKey: 'created', header: t('受付') },
        { accessorKey: 'scheduledFor', header: t('予定時刻') },
        { accessorKey: 'bindingVersion', header: t('版') },
        { accessorKey: 'runStatus', header: t('Runの状態') },
      ]
    : [
        { accessorKey: 'created', header: t('受付') },
        { accessorKey: 'dedupKey', header: t('重複のキー') },
        { accessorKey: 'payloadSize', header: t('大きさ') },
        { accessorKey: 'bindingVersion', header: t('版') },
        { accessorKey: 'runStatus', header: t('Runの状態') },
      ],
)
</script>

<template>
  <div class="mb-2 flex justify-end">
    <DBtn color="neutral" variant="ghost" icon="i-lucide-refresh-cw" @click="reload">{{ $t('読み直す') }}</DBtn>
  </div>
  <DDataTable
    v-model:reload-key="reloadKey"
    :columns="columns"
    :fetch="api.tasks(props.taskId).triggers(props.bindingId).receipts"
    :params="params"
  >
    <template #created-cell="{ row }">
      <NuxtLink v-if="row.original.run" :to="`/tasks/${props.taskId}/runs/${row.original.run}`" class="text-primary">
        {{ formatDatetime(row.original.created) }}
      </NuxtLink>
      <span v-else>{{ formatDatetime(row.original.created) }}</span>
    </template>
    <template #dedupKey-cell="{ row }">
      <code v-if="row.original.dedupKey" class="font-mono text-xs break-all">{{ row.original.dedupKey }}</code>
      <span v-else class="text-muted">{{ $t('なし') }}</span>
    </template>
    <template #payloadSize-cell="{ row }">
      <div>{{ formatFileSize(row.original.payloadSize) }}</div>
      <div class="text-xs text-muted">{{ row.original.contentType }}</div>
    </template>
    <template #scheduledFor-cell="{ row }">
      <div>{{ row.original.scheduledFor ? formatDatetime(row.original.scheduledFor) : '—' }}</div>
      <div v-if="row.original.skipped" class="text-xs text-muted">
        {{ $t('止まっていた間の予定 {count}回を飛ばしました', { count: row.original.skipped }) }}
      </div>
    </template>
    <template #runStatus-cell="{ row }">
      <div v-if="row.original.failure" class="grid gap-1">
        <UBadge color="warning" variant="subtle" size="sm" class="w-fit">{{ $t('始めませんでした') }}</UBadge>
        <span class="text-xs text-muted">{{ row.original.failure }}</span>
      </div>
      <UBadge
        v-else-if="row.original.runStatus !== null"
        :color="runStatusColor(row.original.runStatus)"
        variant="subtle"
        size="sm"
      >
        {{ row.original.runStatusDisplay }}
      </UBadge>
      <UBadge v-else color="neutral" variant="subtle" size="sm">{{ $t('削除されました') }}</UBadge>
    </template>
  </DDataTable>
</template>
