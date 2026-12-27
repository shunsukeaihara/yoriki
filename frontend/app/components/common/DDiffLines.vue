<script setup lang="ts">
/** 文の行ごとの差分（サーバーが作った unified diff の行）。加わった行と外れた行に色を付ける */
defineProps<{ lines: readonly string[] }>()

const lineClass = (line: string) => {
  if (line.startsWith('+')) return 'bg-success/10 text-success'
  if (line.startsWith('-')) return 'bg-error/10 text-error'
  if (line.startsWith('@@')) return 'text-muted'
  return ''
}
</script>

<template>
  <!-- prettier-ignore -->
  <pre
    class="max-h-96 overflow-auto rounded-md bg-elevated p-2 text-xs"
  ><span v-for="(line, i) in lines" :key="i" class="block whitespace-pre-wrap" :class="lineClass(line)">{{ line || ' ' }}</span></pre>
</template>
