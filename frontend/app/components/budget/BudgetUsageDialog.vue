<script setup lang="ts">
/** 管理画面の、計上先の月の内訳（design.md §9.7）。`budget` は部門のID、またはシステムの枠なら system */
const props = defineProps<{ budget: string; name: string }>()
const api = useAPI()
const toast = useToast()
const { t } = useI18n()
const formatMonth = useFormatMonth()

const months = ref<string[]>([])
const month = ref<string | null>(null)
const usage = ref<BudgetUsage | null>(null)
const loading = ref(false)
const monthItems = computed(() => months.value.map((m) => ({ value: m, title: formatMonth(m) })))

const fail = (err: unknown) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })

// 月を変えたとき、遅れて届いた前の月の応答で上書きしない
let generation = 0
const load = async () => {
  const current = ++generation
  loading.value = true
  try {
    const result = await api.manage.budgetUsage(props.budget, month.value ?? undefined)
    if (current === generation) usage.value = result
  } catch (err) {
    fail(err)
  } finally {
    if (current === generation) loading.value = false
  }
}

const onOpen = async (open: boolean) => {
  if (!open) return
  usage.value = null
  try {
    months.value = (await api.manage.budgetMonths()).months
  } catch (err) {
    fail(err)
    return
  }
  month.value = months.value[0] ?? null
  await load()
}
</script>

<template>
  <DDialog :ui="{ content: 'sm:max-w-3xl' }" @update:open="onOpen">
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>{{ $t('「{name}」の内訳', { name }) }}</template>
    <template #content>
      <div class="flex flex-col gap-4">
        <div class="flex flex-wrap items-end justify-between gap-2">
          <div class="w-48">
            <DSelect v-model="month" :items="monthItems" :label="$t('月')" @update:model-value="load" />
          </div>
          <BudgetUsageExportButton
            v-if="month"
            :download="() => api.manage.exportBudgetUsage(budget, month ?? undefined)"
            :filename="`usage_${month}.csv`"
          />
        </div>
        <div v-if="loading && !usage" class="text-sm text-muted">{{ $t('読み込み中') }}</div>
        <BudgetUsageBreakdown v-else-if="usage" :usage="usage" />
      </div>
    </template>
  </DDialog>
</template>
