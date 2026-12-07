<script setup lang="ts">
/**
 * スケジュールの入口がタスクへ渡す入力の値（項目ごとの固定の値。design.md §4.2）。項目はタスクの今の版のもので、型が
 * ファイルの項目には値を渡せない（必須のファイルの項目があるタスクは、スケジュールで動かせない）
 */
type Value = string | number | boolean | null

const props = defineProps<{
  inputs: readonly TriggerTaskInput[]
  /** 項目ごとの誤り（サーバーの input_values の誤り。キーは項目の名前） */
  errors?: Record<string, unknown>
}>()
const modelValue = defineModel<Record<string, unknown>>({ required: true })
const { t } = useI18n()

const valueInputs = computed(() => props.inputs.filter((i) => i.type !== TaskInputType.FILE))
const fileInputs = computed(() => props.inputs.filter((i) => i.type === TaskInputType.FILE))
const requiredFile = computed(() => fileInputs.value.some((i) => i.required))

const booleanItems = computed(() => [
  { value: true, title: t('はい') },
  { value: false, title: t('いいえ') },
])
const choiceItems = (input: TriggerTaskInput) => input.choices.map((value) => ({ value, title: value }))
const modelOf = <V extends Value>(name: string) =>
  computed({
    get: () => (modelValue.value[name] ?? null) as V | null,
    set: (value: V | null) => {
      // 空にした項目は送らない（任意の項目は未指定にする）
      const rest = Object.fromEntries(Object.entries(modelValue.value).filter(([key]) => key !== name))
      modelValue.value = value === null || value === '' ? rest : { ...rest, [name]: value }
    },
  })
const fields = computed(() =>
  valueInputs.value.map((input) => ({
    input,
    text: modelOf<string>(input.name),
    number: modelOf<number>(input.name),
    flag: modelOf<boolean>(input.name),
  })),
)
const errorsOf = (name: string) => {
  const value = props.errors?.[name]
  if (value === undefined) return undefined
  return (Array.isArray(value) ? value : [value]).map(String)
}
</script>

<template>
  <DFormSection :title="$t('入力の値')" :description="$t('スケジュールで動かすたびに、タスクへ同じ値を渡します')">
    <UAlert
      v-if="requiredFile"
      color="error"
      variant="subtle"
      :description="$t('このタスクには必須のファイルの項目があるので、スケジュールでは動かせません')"
    />
    <p v-if="!fields.length" class="text-sm text-muted">{{ $t('このタスクには値を渡す項目がありません') }}</p>
    <template v-for="{ input, text, number, flag } in fields" :key="input.name">
      <DSelect
        v-if="input.type === TaskInputType.BOOLEAN"
        v-model="flag.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :items="booleanItems"
        :placeholder="$t('未指定')"
        :clearable="!input.required"
        :error-messages="errorsOf(input.name)"
      />
      <DNumberField
        v-else-if="input.type === TaskInputType.NUMBER || input.type === TaskInputType.INTEGER"
        v-model="number.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :step="input.type === TaskInputType.INTEGER ? 1 : undefined"
        :error-messages="errorsOf(input.name)"
      />
      <DDatePicker
        v-else-if="input.type === TaskInputType.DATE"
        v-model="text.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :error-messages="errorsOf(input.name)"
      />
      <DSelect
        v-else-if="input.type === TaskInputType.CHOICE"
        v-model="text.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :items="choiceItems(input)"
        :clearable="!input.required"
        :error-messages="errorsOf(input.name)"
      />
      <DTextarea
        v-else-if="!input.maxLength || input.maxLength > 200"
        v-model="text.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :rows="2"
        :maxlength="input.maxLength ?? undefined"
        :error-messages="errorsOf(input.name)"
        class="max-w-none"
      />
      <DTextField
        v-else
        v-model="text.value"
        :label="input.label"
        :hint="input.description"
        :required="input.required"
        :maxlength="input.maxLength"
        :error-messages="errorsOf(input.name)"
      />
    </template>
    <p v-if="fileInputs.length && !requiredFile" class="text-xs text-muted">
      {{
        $t('ファイルの項目（{names}）には、スケジュールでは値を渡しません', {
          names: fileInputs.map((i) => i.label || i.name).join('、'),
        })
      }}
    </p>
  </DFormSection>
</template>
