<script setup lang="ts">
/**
 * 予算と利用量（design.md §9.1・§9.7）。所属している部門と管理できる部門、全社・システムのタスクを管理できる人と所属の
 * ない人にはシステムの枠の、利用額と内訳（人ごと・タスクごと）を月ごとに出す（見るだけ）。今月には上限・残額と、
 * 実行回数・同時実行数（§9.2）も出す。下に、自分の利用の会話ごと・タスクごとの内訳を出す。内訳は計上先ごとと自分の利用
 * ごとにCSVで書き出せる
 */
const api = useAPI()
const formatMonth = useFormatMonth()

const { data: months } = await useAsyncData('usage-months', () => api.account.usageMonths())
const monthItems = computed(() => (months.value?.months ?? []).map((m) => ({ value: m, title: formatMonth(m) })))
const month = ref<string | null>(months.value?.months[0] ?? null)
const isCurrent = computed(() => !months.value || month.value === months.value.months[0])

const { data: budgets, status } = await useAsyncData('my-budgets', () => api.account.budgets())
const { data: usages, status: usageStatus } = await useAsyncData(
  'my-budget-usage',
  () => api.account.budgetUsage(month.value ?? undefined),
  { watch: [month] },
)
const { data: mine } = await useAsyncData('my-usage', () => api.account.usage(month.value ?? undefined), {
  watch: [month],
})

const keyOf = (budget: { department?: { id: string } | null }) => budget.department?.id ?? 'system'
const statusOf = (usage: BudgetUsage) => budgets.value?.find((b) => keyOf(b) === keyOf(usage.budget))?.status
</script>

<template>
  <UDashboardPanel id="usage">
    <template #header>
      <UDashboardNavbar :title="$t('利用量')" />
    </template>
    <template #body>
      <UContainer>
        <p class="mb-4 text-sm text-muted">
          {{
            $t(
              'LLMの利用額を、部門ごととシステムの枠で月ごとに数えます。会話は会話で選んだ部門、タスクはタスクの部門（全社・システムのタスクはシステムの枠）に入ります。上限に達すると、新しい依頼を受け付けず、動いている作業もまとめて止めます。月の実行回数と同時実行数にも上限があり、達すると新しい依頼を受け付けません。上限の8割を超えたときと上限に達したときは、通知でお知らせします',
            )
          }}
        </p>
        <div class="mb-4 max-w-48">
          <DSelect v-model="month" :items="monthItems" :label="$t('月')" />
        </div>
        <div v-if="status === 'pending' || usageStatus === 'pending'" class="text-sm text-muted">
          {{ $t('読み込み中') }}
        </div>
        <div v-else-if="!usages?.length" class="text-sm text-muted">{{ $t('見られる予算はありません') }}</div>
        <div v-else class="flex flex-col gap-3">
          <UCard v-for="usage in usages" :key="keyOf(usage.budget)">
            <template #header>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold">{{ usage.budget.department?.name ?? $t('システムの枠') }}</span>
                <UBadge v-if="usage.joined" color="neutral" variant="subtle" size="sm">{{ $t('所属') }}</UBadge>
                <BudgetUsageExportButton
                  class="ms-auto"
                  :download="() => api.account.exportBudgetUsage(keyOf(usage.budget), month ?? undefined)"
                  :filename="`usage_${month}.csv`"
                />
              </div>
            </template>
            <div class="flex flex-col gap-4">
              <BudgetStatusView v-if="isCurrent && statusOf(usage)" :status="statusOf(usage)!" />
              <BudgetUsageBreakdown :usage="usage" :hide-total="isCurrent && !!statusOf(usage)" />
            </div>
          </UCard>
        </div>

        <div class="mt-8 mb-2 flex flex-wrap items-center gap-2">
          <h2 class="font-semibold">{{ $t('自分の利用') }}</h2>
          <BudgetUsageExportButton
            class="ms-auto"
            :download="() => api.account.exportUsage(month ?? undefined)"
            :filename="`usage_${month}_mine.csv`"
          />
        </div>
        <p class="mb-3 text-sm text-muted">
          {{ $t('自分が依頼した会話・タスクの利用です（計上した部門・システムの枠をまたいで数えます）') }}
        </p>
        <UCard v-if="mine">
          <BudgetMyUsageBreakdown :usage="mine" />
        </UCard>
      </UContainer>
    </template>
  </UDashboardPanel>
</template>
