<script setup lang="ts">
/**
 * タスクの版の履歴。版は保存のたびにでき、Runは受け付けたときの版で動く。版の中身と1つ前の版からの変更を開き、以前の版の
 * 中身を設定の編集欄に読み込める（design.md §11.9）
 */
import type { TableColumn } from '@nuxt/ui'

const props = defineProps<{ taskId: string; current?: number; dirty?: boolean }>()
const emit = defineEmits<{ restore: [value: TaskRevisionDetail] }>()
const reloadKey = defineModel<number>('reloadKey', { default: 0 })
const api = useAPI()
const { t } = useI18n()
const params = ref<ListParams>({})

const columns: TableColumn<TaskRevision>[] = [
  { accessorKey: 'number', header: t('版') },
  { accessorKey: 'changeReason', header: t('変更の理由') },
  { accessorKey: 'createdBy', header: t('保存した人') },
  { accessorKey: 'created', header: t('日時') },
  { id: 'actions', header: '' },
]
</script>

<template>
  <DDataTable
    v-model:reload-key="reloadKey"
    :columns="columns"
    :fetch="api.tasks(props.taskId).revisions().list"
    :params="params"
  >
    <template #number-cell="{ row }">
      <div class="flex items-center gap-1.5">
        <span>{{ $t('版 {number}', { number: row.original.number }) }}</span>
        <UBadge v-if="row.original.number === props.current" color="primary" variant="subtle" size="sm">
          {{ $t('今の版') }}
        </UBadge>
      </div>
    </template>
    <template #changeReason-cell="{ row }">
      <p class="max-w-md whitespace-normal text-sm">{{ row.original.changeReason || '—' }}</p>
    </template>
    <template #createdBy-cell="{ row }">
      {{ row.original.createdBy.displayName || row.original.createdBy.email }}
    </template>
    <template #created-cell="{ row }">{{ formatDatetime(row.original.created) }}</template>
    <template #actions-cell="{ row }">
      <div class="flex justify-end gap-1">
        <TaskRevisionDialog :task-id="props.taskId" :number="row.original.number">
          <template #trigger="{ on }">
            <DBtn size="sm" color="neutral" variant="ghost" icon="i-lucide-file-diff" v-on="on">
              {{ $t('中身と差分') }}
            </DBtn>
          </template>
        </TaskRevisionDialog>
        <TaskRevisionRestoreDialog
          v-if="props.current && row.original.number !== props.current"
          :task-id="props.taskId"
          :number="row.original.number"
          :current="props.current"
          :dirty="props.dirty"
          @restore="(value) => emit('restore', value)"
        >
          <template #trigger="{ on }">
            <DBtn size="sm" color="neutral" variant="ghost" icon="i-lucide-undo-2" v-on="on">
              {{ $t('この版に戻す') }}
            </DBtn>
          </template>
        </TaskRevisionRestoreDialog>
      </div>
    </template>
  </DDataTable>
</template>
