<script setup lang="ts">
/**
 * 自分の利用の月の利用額・実行回数と、会話ごと・タスクごとの内訳（計上先をまたぐ。design.md §9.7）。
 * 会話は会話の画面を開ける
 */
defineProps<{ usage: MyUsage }>()
const categoryLabel = useUsageCategoryLabel()
const { t } = useI18n()
const label = (item: MyUsage['items'][number]): string =>
  item.category === 'conversation' ? item.name || t('無題の会話') : categoryLabel(item.category, item.name)
</script>

<template>
  <div class="flex flex-col gap-3">
    <div class="flex flex-wrap gap-x-4 text-sm">
      <span>{{ $t('利用額') }}：{{ formatUsd(usage.spent, '') }}</span>
      <span>{{ $t('実行回数') }}：{{ usage.runs.toLocaleString('en-US') }}</span>
    </div>
    <p v-if="!usage.items.length" class="text-sm text-muted">{{ $t('利用はありません') }}</p>
    <table v-else class="w-full text-sm">
      <tbody>
        <tr
          v-for="item in usage.items"
          :key="`${item.category}-${item.id ?? ''}`"
          class="border-b border-default last:border-0"
        >
          <td class="py-1 pe-2">
            <ULink v-if="item.category === 'conversation' && item.id" :to="`/conversations/${item.id}`">
              {{ label(item) }}
            </ULink>
            <span v-else :class="item.id ? '' : 'text-muted'">{{ label(item) }}</span>
            <UBadge v-if="item.category === 'task'" color="neutral" variant="subtle" size="sm" class="ms-2">
              {{ $t('タスク') }}
            </UBadge>
          </td>
          <td class="py-1 text-end whitespace-nowrap tabular-nums">{{ formatUsd(item.spent, '') }}</td>
          <td class="py-1 ps-2 text-end whitespace-nowrap text-muted tabular-nums">
            {{ $t('{count}回', { count: item.runs }) }}
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
