<script setup lang="ts">
/** タスクの版から版への変更（design.md §11.9）。長い文は行ごとの差分、ほかは外れた値と加わった値を出す */
defineProps<{ changes: readonly TaskRevisionChange[] }>()
</script>

<template>
  <div class="grid gap-4">
    <section v-for="change in changes" :key="change.field" class="grid min-w-0 gap-1">
      <h4 class="text-sm font-semibold">{{ taskRevisionFieldLabel(change.field, $t) }}</h4>
      <DDiffLines v-if="change.lines.length" :lines="change.lines" />
      <ul v-else class="grid gap-1 text-sm">
        <li v-for="value in change.before" :key="`-${value}`" class="flex gap-2 rounded-md bg-error/10 px-2 py-1">
          <span class="shrink-0 text-xs leading-5 text-error">{{ $t('変更前') }}</span>
          <span class="min-w-0 whitespace-pre-wrap break-words">{{ value }}</span>
        </li>
        <li v-for="value in change.after" :key="`+${value}`" class="flex gap-2 rounded-md bg-success/10 px-2 py-1">
          <span class="shrink-0 text-xs leading-5 text-success">{{ $t('変更後') }}</span>
          <span class="min-w-0 whitespace-pre-wrap break-words">{{ value }}</span>
        </li>
      </ul>
    </section>
  </div>
</template>
