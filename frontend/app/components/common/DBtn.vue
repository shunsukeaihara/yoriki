<script setup lang="ts">
/**
 * プロジェクト標準のボタン。UButton と同じ（大きさ・余白の既定は app.config.ts）。
 * 主な操作は塗り（1画面に1つ）、ほかは color="neutral" の outline か ghost。高さは 32px、行の中は size="sm"（24px）
 */
defineOptions({ inheritAttrs: false })
</script>

<template>
  <UButton v-bind="$attrs">
    <template v-for="(_, name) in $slots" #[name]="slotProps">
      <slot :name="name" v-bind="slotProps ?? {}" />
    </template>
  </UButton>
</template>
