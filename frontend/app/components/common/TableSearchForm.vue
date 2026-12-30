<script setup lang="ts">
/**
 * 一覧の検索条件。入力欄を並べ、「絞り込む」で reload、「クリア」で clear を呼ぶ。
 * 選択の欄は、選んでいない間は「すべて」と出す（絞り込んでいないことを示す）
 */
defineProps<{ reload: () => void; clear: () => void }>()
const { t } = useI18n()
provide(
  selectPlaceholderKey,
  computed(() => t('すべて')),
)
</script>

<template>
  <form class="mb-4 flex flex-wrap items-end gap-2 *:w-full sm:*:w-52 sm:[&>button]:w-auto" @submit.prevent="reload()">
    <slot />
    <DBtn type="submit" color="neutral" variant="outline" icon="i-lucide-search">{{ $t('絞り込む') }}</DBtn>
    <DBtn color="neutral" variant="ghost" @click="clear()">{{ $t('クリア') }}</DBtn>
  </form>
</template>
