<script setup lang="ts">
import type { TableColumn } from '@nuxt/ui'

// 監査ログ（見るだけ。所属・持ち主で絞らず全件。design.md §8、authorization.md §7.3）
definePageMeta({ permission: ManagePagePermissions.AUDIT_LOG })

const api = useAPI()
const { t } = useI18n()
const toast = useToast()
const reloadKey = ref(0)
// 開いた行（行のIDで持つ。読み直したら閉じる）
const expanded = ref<Record<string, boolean>>({})
const reload = () => {
  expanded.value = {}
  reloadKey.value = Date.now()
}

type Filter = {
  contentType?: string
  objectPk?: string
  action?: AuditLogListParams['action'] | null
  actor?: string | null
  system: boolean
  timestampFrom?: string | null
  timestampTo?: string | null
}
const emptyFilter = (): Filter => ({ system: false })
const filter = ref<Filter>(emptyFilter())
const actorField = useTemplateRef('actorField')
const clearParams = () => {
  filter.value = emptyFilter()
  actorField.value?.clear()
  reload()
}
// 「システム」を選んだときは、操作した人のない記録だけ（選んだユーザーは使わない）
const params = computed<AuditLogListParams>(() => ({
  contentType: filter.value.contentType || undefined,
  objectPk: filter.value.objectPk?.trim() || undefined,
  action: filter.value.action || undefined,
  actor: filter.value.system ? 'system' : filter.value.actor || undefined,
  timestampFrom: filter.value.timestampFrom || undefined,
  timestampTo: filter.value.timestampTo || undefined,
}))

const { data: contentTypes } = await useAsyncData('audit-log-content-types', () =>
  api.manage.auditLogs().contentTypes(),
)

const actionLabels = computed<Record<AuditLogActionEnum, string>>(() => ({
  create: t('作成'),
  update: t('変更'),
  delete: t('削除'),
  access: t('参照'),
}))
const actionColors: Record<AuditLogActionEnum, 'success' | 'info' | 'error' | 'neutral'> = {
  create: 'success',
  update: 'info',
  delete: 'error',
  access: 'neutral',
}
// 絞り込みで選べる操作の種類（参照の記録は作らない）
const actionItems = computed(() =>
  (['create', 'update', 'delete'] as const).map((value) => ({ value, title: actionLabels.value[value] })),
)

// 今の絞り込みの結果をCSVで書き出す（上限を超えるとAPIが断り、その理由を出す。design.md §8）
const exporting = ref(false)
const exportCsv = async () => {
  exporting.value = true
  try {
    saveDownloadedFile(await api.manage.auditLogs().export(params.value), 'audit_logs.csv')
  } catch (error) {
    toast.add({ title: t('書き出せませんでした'), description: makeErrorMsg(error), color: 'error' })
  } finally {
    exporting.value = false
  }
}

// 多対多の変更の操作（auditlogは全部外したときも delete で残す）
const operationLabels = computed<Record<string, string>>(() => ({
  add: t('追加'),
  delete: t('削除'),
}))

const columns: TableColumn<AuditLog>[] = [
  { id: 'expand' },
  { accessorKey: 'timestamp', header: t('日時') },
  { accessorKey: 'action', header: t('操作') },
  { accessorKey: 'objectRepr', header: t('対象') },
  { accessorKey: 'actor', header: t('操作した人') },
  { accessorKey: 'remoteAddr', header: t('IPアドレス') },
]
</script>

<template>
  <div>
    <UContainer>
      <ListPageTitle
        :title="$t('監査ログ')"
        :description="
          $t(
            '設定・定義・会話などの作成・変更・削除の記録です。行を開くと、変わった項目を前と後で表示します。API key・パスワード等の秘密の値は記録していません',
          )
        "
      >
        <template #end>
          <DBtn icon="i-lucide-download" color="neutral" variant="outline" :loading="exporting" @click="exportCsv()">
            {{ $t('CSVで書き出す') }}
          </DBtn>
        </template>
      </ListPageTitle>

      <TableSearchForm :reload="reload" :clear="clearParams">
        <DSelect
          v-model="filter.contentType"
          :label="$t('対象の種類')"
          :items="contentTypes ?? []"
          item-title="name"
          clearable
        />
        <DTextField v-model="filter.objectPk" :label="$t('対象のID')" />
        <DSelect v-model="filter.action" :label="$t('操作の種類')" :items="actionItems" clearable />
        <DAutocomplete
          ref="actorField"
          v-model="filter.actor"
          :label="$t('操作した人')"
          :search-fn="api.manage.auditLogs().actors"
          item-title="email"
          item-description="displayName"
          :disabled="filter.system"
        />
        <DCheckbox v-model="filter.system" :label="$t('システムの処理だけ')" />
        <DDateRange v-model:from="filter.timestampFrom" v-model:to="filter.timestampTo" :label="$t('期間')" />
      </TableSearchForm>

      <DDataTable
        v-model:reload-key="reloadKey"
        v-model:expanded="expanded"
        :get-row-id="(row: AuditLog) => row.id"
        :columns="columns"
        :fetch="api.manage.auditLogs().list"
        :params="params"
      >
        <template #expand-cell="{ row }">
          <DBtn
            v-if="row.original.changes.length"
            color="neutral"
            variant="ghost"
            size="sm"
            :icon="row.getIsExpanded() ? 'i-lucide-chevron-down' : 'i-lucide-chevron-right'"
            :aria-label="$t('変わった項目')"
            @click="row.toggleExpanded()"
          />
        </template>
        <template #timestamp-cell="{ row }">
          <span class="whitespace-nowrap">{{ formatDatetime(row.original.timestamp) }}</span>
        </template>
        <template #action-cell="{ row }">
          <UBadge :color="actionColors[row.original.action]" variant="subtle">
            {{ actionLabels[row.original.action] }}
          </UBadge>
        </template>
        <template #objectRepr-cell="{ row }">
          <div class="text-xs text-muted">{{ row.original.contentTypeName }}</div>
          <div class="break-all whitespace-normal">{{ row.original.objectRepr }}</div>
          <div class="text-xs text-muted">ID: {{ row.original.objectPk }}</div>
        </template>
        <template #actor-cell="{ row }">
          <template v-if="row.original.actor">
            <div>{{ row.original.actor.displayName || row.original.actor.email }}</div>
            <div class="text-xs text-muted">{{ row.original.actor.email }}</div>
          </template>
          <template v-else-if="row.original.actorEmail">
            <div>{{ row.original.actorEmail }}</div>
            <div class="text-xs text-muted">{{ $t('ユーザーは削除されています') }}</div>
          </template>
          <span v-else class="text-muted">{{ $t('システム') }}</span>
        </template>
        <template #remoteAddr-cell="{ row }">
          <code class="text-xs">{{ row.original.remoteAddr || '—' }}</code>
        </template>
        <template #expanded="{ row }">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left text-muted">
                <th class="w-1/4 py-1 pr-4 font-normal">{{ $t('項目') }}</th>
                <th class="py-1 pr-4 font-normal">{{ $t('前') }}</th>
                <th class="py-1 font-normal">{{ $t('後') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="change in row.original.changes" :key="change.field" class="align-top">
                <td class="py-1 pr-4">
                  <div>{{ change.verboseName }}</div>
                  <code class="text-xs text-muted">{{ change.field }}</code>
                </td>
                <template v-if="change.operation">
                  <td colspan="2" class="py-1 break-all whitespace-pre-wrap">
                    {{ operationLabels[change.operation] }}：{{ change.objects.join('、') }}
                  </td>
                </template>
                <template v-else>
                  <td class="py-1 pr-4 break-all whitespace-pre-wrap">{{ change.old ?? '—' }}</td>
                  <td class="py-1 break-all whitespace-pre-wrap">{{ change.new ?? '—' }}</td>
                </template>
              </tr>
            </tbody>
          </table>
        </template>
      </DDataTable>
    </UContainer>
  </div>
</template>
