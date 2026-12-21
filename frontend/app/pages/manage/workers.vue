<script setup lang="ts">
import type { TableColumn } from '@nuxt/ui'

/**
 * Worker（基盤管理者。deployment.md §6）。各qclusterが30秒ごとに名前（コンテナのhostname）で記録したものの一覧と、
 * すべてのWorker・1台ごとのdrainと解除。drainしたWorkerは新しい実行を始めず、動いているRunは次の区切りで保存して
 * 順番待ちに戻る。1台だけのdrainでは、ほかのWorkerが続きから動かす
 */
definePageMeta({ permission: ManagePagePermissions.WORKER })

const api = useAPI()
const toast = useToast()
const confirm = useConfirmDialog()
const { hasPermission } = usePermission()
const { t } = useI18n()
const reloadKey = ref(0)
const drain = ref<WorkerDrainState | null>(null)
const params = ref<ListParams>({})

const loadDrain = async () => {
  try {
    drain.value = await api.manage.workerDrain.get()
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}
const reload = () => {
  reloadKey.value = Date.now()
  void loadDrain()
}
onMounted(loadDrain)

const canChange = computed(() => hasPermission(PermissionCode.CHANGE_WORKER))

const columns: TableColumn<WorkerInfo>[] = [
  { accessorKey: 'name', header: t('名前') },
  { accessorKey: 'alive', header: t('状態') },
  { accessorKey: 'runningAttempts', header: t('動いている実行') },
  { accessorKey: 'lastSeen', header: t('最後に確かめた時刻') },
  { accessorKey: 'started', header: t('動き始めた時刻') },
  { id: 'actions', header: '' },
]

const busy = ref<string | null>(null)
const run = async (key: string, action: () => Promise<unknown>, done: string) => {
  busy.value = key
  try {
    await action()
    toast.add({ title: done, color: 'success' })
    reload()
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  } finally {
    busy.value = null
  }
}

const startDrainAll = async () => {
  const ok = await confirm({
    title: t('すべてのWorkerをdrainしますか？'),
    description: t(
      'すべてのWorkerが新しい実行を始めなくなり、動いている実行も次の区切りで止まって順番待ちに戻ります（裏の作業とサブエージェントは終わるのを待ちます）。依頼は受け付けますが、解除するまで動きません',
    ),
    confirmLabel: t('drainする'),
    color: 'error',
  })
  if (ok) await run('all', api.manage.workerDrain.start, t('drainを始めました'))
}
const stopDrainAll = () => run('all', api.manage.workerDrain.stop, t('drainを解除しました'))

const drainWorker = async (worker: WorkerInfo) => {
  const ok = await confirm({
    title: t('このWorkerをdrainしますか？'),
    description: t(
      '「{name}」は新しい実行を始めなくなり、動いている実行は次の区切りで止まって順番待ちに戻ります。ほかのWorkerが続きから動かします',
      { name: worker.name },
    ),
    confirmLabel: t('drainする'),
    color: 'error',
  })
  if (ok) await run(worker.id, api.manage.workers(worker.id).drain, t('drainを始めました'))
}
const resumeWorker = (worker: WorkerInfo) =>
  run(worker.id, api.manage.workers(worker.id).resume, t('drainを解除しました'))

const state = (worker: WorkerInfo): { label: string; color: 'success' | 'neutral' | 'warning' } => {
  if (worker.draining) return { label: worker.alive ? t('drain中') : t('止まった・drain中'), color: 'warning' }
  if (!worker.alive) return { label: t('止まった'), color: 'neutral' }
  return { label: t('動作中'), color: 'success' }
}
</script>

<template>
  <div>
    <UContainer>
      <ListPageTitle
        :title="$t('Worker')"
        :description="
          $t(
            'エージェントを動かすqclusterの一覧です。drainすると新しい実行を始めなくなり、動いている実行は次の区切りで保存して順番待ちに戻ります。更新やサーバーの再起動の前に使います。2分記録のないものは止まったと見なし、1日記録がなければ一覧から消えます',
          )
        "
      >
        <template v-if="canChange && drain" #end>
          <DBtn v-if="drain.active" :loading="busy === 'all'" @click="stopDrainAll">
            {{ $t('すべてのdrainを解除') }}
          </DBtn>
          <DBtn v-else color="error" variant="outline" :loading="busy === 'all'" @click="startDrainAll">
            {{ $t('すべてをdrain') }}
          </DBtn>
        </template>
      </ListPageTitle>

      <UAlert
        v-if="drain?.active"
        class="mb-4"
        color="warning"
        variant="subtle"
        icon="i-lucide-pause-circle"
        :title="$t('すべてのWorkerがdrain中です')"
        :description="
          $t('{at}から、新しい実行を始めていません。順番待ちの実行は、解除すると動き出します', {
            at: formatDatetime(drain.started ?? ''),
          })
        "
      />

      <DDataTable v-model:reload-key="reloadKey" :columns="columns" :fetch="api.manage.workers().list" :params="params">
        <template #name-cell="{ row }">
          <span class="font-mono">{{ row.original.name }}</span>
        </template>
        <template #alive-cell="{ row }">
          <UBadge :color="state(row.original).color" variant="subtle">{{ state(row.original).label }}</UBadge>
        </template>
        <template #lastSeen-cell="{ row }">
          {{ formatDatetime(row.original.lastSeen) }}
        </template>
        <template #started-cell="{ row }">
          {{ formatDatetime(row.original.started) }}
        </template>
        <template #actions-cell="{ row }">
          <template v-if="canChange">
            <DBtn
              v-if="row.original.draining"
              size="sm"
              :loading="busy === row.original.id"
              @click="resumeWorker(row.original)"
            >
              {{ $t('解除') }}
            </DBtn>
            <DBtn
              v-else
              size="sm"
              color="error"
              variant="outline"
              :loading="busy === row.original.id"
              @click="drainWorker(row.original)"
            >
              {{ $t('drain') }}
            </DBtn>
          </template>
        </template>
      </DDataTable>
    </UContainer>
  </div>
</template>
