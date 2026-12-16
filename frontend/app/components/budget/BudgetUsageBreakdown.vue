<script setup lang="ts">
/**
 * 計上先の月の利用額・実行回数と、人ごと・タスクごとの内訳（design.md §9.7）。
 * 部門・全社・システムのタスクは名前ごとに、ほかは種類でまとめて出す（会話の題名・個人のタスクの名前はサーバーが返さない）
 */
// hideTotal：上に今月の利用額を出しているときは、合計の行を出さない
defineProps<{ usage: BudgetUsage; hideTotal?: boolean }>()
const categoryLabel = useUsageCategoryLabel()
</script>

<template>
  <div class="flex flex-col gap-3">
    <div v-if="!hideTotal" class="flex flex-wrap gap-x-4 text-sm">
      <span>{{ $t('利用額') }}：{{ formatUsd(usage.spent, '') }}</span>
      <span>{{ $t('実行回数') }}：{{ usage.runs.toLocaleString('en-US') }}</span>
    </div>
    <p v-if="!usage.people.length && !usage.tasks.length" class="text-sm text-muted">{{ $t('利用はありません') }}</p>
    <div v-else class="grid gap-4 lg:grid-cols-2">
      <div>
        <div class="mb-1 text-xs font-medium text-muted">{{ $t('人ごと') }}</div>
        <table class="w-full text-sm">
          <tbody>
            <tr v-for="row in usage.people" :key="row.user.id" class="border-b border-default last:border-0">
              <td class="py-1 pe-2">{{ row.user.displayName || row.user.email }}</td>
              <td class="py-1 text-end whitespace-nowrap tabular-nums">{{ formatUsd(row.spent, '') }}</td>
              <td class="py-1 ps-2 text-end whitespace-nowrap text-muted tabular-nums">
                {{ $t('{count}回', { count: row.runs }) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div>
        <div class="mb-1 text-xs font-medium text-muted">{{ $t('タスク・種類ごと') }}</div>
        <table class="w-full text-sm">
          <tbody>
            <tr
              v-for="row in usage.tasks"
              :key="`${row.category}-${row.task?.id ?? ''}`"
              class="border-b border-default last:border-0"
            >
              <td :class="['py-1 pe-2', row.task ? '' : 'text-muted']">
                {{ categoryLabel(row.category, row.task?.name) }}
              </td>
              <td class="py-1 text-end whitespace-nowrap tabular-nums">{{ formatUsd(row.spent, '') }}</td>
              <td class="py-1 ps-2 text-end whitespace-nowrap text-muted tabular-nums">
                {{ $t('{count}回', { count: row.runs }) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
