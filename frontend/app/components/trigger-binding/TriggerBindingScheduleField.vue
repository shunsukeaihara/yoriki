<script setup lang="ts">
/**
 * スケジュールの入口の「いつ動かすか」（design.md §4.2）。よく使う形（毎時・毎日・平日・毎週・毎月と時刻）を選ぶか、
 * cron式を書く。値はcron式。入力のたびに、これから動く時刻をサーバーで計算して出す（基盤のタイムゾーン）
 */
const props = defineProps<{ taskId: string; errorMessages?: string[] }>()
const modelValue = defineModel<string>({ required: true })
const api = useAPI()
const { t } = useI18n()

const form = ref<ScheduleForm>(fromCron(modelValue.value))
// 親が値を入れ替えた（保存した・読み直した）ときだけ、フォームを合わせ直す
watch(modelValue, (value) => {
  if (value !== toCron(form.value)) form.value = fromCron(value)
})
watch(
  form,
  (value) => {
    // 「cron式」に切り替えたら、今の形の式を書いた状態で始める
    if (value.preset === 'cron' && !value.cron) value.cron = modelValue.value
    const cron = toCron(value)
    if (cron !== modelValue.value) modelValue.value = cron
  },
  { deep: true },
)

const presetItems = computed(() => schedulePresetItems(t))
const dayItems = computed(() => weekdayItems(t))
const minuteModel = computed({
  get: () => form.value.minute,
  set: (value: number | null) => (form.value.minute = value ?? 0),
})
const dayModel = computed({
  get: () => form.value.day,
  set: (value: number | null) => (form.value.day = value ?? 1),
})
const timeModel = computed({
  get: () => form.value.time,
  set: (value: string | null) => (form.value.time = value ?? '00:00'),
})

// これから動く時刻（入力が止まってから計算する）
const upcoming = ref<string[]>([])
const previewError = ref('')
const loadPreview = useDebounceFn(async (cron: string) => {
  if (!cron) {
    upcoming.value = []
    previewError.value = ''
    return
  }
  try {
    const result = await api.tasks(props.taskId).triggers().schedulePreview(cron)
    if (cron !== modelValue.value) return // 計算の間に変わった
    upcoming.value = result.upcoming
    previewError.value = result.error
  } catch {
    upcoming.value = []
  }
}, 300)
watch(modelValue, (value) => loadPreview(value), { immediate: true })
</script>

<template>
  <DFormField :label="$t('いつ動かすか')" required :error-messages="errorMessages">
    <div class="grid gap-3">
      <DSelectButton v-model="form.preset" :items="presetItems" :show-label="false" />
      <div v-if="form.preset !== 'cron'" class="flex flex-wrap items-end gap-3">
        <DNumberField
          v-if="form.preset === 'hourly'"
          v-model="minuteModel"
          :label="$t('分')"
          :min="0"
          :max="59"
          :step="1"
          class="w-32"
        />
        <template v-else>
          <DNumberField
            v-if="form.preset === 'monthly'"
            v-model="dayModel"
            :label="$t('日')"
            :min="1"
            :max="31"
            :step="1"
            :hint="$t('その日がない月は動きません')"
            class="w-40"
          />
          <DTimeField v-model="timeModel" :label="$t('時刻')" class="w-32" />
        </template>
      </div>
      <DCheckboxGroup
        v-if="form.preset === 'weekly'"
        v-model="form.weekdays"
        :label="$t('曜日')"
        :items="dayItems"
        orientation="horizontal"
      />
      <DTextField
        v-if="form.preset === 'cron'"
        v-model="form.cron"
        :label="$t('cron式')"
        :hint="$t('分・時・日・月・曜日の5項目を空白で区切って書きます（例：*/30 9-17 * * 1-5）')"
        :ui="{ base: 'font-mono' }"
      />
      <div class="grid gap-1 text-sm" data-testid="schedule-upcoming">
        <span class="text-muted">{{ $t('これから動く時刻') }}</span>
        <span v-if="previewError" class="text-error">{{ previewError }}</span>
        <ul v-else-if="upcoming.length" class="grid gap-1">
          <li v-for="time in upcoming" :key="time">{{ formatDatetime(time) }}</li>
        </ul>
        <span v-else class="text-muted">—</span>
        <span class="text-xs text-muted">{{ $t('時刻は基盤のタイムゾーンで解釈します。祝日は考えません') }}</span>
      </div>
    </div>
  </DFormField>
</template>
