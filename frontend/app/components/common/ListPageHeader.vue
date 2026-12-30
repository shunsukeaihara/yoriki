<script setup lang="ts">
/**
 * 一覧画面の説明と、主な操作（#end。追加ボタン等）。
 * 画面の見出しは上部のバーに1つだけ出すので、ここには書かない。#end は、上部のバーの右端に出す
 */
defineProps<{ description?: string }>()
</script>

<template>
  <p v-if="description" class="mb-6 max-w-2xl text-sm text-muted">{{ description }}</p>
  <Teleport v-if="$slots.end" defer to="#page-actions">
    <slot name="end" />
  </Teleport>
</template>
