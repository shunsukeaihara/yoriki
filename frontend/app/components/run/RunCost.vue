<script setup lang="ts">
/**
 * Runの利用額（design.md §9.4。サブエージェント・圧縮・評価の判定の呼出しを含む）。Runごとの金額の上限があれば並べる。
 * 停止で打ち切った呼出しは見積もりで数えるので、そのときは知らせる
 */
defineProps<{ cost: string; limit?: string | null; estimated?: boolean }>()
</script>

<template>
  <span
    class="whitespace-nowrap tabular-nums"
    :title="estimated ? $t('停止で打ち切った呼出しの見積もりを含みます') : $t('この実行の利用額')"
    data-testid="run-cost"
    >{{ estimated ? $t('約{amount}', { amount: formatRunCost(cost) }) : formatRunCost(cost)
    }}<template v-if="limit"> / {{ $t('上限 {amount}', { amount: formatUsd(limit, '') }) }}</template></span
  >
</template>
