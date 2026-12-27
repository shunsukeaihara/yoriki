<script setup lang="ts">
/**
 * 以前の版に戻す前の確認（design.md §11.9）。今の版から変わるところを見せ、確かめたら中身を親へ渡す（親が設定の編集欄に
 * 読み込む）。ここでは保存しない
 */
import DDialog from '../common/DDialog.vue'

const props = defineProps<{ taskId: string; number: number; current: number; dirty?: boolean }>()
const emit = defineEmits<{ restore: [value: TaskRevisionDetail] }>()
const api = useAPI()
const dialog = ref<InstanceType<typeof DDialog> | null>(null)

const revision = ref<TaskRevisionDetail | null>(null)
const error = ref<unknown>(null)
const onOpen = async (open: boolean) => {
  if (!open) return
  revision.value = null
  error.value = null
  try {
    revision.value = await api.tasks(props.taskId).revisions(props.number).get(props.current)
  } catch (err) {
    error.value = err
  }
}
const onRestore = () => {
  if (!revision.value) return
  emit('restore', revision.value)
  dialog.value?.closeDialog()
}
</script>

<template>
  <DDialog ref="dialog" :ui="{ content: 'max-w-3xl' }" @update:open="onOpen">
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>{{ $t('版 {number} に戻す', { number }) }}</template>
    <template #content>
      <div class="grid gap-4">
        <p class="text-sm text-muted">
          {{
            $t(
              '版 {number} の中身を設定の編集欄に読み込みます。保存するまでタスクは変わらず、保存すると新しい版になります。名前・停止・実行の上限等の、版の外の設定は戻しません',
              { number },
            )
          }}
        </p>
        <UAlert
          v-if="dirty"
          color="warning"
          variant="subtle"
          icon="i-lucide-triangle-alert"
          :title="$t('設定の、保存していない変更は捨てます')"
        />
        <DFormAlert v-if="error" :errors="getValidationError(error)" />
        <p v-else-if="!revision" class="text-sm text-muted">{{ $t('読み込み中') }}</p>
        <p v-else-if="!revision.changes.length" class="text-sm">{{ $t('今の版と同じ中身です') }}</p>
        <section v-else class="grid gap-3">
          <h3 class="text-sm font-semibold text-muted">
            {{ $t('今の版（版 {number}）から変わるところ', { number: current }) }}
          </h3>
          <TaskRevisionChanges :changes="revision.changes" />
        </section>
      </div>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" @click="closeDialog()">{{ $t('キャンセル') }}</DBtn>
      <DBtn icon="i-lucide-undo-2" :disabled="!revision?.changes.length" @click="onRestore">
        {{ $t('編集欄に読み込む') }}
      </DBtn>
    </template>
  </DDialog>
</template>
