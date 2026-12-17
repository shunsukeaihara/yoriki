<script setup lang="ts">
/**
 * 予算（design.md §9.1・§9.2・§9.7）。既定の月の上限（部門・システムの枠。金額・実行回数・同時実行数）と、部門ごとの
 * 上書き、今月の利用額・実行回数と、月を選んだ内訳を扱う。予算は部門ごととシステムの枠で持ち、個人の予算は持たない。
 * 内訳は計上先ごとと、全部門とシステムの枠をまとめてCSVで書き出せる
 */
import type { TableColumn } from '@nuxt/ui'

definePageMeta({ permission: ManagePagePermissions.BUDGET })

const { hasPermission } = usePermission()
const api = useAPI()
const { t } = useI18n()
const reloadKey = ref(0)
const reload = () => (reloadKey.value = Date.now())
const canChange = computed(() => hasPermission(PermissionCode.CHANGE_BUDGET))

const { data: settings, error, refresh } = await useAsyncData('budget-settings', () => api.manage.budgetSettings.get())
if (error.value) throw createError(error.value)

// 全部門とシステムの枠の内訳をまとめて書き出す月（design.md §9.7）
const formatMonth = useFormatMonth()
const { data: months } = await useAsyncData('budget-months', () => api.manage.budgetMonths())
const monthItems = computed(() => (months.value?.months ?? []).map((m) => ({ value: m, title: formatMonth(m) })))
const exportMonth = ref<string | null>(months.value?.months[0] ?? null)

const emptyParams = (): ListParams => ({ search: undefined })
const params = ref(emptyParams())
const clearParams = () => {
  params.value = emptyParams()
  reload()
}

const columns: TableColumn<DepartmentBudget>[] = [
  { accessorKey: 'name', header: t('部門') },
  { accessorKey: 'monthlyLimit', header: t('上限の上書き') },
  { accessorKey: 'status', header: t('今月') },
  { id: 'actions', header: '' },
]

/** 部門で上書きしている上限 */
const overrides = (budget: DepartmentBudget): string[] => [
  ...(budget.monthlyLimit === null ? [] : [formatUsd(budget.monthlyLimit, '')]),
  ...(budget.monthlyRuns === null ? [] : [t('月{count}回', { count: budget.monthlyRuns })]),
  ...(budget.concurrentRuns === null ? [] : [t('同時{count}件', { count: budget.concurrentRuns })]),
  ...(budget.runCostLimit === null ? [] : [t('1回あたり{amount}', { amount: formatUsd(budget.runCostLimit, '') })]),
]

const onSettings = (value: BudgetSettings) => {
  settings.value = value
  reload() // 部門の既定の上限が変わる
}
</script>

<template>
  <div>
    <UContainer>
      <ListPageTitle
        :title="$t('予算')"
        :description="
          $t(
            'LLMの利用額の月の上限です。会話は会話で選んだ部門、タスクはタスクの部門（全社・システムのタスクはシステムの枠）に入ります。上限に達すると、新しい依頼を受け付けず、動いている作業もまとめて止めます。月の実行回数と同時実行数の上限も決められ、達すると新しい依頼を受け付けません（動いている作業は止めません）。月の区切りは組織のタイムゾーンです',
          )
        "
      />

      <div v-if="settings" class="mb-8 grid gap-6 md:grid-cols-2">
        <UCard>
          <template #header>
            <span class="font-semibold">{{ $t('既定の上限') }}</span>
          </template>
          <BudgetSettingsForm :settings="settings" :readonly="!canChange" @updated="onSettings" />
        </UCard>
        <UCard>
          <template #header>
            <span class="font-semibold">{{ $t('システムの枠') }}</span>
          </template>
          <BudgetStatusView :status="settings.system" />
          <div class="mt-2 flex gap-2">
            <DBtn variant="ghost" color="neutral" size="sm" icon="i-lucide-refresh-cw" @click="refresh()">
              {{ $t('読み直す') }}
            </DBtn>
            <BudgetUsageDialog budget="system" :name="$t('システムの枠')">
              <template #trigger="{ on }">
                <DBtn variant="ghost" color="neutral" size="sm" icon="i-lucide-chart-bar" v-on="on">
                  {{ $t('内訳') }}
                </DBtn>
              </template>
            </BudgetUsageDialog>
          </div>
        </UCard>
      </div>

      <div class="mb-6 flex flex-wrap items-end gap-2">
        <div class="w-48">
          <DSelect v-model="exportMonth" :items="monthItems" :label="$t('内訳を書き出す月')" />
        </div>
        <BudgetUsageExportButton
          v-if="exportMonth"
          :download="() => api.manage.exportBudgetUsage(undefined, exportMonth ?? undefined)"
          :filename="`usage_${exportMonth}_all.csv`"
          :label="$t('全部門とシステムの枠の内訳をCSVで書き出す')"
        />
      </div>

      <TableSearchForm :reload="reload" :clear="clearParams">
        <DTextField v-model="params.search" :label="$t('部門')" />
      </TableSearchForm>

      <DDataTable
        v-model:reload-key="reloadKey"
        :columns="columns"
        :fetch="api.manage.departmentBudgets().list"
        :params="params"
      >
        <template #monthlyLimit-cell="{ row }">
          <span v-if="!overrides(row.original).length">{{ $t('既定') }}</span>
          <div v-for="text in overrides(row.original)" v-else :key="text">{{ text }}</div>
        </template>
        <template #status-cell="{ row }">
          <BudgetStatusView :status="row.original.status" class="min-w-64" />
        </template>
        <template #actions-cell="{ row }">
          <div class="flex justify-end gap-1">
            <BudgetUsageDialog :budget="row.original.id" :name="row.original.name">
              <template #trigger="{ on }">
                <DBtn variant="ghost" color="neutral" size="sm" icon="i-lucide-chart-bar" v-on="on">
                  {{ $t('内訳') }}
                </DBtn>
              </template>
            </BudgetUsageDialog>
            <BudgetDepartmentDialog v-if="canChange" :budget="row.original" @saved="reload">
              <template #trigger="{ on }">
                <DBtn variant="ghost" color="neutral" size="sm" icon="i-lucide-pencil" v-on="on">
                  {{ $t('変更') }}
                </DBtn>
              </template>
            </BudgetDepartmentDialog>
          </div>
        </template>
      </DDataTable>
    </UContainer>
  </div>
</template>
