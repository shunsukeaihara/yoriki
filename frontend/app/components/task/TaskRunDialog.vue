<script setup lang="ts">
/**
 * タスクの手動実行のダイアログ。Runの画面からは、終わった本番の実行の再実行に使う（`fromRunId`。design.md §11.9）。
 * 再実行では元の実行の入力を初期値にし、確かめて直してから、タスクの今の版で新しい手動実行を始める
 */
import TaskRunForm from './TaskRunForm.vue'
import DDialog from '../common/DDialog.vue'

const props = defineProps<{
  task: TaskDetail | null
  /** 再実行の元の実行（ファイルと入口の本文を引き継ぐ） */
  fromRunId?: string
  /** 入力の初期値（元の実行の入力） */
  initialValues?: TaskRunInputs
}>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ started: [value: Run | TaskRun]; conflicted: []; unknown: [] }>()

const dialog = ref<InstanceType<typeof DDialog> | null>(null)
const formRef = ref<InstanceType<typeof TaskRunForm> | null>(null)
// 開くたびにフォームを作り直し、前回の入力やエラーを残さない（タスクの版が変われば入力の項目も変わる）
const formKey = ref(0)
watch(open, (value) => {
  if (value) formKey.value += 1
})
const droppedInputs = computed(() => droppedInputNames(props.task, props.initialValues))

const started = (value: Run | TaskRun) => {
  emit('started', value)
  dialog.value?.closeDialog()
}
// 版が変わった・受け付けたかが分からないときは、閉じて親に読み直させる
const conflicted = () => {
  emit('conflicted')
  dialog.value?.closeDialog()
}
const unknown = () => {
  emit('unknown')
  dialog.value?.closeDialog()
}
</script>

<template>
  <!-- 送信中は閉じさせない（閉じて開き直すと、フォームが作り直されて、同じ実行をもう一度送れてしまうため） -->
  <DDialog ref="dialog" v-model:open="open" :dismissible="!formRef?.loading" :close="!formRef?.loading">
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>
      {{
        props.fromRunId
          ? $t('「{name}」を再実行', { name: props.task?.name ?? '' })
          : $t('「{name}」を実行', { name: props.task?.name ?? '' })
      }}
    </template>
    <template #content>
      <template v-if="props.task">
        <div class="mb-4 grid gap-1 text-sm text-muted">
          <p>
            {{
              props.task.scope === TaskScope.PERSONAL
                ? $t('タスクの今の版（版 {number}）で、自分の権限で実行します', { number: props.task.version })
                : $t('タスクの今の版（版 {number}）で、タスクの範囲の権限で実行します。結果は通知先にも送ります', {
                    number: props.task.version,
                  })
            }}
          </p>
          <ul v-if="props.fromRunId" class="grid list-disc gap-1 ps-5">
            <li>
              {{ $t('前の実行の入力のファイルと入口の本文は、同じものを渡します。外したファイルは付け直してください') }}
            </li>
            <li>{{ $t('通知先があれば、前の実行で送っていても、結果をもう一度送ります') }}</li>
            <li v-if="droppedInputs.length">
              {{ $t('今の版にない項目（{names}）の値は渡しません', { names: droppedInputs.join('、') }) }}
            </li>
          </ul>
        </div>
        <TaskRunForm
          :key="formKey"
          ref="formRef"
          :task="props.task"
          :from-run-id="props.fromRunId"
          :initial-values="props.initialValues"
          @started="started"
          @conflicted="conflicted"
          @unknown="unknown"
        />
      </template>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" :disabled="formRef?.loading" @click="closeDialog()">
        {{ $t('キャンセル') }}
      </DBtn>
      <DBtn
        icon="i-lucide-play"
        :disabled="!props.task || !formRef?.canPost"
        :loading="formRef?.loading"
        @click="formRef?.onSubmit()"
      >
        {{ props.fromRunId ? $t('再実行') : $t('実行') }}
      </DBtn>
    </template>
  </DDialog>
</template>
