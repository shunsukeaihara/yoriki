<script setup lang="ts">
/**
 * スケジュールの入口の編集（design.md §4.2）。いつ動かすか・入力の値・個人Connectorを無人で使うか（個人のタスクだけ。
 * authorization.md §6）を変えて保存すると新しい版になり、次の予定時刻を今から計算し直す。名前は版の外。
 * `binding` を渡さなければ作成のフォームになる（`task` が要る）
 */
const props = defineProps<{ task?: TaskDetail }>()
const api = useAPI()
const toast = useToast()
const { t } = useI18n()
const modelValue = defineModel<TriggerBinding | null>()
const emit = defineEmits<{ updated: [value: TriggerBinding]; failed: [error: unknown] }>()

const toForm = (value: TriggerBinding | null | undefined) => ({
  version: value?.version ?? 0,
  name: value?.name ?? '',
  schedule: value?.schedule || '0 9 * * 1-5',
  inputValues: { ...(value?.inputValues ?? {}) } as Record<string, unknown>,
  unattendedConnectors: value?.unattendedConnectors ?? false,
  changeReason: '',
})
const form = ref(toForm(modelValue.value))
const reset = () => {
  form.value = toForm(modelValue.value)
}
// 停止・再開で入口が変わっても、未保存の入力は残す
watch(modelValue, (value, old) => {
  const dirty = Boolean(old) && JSON.stringify(form.value) !== JSON.stringify(toForm(old))
  if (!(value && old && value.id === old.id && dirty)) form.value = toForm(value)
})

const taskId = computed(() => modelValue.value?.task ?? props.task?.id ?? '')
const taskInputs = computed<readonly TriggerTaskInput[]>(
  () =>
    modelValue.value?.taskInfo.inputs ??
    (props.task?.inputs ?? []).map((i) => ({
      name: i.name,
      label: i.label,
      type: i.type,
      required: i.required ?? false,
      description: i.description ?? '',
      choices: i.choices ?? [],
      maxLength: i.maxLength ?? null,
    })),
)
const personal = computed(() => (modelValue.value?.taskInfo.scope ?? props.task?.scope) === TaskScope.PERSONAL)

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (f): Promise<TriggerBinding> => {
    const content = {
      schedule: f.schedule,
      inputValues: f.inputValues,
      unattendedConnectors: personal.value ? f.unattendedConnectors : false,
      changeReason: f.changeReason || undefined,
    }
    const saved = modelValue.value
    if (!saved) {
      return api
        .tasks(taskId.value)
        .triggers()
        .create({
          name: f.name.trim(),
          extension: TriggerExtension.SCHEDULE,
          // Webhookの項目は使わない（既定の値）
          auth: TriggerAuth.KEY,
          eventIdPath: '',
          maxPayloadBytes: DEFAULT_MAX_PAYLOAD_KIB * 1024,
          signatureHeader: '',
          signatureEncoding: '',
          signaturePrefix: '',
          ...content,
        })
    }
    // 名前は版の外なので、変えたときだけ送る
    const name = f.name.trim() !== saved.name ? f.name.trim() : undefined
    return api
      .tasks(saved.task)
      .triggers(saved.id)
      .patch({ version: f.version, name, ...content })
  },
  onSuccess: (result) => {
    emit('updated', result)
    modelValue.value = result
    reset()
    toast.add({ title: t('保存しました'), color: 'success' })
  },
  onError: (err) => {
    emit('failed', err)
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  },
})

const canPost = computed(() => Boolean(form.value.name.trim() && form.value.schedule.trim()))
const inputErrors = computed(() => {
  const value = errors.value.inputValues as unknown
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined
})

defineExpose({ onSubmit, loading, canPost, reset })
</script>

<template>
  <DFormStack>
    <DFormAlert :errors="errors" />
    <DTextField
      v-model="form.name"
      :label="$t('名前')"
      required
      :hint="modelValue ? undefined : $t('いつ・何のために動かすかが分かる名前（例：毎朝の集計）')"
      :error-messages="errors.name"
    />
    <!-- タスクの設定の問題（失敗を知らせる通知先がない等）は欄の外に出す -->
    <p v-if="errors.task" class="text-sm text-error">{{ errors.task.join('、') }}</p>

    <DFormSection
      :title="$t('動かし方')"
      :description="
        modelValue
          ? $t('この欄から下を変えて保存すると、新しい版になり、次の予定時刻を今から計算し直します')
          : undefined
      "
    >
      <TriggerBindingScheduleField v-model="form.schedule" :task-id="taskId" :error-messages="errors.schedule" />
      <DSwitch
        v-if="personal"
        v-model="form.unattendedConnectors"
        :label="$t('個人Connectorを無人で使う')"
        :hint="
          $t(
            'スケジュールで動くときに、あなたの個人Connector（Google Drive・OneDrive等）を、あなたがいなくても使います。オフなら使いません（タスクの定義で個人Connectorを選んでいれば、実行を始めずに知らせます）',
          )
        "
        :error-messages="errors.unattendedConnectors"
      />
    </DFormSection>

    <TriggerBindingScheduleInputs v-model="form.inputValues" :inputs="taskInputs" :errors="inputErrors" />

    <DTextarea
      v-if="modelValue"
      v-model="form.changeReason"
      :label="$t('変更理由')"
      :hint="$t('版の履歴に残ります')"
      :error-messages="errors.changeReason"
    />
  </DFormStack>
</template>
