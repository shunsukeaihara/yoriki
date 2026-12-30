<script setup lang="ts">
/** タスクの1つの版の中身と、1つ前の版からの変更（読み取り専用。design.md §11.9） */
const props = defineProps<{ taskId: string; number: number }>()
const api = useAPI()

// 開くたびに読む（Skill等は今の名前で出すため）
const revision = ref<TaskRevisionDetail | null>(null)
const error = ref<unknown>(null)
const onOpen = async (open: boolean) => {
  if (!open) return
  revision.value = null
  error.value = null
  try {
    revision.value = await api.tasks(props.taskId).revisions(props.number).get()
  } catch (err) {
    error.value = err
  }
}
</script>

<template>
  <DDialog :ui="{ content: 'max-w-3xl' }" @update:open="onOpen">
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>{{ $t('版 {number} の中身', { number }) }}</template>
    <template #content>
      <DFormAlert v-if="error" :errors="getValidationError(error)" />
      <p v-else-if="!revision" class="text-sm text-muted">{{ $t('読み込み中') }}</p>
      <div v-else class="grid gap-6">
        <p v-if="revision.changeReason" class="whitespace-pre-wrap text-sm">{{ revision.changeReason }}</p>
        <section v-if="revision.base" class="grid gap-3">
          <h3 class="text-sm font-semibold text-highlighted">
            {{ $t('版 {number} からの変更', { number: revision.base }) }}
          </h3>
          <TaskRevisionChanges :changes="revision.changes" />
        </section>
        <section class="grid gap-3">
          <h3 class="text-sm font-semibold text-highlighted">{{ $t('中身') }}</h3>
          <div v-for="content in revision.contents" :key="content.field" class="grid min-w-0 gap-1">
            <h4 class="text-sm font-semibold text-highlighted">{{ taskRevisionFieldLabel(content.field, $t) }}</h4>
            <p v-if="!content.values.length" class="text-sm text-muted">—</p>
            <template v-else-if="content.isText">
              <pre
                v-for="value in content.values"
                :key="value"
                class="max-h-96 overflow-auto whitespace-pre-wrap rounded-md bg-elevated p-2 text-xs"
                >{{ value }}</pre>
            </template>
            <ul v-else class="grid gap-1 text-sm">
              <li v-for="value in content.values" :key="value" class="break-words">{{ value }}</li>
            </ul>
          </div>
        </section>
      </div>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" @click="closeDialog()">{{ $t('閉じる') }}</DBtn>
    </template>
  </DDialog>
</template>
