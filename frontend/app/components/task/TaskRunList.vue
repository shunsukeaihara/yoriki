<script setup lang="ts">
/**
 * タスクのRunの履歴（結果とログを見られるもの。authorization.md §7.1）。起動のしかた、処理の状態、通知の配信の状態を
 * 並べ、受付の日時からRunの画面（中身・配信の詳細・通知の再試行）へ移る。taskId がなければ、タスクをまたいだ実行の
 * 履歴（/runs。結果を見られるもの。design.md §11.9）にし、タスクの名前と版の列を足す。
 * 表示している間は15秒ごとに読み直す（active は、画面の中のタブで隠れているときに偽にする）
 */
import type { TableColumn } from '@nuxt/ui'

const props = withDefaults(defineProps<{ taskId?: string; params?: TaskRunHistoryParams; active?: boolean }>(), {
  taskId: undefined,
  params: () => ({}),
  active: true,
})
const reloadKey = defineModel<number>('reloadKey', { default: 0 })
const api = useAPI()
const { t } = useI18n()
const reload = () => (reloadKey.value = Date.now())
// 今のページのまま、表示を保って読み直す。ほかの人・入口からのRunの状態は通知が届かないので、表示している間は定期的に
// 読む。隠れている間は止め、また見えたときにすぐ読む
const table = ref<{ refresh: () => Promise<void> } | null>(null)
const visibility = useDocumentVisibility()
const shown = computed(() => props.active && visibility.value === 'visible')
const refresh = () => {
  if (shown.value) table.value?.refresh()
}
const { pause, resume } = useIntervalFn(refresh, TASK_RUNS_REFRESH_MS, { immediate: shown.value })
watch(shown, (value) => {
  if (!value) return pause()
  refresh()
  resume()
})
// 自分が手動実行したRunの状態の変化はログインユーザー宛ての通知で届くので、すぐ読み直す
useUserEvents(
  (event) => {
    if (event.type === 'run.status') refresh()
  },
  { onReconnect: refresh },
)

const fetch = (params: TaskRunHistoryParams) =>
  props.taskId ? api.tasks(props.taskId).runs().list(params) : api.taskRuns.list(params)

const columns: TableColumn<TaskRun>[] = [
  { accessorKey: 'created', header: t('受付') },
  ...(props.taskId ? [] : [{ accessorKey: 'taskName', header: t('タスク') }]),
  { accessorKey: 'launch', header: t('起動') },
  { accessorKey: 'status', header: t('状態') },
  { accessorKey: 'deliveriesInfo', header: t('通知') },
  { accessorKey: 'modelProfileName', header: t('モデル') },
  { accessorKey: 'cost', header: t('利用額') },
  { accessorKey: 'finished', header: t('終了') },
]

const launchedBy = (run: TaskRun) =>
  run.startedBy ? run.startedBy.displayName || run.startedBy.email : (run.receipt?.bindingName ?? '')
</script>

<template>
  <div class="mb-2 flex justify-end">
    <DBtn color="neutral" variant="ghost" icon="i-lucide-refresh-cw" @click="reload">{{ $t('読み直す') }}</DBtn>
  </div>
  <DDataTable ref="table" v-model:reload-key="reloadKey" :columns="columns" :fetch="fetch" :params="props.params">
    <template #created-cell="{ row }">
      <NuxtLink :to="`/tasks/${row.original.task}/runs/${row.original.id}`" class="text-primary">
        {{ formatDatetime(row.original.created) }}
      </NuxtLink>
    </template>
    <template #taskName-cell="{ row }">
      <div class="flex flex-col">
        <span class="text-sm">{{ row.original.taskName }}</span>
        <span class="text-xs text-muted">{{ $t('版 {number}', { number: row.original.taskVersion }) }}</span>
      </div>
    </template>
    <template #launch-cell="{ row }">
      <div class="flex flex-col">
        <span class="text-sm">{{ row.original.launchDisplay }}</span>
        <span v-if="launchedBy(row.original)" class="text-xs text-muted">{{ launchedBy(row.original) }}</span>
      </div>
    </template>
    <template #status-cell="{ row }">
      <div class="flex flex-wrap items-center gap-1.5">
        <UBadge :color="runStatusColor(row.original.status)" variant="subtle" size="sm">
          {{ row.original.statusDisplay }}
        </UBadge>
        <!-- 完了のときの終わり方（完了）は状態と同じなので出さない -->
        <span
          v-if="row.original.endReasonDisplay && row.original.endReasonDisplay !== row.original.statusDisplay"
          class="text-xs text-muted"
        >
          {{ row.original.endReasonDisplay }}
        </span>
      </div>
    </template>
    <template #deliveriesInfo-cell="{ row }">
      <ul v-if="row.original.deliveriesInfo.length" class="grid gap-0.5">
        <li v-for="delivery in row.original.deliveriesInfo" :key="delivery.id" class="flex items-center gap-1.5">
          <UBadge :color="deliveryStatusColor(delivery.status)" variant="subtle" size="sm">
            {{ delivery.statusDisplay }}
          </UBadge>
          <span class="truncate text-xs text-muted">{{ delivery.destinationName }}</span>
        </li>
      </ul>
      <span v-else class="text-dimmed">—</span>
    </template>
    <template #modelProfileName-cell="{ row }">
      <!-- 結果だけを見られる行（チャットから起動した人）では、モデル設定はログなので空 -->
      {{ row.original.modelProfileName || '—' }}
    </template>
    <template #cost-cell="{ row }">
      <!-- 利用額もログなので、結果だけを見られる行では空 -->
      <RunCost v-if="row.original.cost !== null" :cost="row.original.cost" :estimated="row.original.costEstimated" />
      <span v-else class="text-dimmed">—</span>
    </template>
    <template #finished-cell="{ row }">
      {{ row.original.finished ? formatDatetime(row.original.finished) : '—' }}
    </template>
  </DDataTable>
</template>
