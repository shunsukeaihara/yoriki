<script setup lang="ts">
/** 利用量の内訳をCSVで書き出すボタン（design.md §9.7）。`download` でAPIからファイルを受け取り、ブラウザの保存に渡す */
import type { AxiosResponse } from 'axios'

const props = defineProps<{ download: () => Promise<AxiosResponse<Blob>>; filename: string; label?: string }>()
const toast = useToast()
const { t } = useI18n()

const exporting = ref(false)
const exportCsv = async () => {
  exporting.value = true
  try {
    saveDownloadedFile(await props.download(), props.filename)
  } catch (error) {
    toast.add({ title: t('書き出せませんでした'), description: makeErrorMsg(error), color: 'error' })
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <DBtn icon="i-lucide-download" color="neutral" variant="outline" size="sm" :loading="exporting" @click="exportCsv()">
    {{ label ?? $t('CSVで書き出す') }}
  </DBtn>
</template>
